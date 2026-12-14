from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from typing import List, Literal, Optional

from src.database.db import (
    accept_semester_transition,
    create_semester_transition_requests,
    create_student_request,
    decline_semester_transition,
    get_request_subject_options,
    get_semester_transitions_for_student,
    get_semester_transitions_for_teacher,
    get_student_by_id,
    get_student_requests_by_student,
    get_student_requests_by_teacher,
    get_students_for_transition,
    get_subject_with_teacher,
    get_unread_transition_counts,
    mark_student_transitions_read,
    normalize_semester_token,
    update_student_request_status,
)
from src.utils.security import verify_session_token

router = APIRouter()


def _extract_bearer_token(req: Request) -> str:
    auth_header = req.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return (req.headers.get("x-auth-token") or "").strip()


def require_student(req: Request) -> int:
    token = _extract_bearer_token(req)
    if not token:
        raise HTTPException(status_code=401, detail="Student authentication required.")
    claims = verify_session_token(token, expected_role="student")
    if not claims or not claims.get("sub"):
        raise HTTPException(status_code=401, detail="Student session expired or invalid. Please sign in again.")
    try:
        return int(claims["sub"])
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid student session.")


def require_teacher(req: Request) -> int:
    token = _extract_bearer_token(req)
    if not token:
        raise HTTPException(status_code=401, detail="Faculty authentication required.")
    claims = verify_session_token(token, expected_role="teacher")
    if not claims or not claims.get("sub"):
        raise HTTPException(status_code=401, detail="Faculty session expired or invalid. Please sign in again.")
    try:
        return int(claims["sub"])
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid faculty session.")


class CreateRequestPayload(BaseModel):
    subject_id: int = Field(..., gt=0)
    category: str = Field(..., min_length=2, max_length=80)
    title: str = Field(..., min_length=3, max_length=150)
    description: str = Field(..., min_length=5, max_length=2000)


class UpdateRequestStatusPayload(BaseModel):
    status: Literal["open", "resolved"]


@router.get("/options")
def list_request_options(student_id: int = Depends(require_student)):
    """List courses and their faculty so the logged-in student can address a request."""
    try:
        options = get_request_subject_options(student_id)
        return {"success": True, "options": options}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load subject options right now.")


@router.post("")
def submit_student_request(payload: CreateRequestPayload, student_id: int = Depends(require_student)):
    """Submit a problem/issue request from the authenticated student to a course teacher."""
    category = payload.category.strip()
    title = payload.title.strip()
    description = payload.description.strip()

    if len(category) < 2:
        raise HTTPException(status_code=400, detail="Please choose a valid problem category.")
    if len(title) < 3:
        raise HTTPException(status_code=400, detail="Problem subject/title must be at least 3 characters.")
    if len(description) < 5:
        raise HTTPException(status_code=400, detail="Please describe the problem in at least 5 characters.")

    subject = get_subject_with_teacher(payload.subject_id)
    if not subject:
        raise HTTPException(status_code=404, detail="Selected course was not found.")

    teacher_id = subject.get("teacher_id")
    if not teacher_id:
        raise HTTPException(status_code=400, detail="This course does not have an assigned teacher.")

    try:
        created = create_student_request(
            student_id=student_id,
            subject_id=payload.subject_id,
            teacher_id=int(teacher_id),
            category=category,
            title=title,
            description=description,
        )
        return {"success": True, "request": created, "message": "Request submitted to faculty."}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to submit request. Please try again.")


@router.get("/student")
def list_student_requests(student_id: int = Depends(require_student)):
    """Fetch all problem requests submitted by the authenticated student."""
    try:
        rows = get_student_requests_by_student(student_id)
        return {"success": True, "requests": rows}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load your submitted requests.")


@router.get("/teacher")
def list_teacher_requests(
    status: Optional[str] = Query(default=None),
    teacher_id: int = Depends(require_teacher),
):
    """Fetch all incoming student problem requests assigned to the authenticated teacher."""
    status_filter = status.strip().lower() if status else None
    if status_filter and status_filter not in ("open", "resolved"):
        raise HTTPException(status_code=400, detail="Status filter must be 'open' or 'resolved'.")

    try:
        rows = get_student_requests_by_teacher(teacher_id, status_filter=status_filter)
        return {"success": True, "requests": rows}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load student requests.")


@router.patch("/{request_id}/status")
def change_request_status(
    request_id: int,
    payload: UpdateRequestStatusPayload,
    teacher_id: int = Depends(require_teacher),
):
    """Update the status (open/resolved) of a student request owned by the authenticated teacher."""
    if request_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid request ID.")
    try:
        updated = update_student_request_status(request_id, teacher_id, payload.status)
        if not updated:
            raise HTTPException(status_code=404, detail="Request not found or access denied.")
        return {"success": True, "request": updated, "message": f"Request marked as {payload.status}."}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to update request status.")


class SemesterTransitionCreatePayload(BaseModel):
    student_ids: List[int] = Field(..., min_length=1, max_length=500)
    target_semester: str = Field(..., min_length=1, max_length=20)
    subject_ids: List[int] = Field(..., min_length=1, max_length=50)
    message: Optional[str] = Field(default=None, max_length=500)


@router.get("/semester-transition/students")
def list_students_for_semester_transition(teacher_id: int = Depends(require_teacher)):
    """List students for faculty to target with a semester transition request."""
    try:
        students = get_students_for_transition(teacher_id)
        return {"success": True, "students": students}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load students list right now.")


@router.post("/semester-transition")
def send_semester_transition(
    payload: SemesterTransitionCreatePayload,
    teacher_id: int = Depends(require_teacher),
):
    """Send semester upgrade/transition requests with target semester and subjects to student(s)."""
    target_sem = payload.target_semester.strip()
    target_sem_norm = normalize_semester_token(target_sem)
    if not target_sem_norm:
        raise HTTPException(status_code=400, detail="Please specify the target semester.")

    clean_message = payload.message.strip() if payload.message else None
    valid_subject_ids = []
    for sid in dict.fromkeys(payload.subject_ids):
        if sid <= 0:
            raise HTTPException(status_code=400, detail="Invalid subject selected.")
        sub = get_subject_with_teacher(sid)
        if not sub:
            raise HTTPException(status_code=404, detail=f"Selected course #{sid} was not found.")
        if int(sub.get("teacher_id") or 0) != int(teacher_id):
            raise HTTPException(status_code=403, detail="You can only attach your own courses to a semester transition request.")
        if normalize_semester_token(sub.get("semester")) != target_sem_norm:
            raise HTTPException(
                status_code=400,
                detail=f"All selected subjects must belong to Semester {target_sem}. Previous or other semester subjects cannot be included.",
            )
        valid_subject_ids.append(sid)

    if not valid_subject_ids:
        raise HTTPException(status_code=400, detail="Please select at least one valid subject for the target semester.")

    try:
        created = create_semester_transition_requests(
            teacher_id=teacher_id,
            student_ids=payload.student_ids,
            target_semester=target_sem,
            subject_ids=valid_subject_ids,
            message=clean_message,
        )
        if not created:
            raise HTTPException(status_code=404, detail="No valid students were found for this request.")
        return {
            "success": True,
            "count": len(created),
            "requests": created,
            "message": f"Semester transition request sent to {len(created)} student(s).",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to send semester transition request right now.")


@router.get("/semester-transition/teacher")
def list_teacher_semester_transitions(teacher_id: int = Depends(require_teacher)):
    """List semester transition requests sent by the authenticated teacher."""
    try:
        rows = get_semester_transitions_for_teacher(teacher_id)
        return {"success": True, "requests": rows}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load sent semester transition requests.")


@router.get("/semester-transition/student")
def list_student_semester_notifications(student_id: int = Depends(require_student)):
    """List semester transition notifications for the authenticated student."""
    try:
        rows = get_semester_transitions_for_student(student_id)
        counts = get_unread_transition_counts(student_id)
        return {
            "success": True,
            "notifications": rows,
            "unread_count": counts["unread_count"],
            "pending_count": counts["pending_count"],
        }
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load notifications right now.")


@router.get("/semester-transition/student/unread-count")
def get_student_unread_notification_count(student_id: int = Depends(require_student)):
    """Lightweight polling endpoint for live red-dot badge updates."""
    try:
        counts = get_unread_transition_counts(student_id)
        return {"success": True, **counts}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to check notifications right now.")


@router.post("/semester-transition/student/mark-read")
def mark_student_notifications_as_read(student_id: int = Depends(require_student)):
    """Mark all semester transition notifications as read when the student views Notifications."""
    try:
        mark_student_transitions_read(student_id)
        counts = get_unread_transition_counts(student_id)
        return {"success": True, **counts}
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to update notification status.")


@router.post("/semester-transition/{transition_id}/accept")
def accept_student_semester_transition(
    transition_id: int,
    student_id: int = Depends(require_student),
):
    """1-click accept: updates student's active semester and enrolls them in target semester subjects."""
    if transition_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid notification ID.")

    try:
        updated, code = accept_semester_transition(transition_id, student_id)
        if code == "NOT_FOUND":
            raise HTTPException(status_code=404, detail="Semester transition request not found.")
        if code == "ALREADY_ACCEPTED":
            raise HTTPException(status_code=400, detail="This semester upgrade request has already been accepted.")
        if code == "NOT_PENDING":
            raise HTTPException(status_code=400, detail="This semester transition request is no longer pending.")

        student = get_student_by_id(student_id)
        return {
            "success": True,
            "transition": updated,
            "student": student,
            "message": "Semester updated and new semester subjects added to your roster!",
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to accept semester transition right now.")


@router.post("/semester-transition/{transition_id}/decline")
def decline_student_semester_transition(
    transition_id: int,
    student_id: int = Depends(require_student),
):
    """Decline a pending semester transition notification."""
    if transition_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid notification ID.")

    try:
        updated, code = decline_semester_transition(transition_id, student_id)
        if code == "NOT_FOUND":
            raise HTTPException(status_code=404, detail="Semester transition request not found.")
        if code == "NOT_PENDING":
            raise HTTPException(status_code=400, detail="This semester transition request is no longer pending.")
        return {"success": True, "transition": updated, "message": "Semester transition request declined."}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to decline request right now.")
