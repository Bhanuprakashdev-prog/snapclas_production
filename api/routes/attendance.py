from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Form, Query
from typing import List, Dict, Any, Optional
from pydantic import BaseModel
import time
import hashlib
import os
import numpy as np
from PIL import Image
import io
from datetime import datetime, timezone

from api.routes.requests import require_teacher
from src.database.db import (
    create_attendance,
    get_attendance_for_teacher,
    get_attendance_records_for_teacher,
    get_existing_attendance_map,
    get_student_attendance,
    get_student_by_id,
    get_subject_with_teacher,
    has_accepted_semester_transition,
    insert_attendance_deduped,
    is_student_in_subject_semester,
    normalize_semester_token,
    to_ist_date_str,
)
from src.database.config import supabase
from src.pipelines.face_pipeline import predict_attendance

router = APIRouter()

def get_secret() -> str:
    return os.environ.get("SUPABASE_KEY", "fallback-secret-12345")

@router.get("/qr-token")
def get_qr_token(subject_id: str):
    """Generate a time-bucketed QR token rotating every 5 seconds."""
    bucket = int(time.time()) // 5
    raw = f"{subject_id}:{bucket}:{get_secret()}"
    token = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return {"token": token, "bucket": bucket}

def verify_qr_token(subject_id: str, token: str) -> bool:
    """Verify the token is valid for the current bucket, or previous/next to account for slight latency."""
    current_bucket = int(time.time()) // 5
    for b in [current_bucket, current_bucket - 1, current_bucket + 1]:
        raw = f"{subject_id}:{b}:{get_secret()}"
        expected = hashlib.sha256(raw.encode()).hexdigest()[:12]
        if expected == token:
            return True
    return False

class AttendanceLog(BaseModel):
    student_id: int
    subject_id: int
    is_present: bool
    method: Optional[str] = "manual"

class MarkBatchRequest(BaseModel):
    logs: List[AttendanceLog]
    timestamp: Optional[str] = None

@router.post("/mark-batch")
def mark_attendance_batch(request: MarkBatchRequest):
    if not request.logs:
        raise HTTPException(status_code=400, detail="Attendance log list cannot be empty.")

    student_ids = list({log.student_id for log in request.logs})
    subject_ids = list({log.subject_id for log in request.logs})

    stu_res = supabase.table("students").select("student_id, semester").in_("student_id", student_ids).execute()
    sub_res = supabase.table("subjects").select("subject_id, semester").in_("subject_id", subject_ids).execute()
    enr_res = (
        supabase.table("subject_students")
        .select("student_id, subject_id")
        .in_("subject_id", subject_ids)
        .in_("student_id", student_ids)
        .execute()
    )

    stu_map = {row["student_id"]: row for row in (stu_res.data or [])}
    sub_map = {row["subject_id"]: row for row in (sub_res.data or [])}
    enrolled_pairs = {(row["student_id"], row["subject_id"]) for row in (enr_res.data or [])}

    for log in request.logs:
        stu = stu_map.get(log.student_id)
        sub = sub_map.get(log.subject_id)
        if not stu:
            raise HTTPException(status_code=404, detail=f"Student #{log.student_id} not found.")
        if not sub:
            raise HTTPException(status_code=404, detail=f"Course #{log.subject_id} not found.")
        if not is_student_in_subject_semester(stu, sub):
            raise HTTPException(status_code=403, detail="Attendance cannot be marked for previous semester subjects.")
        if (log.student_id, log.subject_id) not in enrolled_pairs:
            raise HTTPException(status_code=403, detail="Student is not enrolled in this current-semester subject.")

    timestamp = request.timestamp or datetime.now(timezone.utc).isoformat()
    db_logs = [
        {
            "student_id": log.student_id,
            "subject_id": log.subject_id,
            "timestamp": timestamp,
            "is_present": log.is_present,
            "method": (log.method or "manual").strip() or "manual",
        }
        for log in request.logs
    ]
    try:
        res = insert_attendance_deduped(db_logs)
        return {
            "success": True,
            "count": len(res["inserted"]),
            "skipped_already_marked": len(res["skipped_existing"]),
            "data": res["inserted"],
        }
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to save attendance batch.")

@router.post("/photo-preview")
@router.post("/photo-scan")
@router.post("/recognize-multi")
async def photo_scan(
    subject_id: int = Form(...),
    image: UploadFile = File(...),
    commit: bool = Form(True),
):
    """Process a classroom photo against current-semester enrolled students. If commit=False, returns preview without saving."""
    sub = get_subject_with_teacher(subject_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Course not found.")

    content = await image.read()
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img_np = np.array(img)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image file")
    
    # Get enrolled students with details for this subject
    res = (
        supabase.table("subject_students")
        .select("student_id, students(student_id, name, enrollment_number, semester)")
        .eq("subject_id", subject_id)
        .execute()
    )
    enrolled_rows = res.data or []
    if not enrolled_rows:
        raise HTTPException(status_code=404, detail="No students are enrolled in this course yet.")

    eligible_rows = [
        row for row in enrolled_rows
        if row.get("students") and is_student_in_subject_semester(row.get("students"), sub)
    ]
    if not eligible_rows:
        raise HTTPException(
            status_code=403,
            detail="Attendance cannot be marked for previous semester subjects. No enrolled students are active in this semester.",
        )

    candidate_ids = [row["student_id"] for row in eligible_rows]
    
    detected, _, num_faces = predict_attendance(
        img_np, allow_single_student=True, candidate_student_ids=candidate_ids
    )

    today_ist = to_ist_date_str()
    existing_today_map = get_existing_attendance_map(candidate_ids, [subject_id], target_dates={today_ist})

    review_list = []
    present_ids = []
    absent_ids = []
    already_marked_count = 0
    for row in eligible_rows:
        sid = row["student_id"]
        stu = row.get("students") or {}
        existing_entry = existing_today_map.get((sid, subject_id, today_ist))
        if existing_entry:
            already_marked_count += 1
            is_pres = bool(existing_entry.get("is_present"))
            raw_m = str(existing_entry.get("method") or "qr").strip().lower()
            existing_label = _ATTENDANCE_METHOD_LABELS.get(raw_m, raw_m.replace("_", " ").title())
        else:
            is_pres = sid in detected
            existing_label = None

        if is_pres:
            present_ids.append(sid)
        else:
            absent_ids.append(sid)
        review_list.append({
            "student_id": sid,
            "name": stu.get("name") or f"Student #{sid}",
            "enrollment_number": stu.get("enrollment_number") or "--",
            "semester": stu.get("semester"),
            "is_present": is_pres,
            "already_marked_today": bool(existing_entry),
            "existing_method_label": existing_label,
        })

    review_list.sort(key=lambda item: (not item["is_present"], (item["name"] or "").lower()))
    skipped_old = len(enrolled_rows) - len(eligible_rows)

    if not commit:
        return {
            "success": True,
            "committed": False,
            "subject_id": subject_id,
            "faces_detected": num_faces,
            "students_matched": len(present_ids),
            "present_ids": present_ids,
            "detected_student_ids": present_ids,
            "absent_ids": absent_ids,
            "review_list": review_list,
            "already_marked_count": already_marked_count,
            "skipped_previous_semester": skipped_old,
            "method": "photo",
        }

    timestamp = datetime.now(timezone.utc).isoformat()
    logs = [
        {
            "student_id": item["student_id"],
            "subject_id": subject_id,
            "timestamp": timestamp,
            "is_present": item["is_present"],
            "method": "photo",
        }
        for item in review_list
    ]
    
    dedupe_res = insert_attendance_deduped(logs) if logs else {"inserted": [], "skipped_existing": []}
    
    return {
        "success": True,
        "committed": True,
        "faces_detected": num_faces, 
        "students_matched": len(present_ids),
        "saved_count": len(dedupe_res["inserted"]),
        "skipped_already_marked": len(dedupe_res["skipped_existing"]),
        "present_ids": present_ids,
        "detected_student_ids": present_ids,
        "absent_ids": absent_ids,
        "review_list": review_list,
        "skipped_previous_semester": skipped_old,
        "method": "photo",
        "timestamp": timestamp,
    }


class PhotoConfirmEntry(BaseModel):
    student_id: int
    is_present: bool


class PhotoConfirmRequest(BaseModel):
    subject_id: int
    entries: List[PhotoConfirmEntry]


@router.post("/photo-confirm")
def confirm_photo_attendance(
    payload: PhotoConfirmRequest,
    teacher_id: int = Depends(require_teacher),
):
    """Persist reviewed Present/Absent photo attendance logs strictly for the owning teacher's current-semester course."""
    sub = get_subject_with_teacher(payload.subject_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Course not found.")
    if int(sub.get("teacher_id") or 0) != int(teacher_id):
        raise HTTPException(status_code=403, detail="Access denied: you can only confirm attendance for your own courses.")
    if not payload.entries:
        raise HTTPException(status_code=400, detail="No student attendance entries to save.")

    enr_res = (
        supabase.table("subject_students")
        .select("student_id, students(student_id, semester)")
        .eq("subject_id", payload.subject_id)
        .execute()
    )
    eligible_ids = {
        row["student_id"]
        for row in (enr_res.data or [])
        if row.get("students") and is_student_in_subject_semester(row.get("students"), sub)
    }

    timestamp = datetime.now(timezone.utc).isoformat()
    db_logs = [
        {
            "student_id": item.student_id,
            "subject_id": payload.subject_id,
            "timestamp": timestamp,
            "is_present": item.is_present,
            "method": "photo",
        }
        for item in payload.entries
        if item.student_id in eligible_ids
    ]
    if not db_logs:
        raise HTTPException(
            status_code=403,
            detail="Attendance cannot be marked for previous semester subjects or unenrolled students.",
        )

    try:
        dedupe_res = insert_attendance_deduped(db_logs)
        inserted_rows = dedupe_res["inserted"]
        skipped_count = len(dedupe_res["skipped_existing"])
        present_count = sum(1 for row in inserted_rows if row.get("is_present"))
        absent_count = len(inserted_rows) - present_count
        if len(inserted_rows) == 0 and skipped_count > 0:
            msg = f"All {skipped_count} student(s) already have attendance recorded today. Original entries preserved."
        elif skipped_count > 0:
            msg = f"Saved {len(inserted_rows)} new record(s) ({present_count} present, {absent_count} absent); {skipped_count} already marked today kept unchanged."
        else:
            msg = f"Saved photo attendance: {present_count} present, {absent_count} absent."
        return {
            "success": True,
            "saved_count": len(inserted_rows),
            "skipped_already_marked": skipped_count,
            "present_count": present_count,
            "absent_count": absent_count,
            "timestamp": timestamp,
            "message": msg,
        }
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to save photo attendance right now.")

@router.post("/qr-checkin")
def qr_checkin(
    subject_id: int = Form(...),
    token: str = Form(...),
    student_id: int = Form(...)
):
    """Direct live QR scan check-in restricted strictly to enrolled current-semester subjects (1 entry per day)."""
    if not verify_qr_token(str(subject_id), token):
        raise HTTPException(status_code=400, detail="Invalid or expired QR token. Please scan the current rotating code.")

    stu = get_student_by_id(student_id)
    sub = get_subject_with_teacher(subject_id)
    if not stu:
        raise HTTPException(status_code=404, detail="Student profile not found.")
    if not sub:
        raise HTTPException(status_code=404, detail="Course not found.")

    if not is_student_in_subject_semester(stu, sub):
        raise HTTPException(status_code=403, detail="Attendance cannot be marked for previous semester subjects.")
    
    # Check if student is enrolled in this subject
    enrollment = supabase.table("subject_students").select("id").eq("student_id", student_id).eq("subject_id", subject_id).execute()
    if not enrollment.data:
        if normalize_semester_token(stu.get("semester")) == "5" and normalize_semester_token(sub.get("semester")) == "6":
            if not has_accepted_semester_transition(student_id, "6"):
                raise HTTPException(
                    status_code=403,
                    detail="Cannot enroll or mark attendance in Semester 6 from Semester 5 without accepting your teacher's Semester Transition Request."
                )
        raise HTTPException(status_code=403, detail="You are not enrolled in this current-semester subject. Please join the course first.")

    today_ist = to_ist_date_str()
    existing_map = get_existing_attendance_map([student_id], [subject_id], target_dates={today_ist})
    existing = existing_map.get((int(student_id), int(subject_id), today_ist))
    if existing:
        raw_m = str(existing.get("method") or "qr").strip().lower()
        method_label = _ATTENDANCE_METHOD_LABELS.get(raw_m, raw_m.replace("_", " ").title())
        return {
            "success": True,
            "already_marked": True,
            "student_id": student_id,
            "existing_method": raw_m,
            "message": f"Attendance already marked today via {method_label}. Original record kept.",
        }

    timestamp = datetime.now(timezone.utc).isoformat()
    dedupe_res = insert_attendance_deduped([{
        "student_id": student_id,
        "subject_id": subject_id,
        "timestamp": timestamp,
        "is_present": True,
        "method": "qr",
    }])
    if not dedupe_res["inserted"] and dedupe_res["skipped_existing"]:
        return {
            "success": True,
            "already_marked": True,
            "student_id": student_id,
            "message": "Attendance already marked today for this subject. Original record kept.",
        }
    
    return {"success": True, "already_marked": False, "message": "Attendance successfully verified and recorded!", "student_id": student_id}

@router.post("/qr-submit")
async def qr_submit(
    subject_id: int = Form(...),
    token: str = Form(...),
    image: UploadFile = File(...)
):
    """Student submits FaceID + QR token from their own device (1 entry per day)."""
    if not verify_qr_token(str(subject_id), token):
        raise HTTPException(status_code=400, detail="Invalid or expired QR token")

    sub = get_subject_with_teacher(subject_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Course not found.")
    
    content = await image.read()
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img_np = np.array(img)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image file")
    
    detected, _, num_faces = predict_attendance(img_np, allow_single_student=True)
    
    if len(detected) != 1:
        raise HTTPException(status_code=400, detail="Must show exactly one face.")
    
    student_id = list(detected.keys())[0]
    stu = get_student_by_id(student_id)
    if not stu:
        raise HTTPException(status_code=404, detail="Student profile not found.")
    if not is_student_in_subject_semester(stu, sub):
        raise HTTPException(status_code=403, detail="Attendance cannot be marked for previous semester subjects.")

    enrollment = supabase.table("subject_students").select("id").eq("student_id", student_id).eq("subject_id", subject_id).execute()
    if not enrollment.data:
        raise HTTPException(status_code=403, detail="Student is not enrolled in this current-semester subject.")

    today_ist = to_ist_date_str()
    existing_map = get_existing_attendance_map([student_id], [subject_id], target_dates={today_ist})
    existing = existing_map.get((int(student_id), int(subject_id), today_ist))
    if existing:
        raw_m = str(existing.get("method") or "qr").strip().lower()
        method_label = _ATTENDANCE_METHOD_LABELS.get(raw_m, raw_m.replace("_", " ").title())
        return {
            "success": True,
            "already_marked": True,
            "student_id": student_id,
            "existing_method": raw_m,
            "message": f"Attendance already marked today via {method_label}. Original record kept.",
        }
    
    # Log attendance
    timestamp = datetime.now(timezone.utc).isoformat()
    insert_attendance_deduped([{
        "student_id": student_id,
        "subject_id": subject_id,
        "timestamp": timestamp,
        "is_present": True,
        "method": "qr_face",
    }])
    
    return {"success": True, "already_marked": False, "message": "Attendance marked securely.", "student_id": student_id}

@router.post("/voice-scan")
@router.post("/recognize-voice")
async def voice_scan(
    subject_id: int = Form(...),
    audio: UploadFile = File(...)
):
    """Classroom voice roll-call speaker identification using 128-d Librosa Acoustic Embeddings."""
    sub = get_subject_with_teacher(subject_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Course not found.")

    content = await audio.read()
    if not content:
        raise HTTPException(status_code=400, detail="No audio data received.")
    
    try:
        from src.pipelines.voice_pipeline import process_bulk_audio
        
        # 1. Fetch enrolled students for this course & filter to active semester
        enrolled_res = supabase.table("subject_students").select("*, students(*)").eq("subject_id", subject_id).execute()
        enrolled_students = enrolled_res.data or []
        
        if not enrolled_students:
            raise HTTPException(status_code=404, detail="No students enrolled in this course.")

        eligible_students = [
            s for s in enrolled_students
            if s.get("students") and is_student_in_subject_semester(s.get("students"), sub)
        ]
        if not eligible_students:
            raise HTTPException(
                status_code=403,
                detail="Attendance cannot be marked for previous semester subjects. No enrolled students are active in this semester.",
            )
            
        candidates_dict = {
            s["students"]["student_id"]: s["students"]["voice_embedding"]
            for s in eligible_students
            if s.get("students") and s["students"].get("voice_embedding")
        }
        
        if not candidates_dict:
            raise HTTPException(status_code=400, detail="Enrolled current-semester students do not have registered voice biometric profiles yet.")
            
        # 2. Process audio & identify speakers
        detected_scores = process_bulk_audio(content, candidates_dict, filename=audio.filename)
        
        # 3. Log attendance only for eligible current-semester enrolled students
        timestamp = datetime.now(timezone.utc).isoformat()
        logs_to_create = []
        detected_info = []
        absent_ids = []
        
        for node in eligible_students:
            student = node["students"]
            sid = student["student_id"]
            score = detected_scores.get(sid, 0.0)
            is_present = bool(score > 0)
            
            if is_present:
                detected_info.append({
                    "student_id": sid,
                    "name": student.get("name", f"Student #{sid}"),
                    "confidence": round(score * 100, 1)
                })
            else:
                absent_ids.append(sid)
                
            logs_to_create.append({
                "student_id": sid,
                "subject_id": subject_id,
                "timestamp": timestamp,
                "is_present": is_present,
                "method": "voice",
            })
            
        dedupe_res = insert_attendance_deduped(logs_to_create)
        skipped_count = len(dedupe_res["skipped_existing"])
        saved_count = len(dedupe_res["inserted"])
        msg = f"Voice roll-call verified: {len(detected_info)} present, {len(absent_ids)} absent ({saved_count} saved)."
        if skipped_count > 0:
            msg = f"Voice roll-call verified: {saved_count} saved, {skipped_count} already marked today kept unchanged."

        return {
            "success": True,
            "subject_id": subject_id,
            "total_enrolled": len(eligible_students),
            "detected_students": detected_info,
            "absent_ids": absent_ids,
            "saved_count": saved_count,
            "skipped_already_marked": skipped_count,
            "method": "voice",
            "timestamp": timestamp,
            "message": msg,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to process classroom voice audio. Please ensure a valid audio file is uploaded.")


_ATTENDANCE_METHOD_LABELS = {
    "qr": "QR Code",
    "qr_face": "QR + Face",
    "face": "Face Recognition",
    "photo": "Photo",
    "voice": "Voice Pipeline",
    "manual": "Manual / Batch",
}


@router.get("/teacher/records")
def get_teacher_attendance_records(
    subject_id: Optional[int] = Query(default=None),
    semester: Optional[str] = Query(default=None),
    teacher_id: int = Depends(require_teacher),
):
    """Strictly teacher-scoped attendance records across only the logged-in teacher's own subjects and optional semester."""
    try:
        data, code = get_attendance_records_for_teacher(
            teacher_id, subject_id=subject_id, semester=semester
        )
        if code == "FORBIDDEN":
            raise HTTPException(status_code=403, detail="Access denied: you can only view attendance records for your own courses.")
        for rec in data.get("records", []):
            raw_m = str(rec.get("method") or "qr").strip().lower()
            rec["method_label"] = _ATTENDANCE_METHOD_LABELS.get(raw_m, raw_m.replace("_", " ").title())
        return {"success": True, **data}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load attendance records right now.")
