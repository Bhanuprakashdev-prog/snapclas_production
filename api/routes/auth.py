from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Form, Request
from pydantic import BaseModel
from typing import Optional
import numpy as np
from PIL import Image
import io

import re
from src.database.db import (
    teacher_login,
    create_teacher,
    create_student,
    check_teacher_exists,
    get_student_by_id,
    check_enrollment_exists,
)
from src.pipelines.face_pipeline import predict_attendance, get_face_embeddings
from src.utils.security import generate_session_token, verify_session_token

router = APIRouter()

class TeacherLoginModel(BaseModel):
    username: str
    password: str

class TeacherRegisterModel(BaseModel):
    name: str
    username: str
    password: str

class TeacherProfileModel(BaseModel):
    name: str
    username: str
    password: Optional[str] = None
    department: Optional[str] = None
    contact: Optional[str] = None
    bio: Optional[str] = None

@router.get("/verify-session")
async def verify_user_session(req: Request):
    """Stateless cryptographic session token validator."""
    auth_header = req.headers.get("authorization", "")
    token = auth_header.replace("Bearer ", "").strip() if "Bearer " in auth_header else req.headers.get("x-auth-token")
    if not token:
        raise HTTPException(status_code=401, detail="No session token provided.")
    claims = verify_session_token(token)
    if not claims:
        raise HTTPException(status_code=401, detail="Session expired or invalid.")
    return {"success": True, "claims": claims}

@router.post("/teacher/login")
async def login_teacher(req: Request):
    """Support both JSON payload and Form data for teacher login."""
    content_type = req.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await req.json()
        username = body.get("username", "")
        password = body.get("password", "")
    else:
        form = await req.form()
        username = form.get("username", "")
        password = form.get("password", "")

    if not username or not password:
        raise HTTPException(status_code=400, detail="Username and password are required.")

    teacher = teacher_login(username, password)
    if teacher:
        token = generate_session_token(teacher["teacher_id"], "teacher", ttl_seconds=28800)
        return {
            "success": True, 
            "teacher": teacher, 
            "token": token,
            "expires_in": 28800
        }
    raise HTTPException(status_code=401, detail="Invalid username or password")

@router.post("/teacher/register")
async def register_teacher(req: Request):
    """Support both JSON payload and Form data for teacher registration."""
    content_type = req.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await req.json()
        name = body.get("name", "")
        username = body.get("username", "")
        password = body.get("password", "")
    else:
        form = await req.form()
        name = form.get("name", "")
        username = form.get("username", "")
        password = form.get("password", "")

    if not name or not username or not password:
        raise HTTPException(status_code=400, detail="Name, username, and password are required.")

    if check_teacher_exists(username):
        raise HTTPException(status_code=400, detail="Username is already taken")
    try:
        teacher = create_teacher(username, password, name)
        return {"success": True, "message": "Registered successfully. You can now log in."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.put("/teacher/profile/{teacher_id}")
async def update_teacher_endpoint(teacher_id: int, req: Request):
    """Support both JSON payload and Form data for teacher profile updates."""
    content_type = req.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await req.json()
        name = body.get("name")
        username = body.get("username")
        password = body.get("password")
        department = body.get("department")
        contact = body.get("contact")
        bio = body.get("bio")
    else:
        form = await req.form()
        name = form.get("name")
        username = form.get("username")
        password = form.get("password")
        department = form.get("department")
        contact = form.get("contact")
        bio = form.get("bio")

    if not name or not username:
        raise HTTPException(status_code=400, detail="Name and username are required.")

    try:
        from src.database.db import update_teacher_profile
        updated = update_teacher_profile(teacher_id, name, username, password, department, contact, bio)
        if not updated:
            raise HTTPException(status_code=404, detail="Teacher not found or update failed")
        return {"success": True, "teacher": updated[0], "message": "Profile updated successfully."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/student/profile")
async def get_authenticated_student_profile(req: Request):
    """Return profile details for the authenticated student session."""
    auth_header = req.headers.get("authorization", "")
    token = auth_header.replace("Bearer ", "").strip() if "Bearer " in auth_header else req.headers.get("x-auth-token")
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    claims = verify_session_token(token, expected_role="student")
    if not claims or not claims.get("sub"):
        raise HTTPException(status_code=401, detail="Session expired or invalid. Please sign in again.")
    try:
        student_id = int(claims["sub"])
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid session.")

    student = get_student_by_id(student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found.")
    return {"success": True, "student": student}


@router.post("/student/face-login")
async def student_face_login(image: UploadFile = File(...)):
    content = await image.read()
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img_np = np.array(img)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image file")
    
    detected, all_students, num_faces = predict_attendance(img_np, allow_single_student=True)
    
    if len(detected) == 1:
        student_id = list(detected.keys())[0]
        profile = get_student_by_id(student_id) or {"student_id": student_id}
        token = generate_session_token(student_id, "student", ttl_seconds=86400)
        return {
            "success": True,
            "student_id": student_id,
            "name": profile.get("name"),
            "enrollment_number": profile.get("enrollment_number"),
            "semester": profile.get("semester"),
            "voice_enrolled": profile.get("voice_enrolled", False),
            "student": profile,
            "token": token,
            "expires_in": 86400
        }
    elif len(detected) > 1:
        raise HTTPException(status_code=400, detail="Multiple faces detected. Please show only one face.")
    else:
        raise HTTPException(status_code=404, detail="Face not recognized or not found.")

@router.post("/student/register")
async def student_register(
    name: str = Form(...),
    enrollment_number: str = Form(...),
    semester: str = Form(...),
    image: UploadFile = File(...)
):
    clean_name = name.strip()
    clean_enrollment = enrollment_number.strip().upper()
    clean_semester = semester.strip()

    if len(clean_name) < 2 or len(clean_name) > 255:
        raise HTTPException(status_code=400, detail="Full name must be between 2 and 255 characters.")
    if not re.match(r"^[A-Za-z0-9\-_/]{2,50}$", clean_enrollment):
        raise HTTPException(status_code=400, detail="Enrollment number must be 2-50 characters (letters, digits, '-', '_', '/').")
    if not clean_semester or len(clean_semester) > 20:
        raise HTTPException(status_code=400, detail="Please select or enter a valid semester.")

    if check_enrollment_exists(clean_enrollment):
        raise HTTPException(status_code=400, detail="Enrollment number is already registered.")

    content = await image.read()
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
        img_np = np.array(img)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image file")
    
    try:
        encodings = get_face_embeddings(img_np)
        if len(encodings) == 0:
            raise HTTPException(status_code=400, detail="No face detected in the image.")
        if len(encodings) > 1:
            raise HTTPException(status_code=400, detail="Multiple faces detected. Show only one.")
        
        face_embedding = encodings[0].tolist()
        student = create_student(
            clean_name,
            face_embedding=face_embedding,
            voice_embedding=None,
            enrollment_number=clean_enrollment,
            semester=clean_semester,
        )
        
        # After a new student is added, clear the cache to retrain
        from src.pipelines.face_pipeline import train_classifier
        train_classifier()
        
        created_row = student[0] if isinstance(student, list) and student else (student if isinstance(student, dict) else {})
        s_id = created_row.get("student_id")
        token = generate_session_token(s_id, "student", ttl_seconds=86400) if s_id else None

        safe_student = {
            "student_id": s_id,
            "name": created_row.get("name", clean_name),
            "enrollment_number": created_row.get("enrollment_number", clean_enrollment),
            "semester": created_row.get("semester", clean_semester),
            "voice_enrolled": False,
        }

        return {
            "success": True,
            "student": safe_student,
            "student_id": s_id,
            "name": safe_student["name"],
            "enrollment_number": safe_student["enrollment_number"],
            "semester": safe_student["semester"],
            "token": token,
            "expires_in": 86400,
        }
    except HTTPException:
        raise
    except Exception as e:
        err_msg = str(e).lower()
        if "duplicate key" in err_msg or "unique constraint" in err_msg or "enrollment_number" in err_msg:
            raise HTTPException(status_code=400, detail="Enrollment number is already registered.")
        raise HTTPException(status_code=500, detail="Student registration failed. Please try again.")

@router.post("/student/voice-enroll")
async def student_voice_enroll(
    student_id: int = Form(...),
    audio: UploadFile = File(...)
):
    """Enroll student voice biometric profile (128-d acoustic embedding)."""
    content = await audio.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty audio recording.")
    
    try:
        from src.pipelines.voice_pipeline import get_voice_embedding
        emb = get_voice_embedding(content, filename=audio.filename)
        if not emb:
            raise HTTPException(status_code=400, detail="Could not extract voice embedding. Please speak clearly for at least 1-2 seconds.")
        
        from src.database.config import supabase
        supabase.table("students").update({"voice_embedding": emb}).eq("student_id", student_id).execute()
        return {"success": True, "student_id": student_id, "message": "Voice biometric vector enrolled successfully."}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to process audio for voice enrollment. Please record or upload a clear audio clip.")
