from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from typing import List, Optional

from api.routes.requests import require_teacher
from src.database.db import (
    create_subject,
    delete_subject,
    delete_teacher_semester,
    get_teacher_subjects,
    get_teacher_subjects_with_summary,
    enroll_student_to_subject,
    unenroll_student_to_subject,
    get_student_subjects,
    get_subject_with_teacher,
    find_subjects_by_code,
    get_student_by_id,
    normalize_semester_token,
    has_accepted_semester_transition,
    get_subject_roster_for_teacher,
    teacher_enroll_student,
    teacher_unenroll_student,
)

router = APIRouter()

class SubjectCreate(BaseModel):
    subject_code: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=255)
    section: str = Field(..., min_length=1, max_length=50)
    teacher_id: int = Field(..., gt=0)
    semester: Optional[str] = Field(default=None, max_length=20)

class EnrollRequest(BaseModel):
    student_id: int
    subject_id: Optional[int] = None
    subject_code: Optional[str] = None

class TeacherRosterEnrollRequest(BaseModel):
    student_id: int

@router.get("/teacher/{teacher_id}")
def read_teacher_subjects(teacher_id: int):
    try:
        subjects, summary = get_teacher_subjects_with_summary(teacher_id)
        return {"success": True, "data": subjects, "summary": summary}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load courses right now.")

@router.post("/create")
def create_new_subject(req: SubjectCreate):
    try:
        clean_code = req.subject_code.strip()
        clean_name = req.name.strip()
        clean_sec = req.section.strip()
        clean_semester = req.semester.strip() if req.semester else None
        if not clean_code or not clean_name or not clean_sec:
            raise HTTPException(status_code=400, detail="Subject code, course name, and section are required.")
        data = create_subject(clean_code, clean_name, clean_sec, req.teacher_id, semester=clean_semester)
        return {"success": True, "data": data}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to create course right now.")

@router.get("/student/{student_id}")
def read_student_subjects(student_id: int):
    try:
        subjects = get_student_subjects(student_id)
        return {"success": True, "data": subjects}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load enrolled courses.")

@router.post("/enroll")
def enroll_student(req: EnrollRequest):
    student = get_student_by_id(req.student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student account not found. Please sign in again.")

    target_subject = None
    if req.subject_id is not None and req.subject_id > 0:
        found = get_subject_with_teacher(req.subject_id)
        if found:
            target_subject = found
        else:
            # Fallback: allow numeric subject codes (e.g. "1234") if entered as an ID
            matches = find_subjects_by_code(str(req.subject_id))
            if len(matches) == 1:
                target_subject = matches[0]
            elif len(matches) > 1:
                ids_hint = ", ".join(f"#{m['subject_id']} (Sec {m['section']})" for m in matches[:4])
                raise HTTPException(status_code=400, detail=f"Multiple sections use code {req.subject_id}. Enter exact Course Roster ID: {ids_hint}")

    if target_subject is None and req.subject_code and req.subject_code.strip():
        matches = find_subjects_by_code(req.subject_code)
        if len(matches) == 1:
            target_subject = matches[0]
        elif len(matches) > 1:
            ids_hint = ", ".join(f"#{m['subject_id']} (Sec {m['section']})" for m in matches[:4])
            raise HTTPException(status_code=400, detail=f"Multiple sections found for {req.subject_code.strip()}. Enter exact Course Roster ID: {ids_hint}")

    if target_subject is None:
        raise HTTPException(status_code=404, detail="Course not found. Please check the Course Roster ID or Subject Code with your teacher.")

    # Enforce Semester 5 -> Semester 6 self-enrollment rule
    stu_sem_norm = normalize_semester_token(student.get("semester"))
    sub_sem_norm = normalize_semester_token(target_subject.get("semester"))
    if stu_sem_norm == "5" and sub_sem_norm == "6":
        if not has_accepted_semester_transition(req.student_id, "6"):
            raise HTTPException(
                status_code=403,
                detail="Moving from Semester 5 to Semester 6 requires accepting a Semester Transition Request from your teacher in Notifications."
            )

    target_subject_id = target_subject["subject_id"]
    try:
        data = enroll_student_to_subject(req.student_id, target_subject_id)
        return {"success": True, "data": data}
    except Exception as e:
        err_msg = str(e).lower()
        if "duplicate key value" in err_msg or "already exists" in err_msg or "23505" in err_msg:
            raise HTTPException(status_code=400, detail="Already enrolled in this subject.")
        if "foreign key" in err_msg or "23503" in err_msg:
            raise HTTPException(status_code=404, detail="Course or student record was not found.")
        raise HTTPException(status_code=500, detail="Unable to complete enrollment right now.")

@router.delete("/unenroll")
def unenroll_student(student_id: int, subject_id: int):
    try:
        data = unenroll_student_to_subject(student_id, subject_id)
        return {"success": True, "data": data}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to unenroll from course right now.")


def _handle_delete_teacher_semester(semester: str, teacher_id: int):
    clean_sem = str(semester or "").strip()
    if not clean_sem:
        raise HTTPException(status_code=400, detail="Please specify a semester to delete.")
    try:
        result, code = delete_teacher_semester(teacher_id, clean_sem)
        if code == "INVALID_SEMESTER":
            raise HTTPException(status_code=400, detail="Invalid semester specified.")
        if code == "NOT_FOUND":
            raise HTTPException(status_code=404, detail=f"No courses found for Semester {clean_sem} in your account.")
        return {
            "success": True,
            **result,
            "message": f"Deleted Semester {clean_sem}: removed {result['deleted_subject_count']} course(s), student enrollments, and attendance logs.",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to delete semester right now.")


@router.delete("/semester")
def remove_teacher_semester_by_query(
    semester: str = Query(..., min_length=1, max_length=20),
    teacher_id: int = Depends(require_teacher),
):
    """Delete an entire semester belonging to the logged-in teacher (subjects, enrollments, and attendance logs)."""
    return _handle_delete_teacher_semester(semester, teacher_id)


@router.delete("/semester/{semester}")
@router.post("/semester/{semester}/delete")
def remove_teacher_semester(
    semester: str,
    teacher_id: int = Depends(require_teacher),
):
    """Delete an entire semester belonging to the logged-in teacher (subjects, enrollments, and attendance logs)."""
    return _handle_delete_teacher_semester(semester, teacher_id)


@router.delete("/{subject_id}")
@router.post("/{subject_id}/delete")
def remove_subject(subject_id: int, teacher_id: int = Depends(require_teacher)):
    """Delete a course strictly owned by the authenticated teacher (removes enrollments and attendance logs)."""
    sub = get_subject_with_teacher(subject_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Course not found.")
    if int(sub.get("teacher_id") or 0) != int(teacher_id):
        raise HTTPException(status_code=403, detail="Access denied: you can only delete your own courses.")
    try:
        deleted = delete_subject(subject_id, teacher_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Course not found or already deleted.")
        return {
            "success": True,
            "deleted_subject_id": subject_id,
            "message": "Course, enrollments, and attendance records deleted successfully.",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to delete course right now.")


@router.get("/{subject_id}/roster")
def read_subject_roster(subject_id: int, teacher_id: int = Depends(require_teacher)):
    """Teacher roster view: strictly scoped to subjects owned by the logged-in teacher."""
    try:
        data, code = get_subject_roster_for_teacher(subject_id, teacher_id)
        if code == "NOT_FOUND":
            raise HTTPException(status_code=404, detail="Course not found.")
        if code == "FORBIDDEN":
            raise HTTPException(status_code=403, detail="Access denied: you can only manage rosters for your own courses.")
        return {"success": True, **data}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load course roster right now.")


@router.post("/{subject_id}/roster/enroll")
def teacher_enroll_in_subject(
    subject_id: int,
    req: TeacherRosterEnrollRequest,
    teacher_id: int = Depends(require_teacher),
):
    """Allow teacher to enroll any student into their own course."""
    try:
        row, code = teacher_enroll_student(subject_id, teacher_id, req.student_id)
        if code == "SUBJECT_NOT_FOUND":
            raise HTTPException(status_code=404, detail="Course not found.")
        if code == "FORBIDDEN":
            raise HTTPException(status_code=403, detail="Access denied: you can only manage your own courses.")
        if code == "STUDENT_NOT_FOUND":
            raise HTTPException(status_code=404, detail="Student not found.")
        if code == "ALREADY_ENROLLED":
            raise HTTPException(status_code=400, detail="Student is already enrolled in this course.")
        return {"success": True, "data": row, "message": "Student enrolled in course."}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to enroll student right now.")


@router.delete("/{subject_id}/roster/unenroll")
def teacher_unenroll_from_subject(
    subject_id: int,
    student_id: int = Query(..., gt=0),
    teacher_id: int = Depends(require_teacher),
):
    """Allow teacher to unenroll any student from their own course."""
    try:
        data, code = teacher_unenroll_student(subject_id, teacher_id, student_id)
        if code == "SUBJECT_NOT_FOUND":
            raise HTTPException(status_code=404, detail="Course not found.")
        if code == "FORBIDDEN":
            raise HTTPException(status_code=403, detail="Access denied: you can only manage your own courses.")
        return {"success": True, "data": data, "message": "Student removed from course roster."}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to remove student from course right now.")
