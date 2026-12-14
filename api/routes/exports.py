from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from typing import Optional
import io
import csv
from datetime import datetime

from api.routes.requests import require_teacher
from src.database.config import supabase
from src.database.db import get_attendance_records_for_teacher

router = APIRouter()

_METHOD_LABELS = {
    "qr": "QR Code",
    "qr_face": "QR + Face",
    "face": "Face Recognition",
    "photo": "Photo",
    "voice": "Voice Pipeline",
    "manual": "Manual / Batch",
}


def _format_method(raw: Optional[str]) -> str:
    key = str(raw or "qr").strip().lower()
    return _METHOD_LABELS.get(key, key.replace("_", " ").title() if key else "QR Code")


@router.get("/teacher/export")
def export_teacher_attendance_csv(
    subject_id: Optional[int] = Query(default=None),
    semester: Optional[str] = Query(default=None),
    teacher_id: int = Depends(require_teacher),
):
    """Export CSV strictly scoped to the logged-in teacher's own subjects, semester, and attendance records."""
    try:
        data, code = get_attendance_records_for_teacher(
            teacher_id, subject_id=subject_id, semester=semester
        )
        if code == "FORBIDDEN":
            raise HTTPException(status_code=403, detail="Access denied: you can only export records for your own courses.")

        records = data.get("records", [])
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Date", "Time", "Semester", "Subject Code", "Subject Name", "Section",
            "Student ID", "Enrollment Number", "Student Name", "Status", "Marked Through"
        ])

        for r in records:
            ts_raw = r.get("timestamp")
            date_str = "--"
            time_str = "--"
            if ts_raw:
                try:
                    dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).astimezone()
                    date_str = dt.strftime("%Y-%m-%d")
                    time_str = dt.strftime("%I:%M %p")
                except Exception:
                    date_str = str(ts_raw)

            writer.writerow([
                date_str,
                time_str,
                r.get("semester") or "--",
                r.get("subject_code", ""),
                r.get("subject_name", ""),
                r.get("section", ""),
                r.get("student_id", ""),
                r.get("enrollment_number", "--"),
                r.get("student_name", ""),
                "Present" if r.get("is_present") else "Absent",
                _format_method(r.get("method")),
            ])

        output.seek(0)
        sem_suffix = f"Sem_{semester}_" if semester and str(semester).lower() != "all" else ""
        sub_suffix = f"Subject_{subject_id}" if subject_id else "My_Courses"
        filename = f"Attendance_Report_{sem_suffix}{sub_suffix}_{datetime.now().strftime('%Y%m%d')}.csv"

        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to export attendance report right now.")

@router.get("/attendance/{subject_id}")
@router.get("/export/{subject_id}")
def export_attendance_csv(subject_id: int, teacher_id: int = Depends(require_teacher)):
    """Teacher view: Export 1-click CSV of attendance summary strictly for the logged-in teacher's course."""
    try:
        sub_res = (
            supabase.table("subjects")
            .select("subject_id, teacher_id")
            .eq("subject_id", subject_id)
            .limit(1)
            .execute()
        )
        if not sub_res.data or sub_res.data[0].get("teacher_id") != teacher_id:
            raise HTTPException(status_code=403, detail="Access denied: you can only export records for your own courses.")

        # Fetch all attendance logs for subject
        res = supabase.table("attendance_logs").select("*, students(name)").eq("subject_id", subject_id).execute()
        logs = res.data or []
        
        # Group by student
        student_data = {}
        for log in logs:
            sid = log["student_id"]
            if sid not in student_data:
                name = (log.get("students") or {}).get("name", f"Student {sid}")
                student_data[sid] = {"name": name, "total": 0, "attended": 0}
            
            student_data[sid]["total"] += 1
            if log["is_present"]:
                student_data[sid]["attended"] += 1
                
        # Generate CSV
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Student ID", "Student Name", "Total Classes", "Attended Classes", "Attendance %", "Status"])
        
        for sid, data in student_data.items():
            pct = (data["attended"] / data["total"] * 100) if data["total"] > 0 else 0
            status = "DEBARRED" if pct < 75.0 else ("WARNING" if pct < 80.0 else "SAFE")
            
            writer.writerow([
                sid,
                data["name"],
                data["total"],
                data["attended"],
                f"{pct:.1f}%",
                status
            ])
            
        output.seek(0)
        
        filename = f"Attendance_Subject_{subject_id}_{datetime.now().strftime('%Y%m%d')}.csv"
        
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to export attendance report right now.")
