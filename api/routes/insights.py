from fastapi import APIRouter, HTTPException
from typing import List, Dict, Any, Optional
import pandas as pd
from datetime import datetime
import math

from src.database.config import supabase
from src.database.db import (
    dedupe_attendance_logs_first_wins,
    get_student_attendance,
    get_student_by_id,
    to_ist_datetime,
)
from src.pipelines.risk_predictor import compute_risk

router = APIRouter()

@router.get("/risk/{subject_id}")
def get_subject_risk_radar(subject_id: int):
    """Teacher view: Get ML dropout risk for all students in a specific subject."""
    try:
        # Get all attendance logs for this subject
        res = supabase.table("attendance_logs").select("*, students(name)").eq("subject_id", subject_id).execute()
        logs = dedupe_attendance_logs_first_wins(res.data or [])
        
        # Group by student
        student_data = {}
        for log in logs:
            sid = log["student_id"]
            if sid not in student_data:
                name = log.get("students", {}).get("name", f"Student {sid}")
                student_data[sid] = {"name": name, "logs": []}
            student_data[sid]["logs"].append(log)
        
        results = []
        for sid, data in student_data.items():
            # Sort logs by timestamp to maintain sequence for SMA slope
            sorted_logs = sorted(data["logs"], key=lambda x: x["timestamp"])
            risk_profile = compute_risk(sorted_logs)
            risk_profile["student_id"] = sid
            risk_profile["name"] = data["name"]
            results.append(risk_profile)
            
        return {"success": True, "data": results}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/student-radar/{student_id}")
def get_student_radar(student_id: int, subject_id: int = None):
    """Student view: Get personalized attendance insights, what-if, and streaks."""
    try:
        query = supabase.table("attendance_logs").select("*").eq("student_id", student_id)
        if subject_id:
            query = query.eq("subject_id", subject_id)
        
        res = query.execute()
        logs = dedupe_attendance_logs_first_wins(res.data or [])
        sorted_logs = sorted(logs, key=lambda x: x["timestamp"])
        
        # Calculate Risk Profile
        risk_profile = compute_risk(sorted_logs) if sorted_logs else None
        
        # Calculate Streak
        streak = 0
        for log in reversed(sorted_logs):
            if log["is_present"]:
                streak += 1
            else:
                break
                
        # Day of week habits
        days = {"Monday": [0,0], "Tuesday": [0,0], "Wednesday": [0,0], "Thursday": [0,0], "Friday": [0,0], "Saturday": [0,0], "Sunday": [0,0]}
        for log in logs:
            try:
                dt = datetime.fromisoformat(log["timestamp"])
                day_name = dt.strftime("%A")
                days[day_name][1] += 1
                if log["is_present"]:
                    days[day_name][0] += 1
            except:
                pass
                
        habits = []
        for day, (att, tot) in days.items():
            if tot > 0:
                habits.append({"day": day, "attended": att, "total": tot, "pct": round(att/tot*100, 1)})
                
        return {
            "success": True, 
            "streak": streak,
            "risk_profile": risk_profile,
            "habits": habits,
            "total_logs": len(logs)
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/student-recovery/{student_id}")
def get_student_recovery_roadmap(student_id: int):
    """Student view: Attendance recovery calculator & subject-by-subject target roadmap."""
    try:
        res = supabase.table("attendance_logs").select("*, subjects(name, subject_code, section)").eq("student_id", student_id).execute()
        logs = dedupe_attendance_logs_first_wins(res.data or [])

        total_classes = len(logs)
        attended_classes = sum(1 for l in logs if l["is_present"])
        overall_pct = round((attended_classes / total_classes * 100), 1) if total_classes > 0 else 100.0

        # Mathematical recovery formulas (AttendSmartly methodology):
        # To reach target T_pct (e.g. 75% = 0.75): (A + N) / (Tot + N) >= 0.75 => N >= (0.75*Tot - A) / 0.25
        needed_for_75 = 0
        needed_for_85 = 0
        safe_skips = 0

        if total_classes > 0:
            if overall_pct < 75.0:
                needed_for_75 = max(0, math.ceil((0.75 * total_classes - attended_classes) / 0.25))
            else:
                safe_skips = max(0, math.floor((attended_classes - 0.75 * total_classes) / 0.75))

            if overall_pct < 85.0:
                needed_for_85 = max(0, math.ceil((0.85 * total_classes - attended_classes) / 0.15))

        # Group by subject
        subject_breakdown = {}
        for l in logs:
            sub_id = l["subject_id"]
            if sub_id not in subject_breakdown:
                sub_info = l.get("subjects", {})
                subject_breakdown[sub_id] = {
                    "subject_id": sub_id,
                    "subject_name": sub_info.get("name", f"Course #{sub_id}"),
                    "subject_code": sub_info.get("subject_code", "GEN"),
                    "section": sub_info.get("section", "A"),
                    "total": 0,
                    "attended": 0
                }
            subject_breakdown[sub_id]["total"] += 1
            if l["is_present"]:
                subject_breakdown[sub_id]["attended"] += 1

        subject_cards = []
        for sid, sub in subject_breakdown.items():
            s_tot = sub["total"]
            s_att = sub["attended"]
            s_pct = round((s_att / s_tot * 100), 1) if s_tot > 0 else 100.0
            
            s_needed = 0
            s_skips = 0
            if s_pct < 75.0:
                s_needed = max(0, math.ceil((0.75 * s_tot - s_att) / 0.25))
            else:
                s_skips = max(0, math.floor((s_att - 0.75 * s_tot) / 0.75))

            subject_cards.append({
                "subject_id": sid,
                "subject_name": sub["subject_name"],
                "subject_code": sub["subject_code"],
                "section": sub["section"],
                "total_classes": s_tot,
                "attended_classes": s_att,
                "attendance_pct": s_pct,
                "classes_needed": s_needed,
                "safe_skips": s_skips,
                "status": "SAFE" if s_pct >= 85.0 else ("WARNING" if s_pct >= 75.0 else "DEBARRED")
            })

        # Recent 10 verification history logs
        sorted_logs = sorted(logs, key=lambda x: x["timestamp"], reverse=True)[:10]
        recent_history = []
        for l in sorted_logs:
            sub_info = l.get("subjects", {})
            recent_history.append({
                "log_id": l.get("log_id"),
                "subject_name": sub_info.get("name", "Class Session"),
                "subject_code": sub_info.get("subject_code", "GEN"),
                "timestamp": l.get("timestamp"),
                "is_present": l.get("is_present", True),
                "method": "FaceID Scan"
            })

        return {
            "success": True,
            "overall_pct": overall_pct,
            "total_classes": total_classes,
            "attended_classes": attended_classes,
            "needed_for_75": needed_for_75,
            "needed_for_85": needed_for_85,
            "safe_skips": safe_skips,
            "subject_cards": subject_cards,
            "recent_history": recent_history
        }
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load recovery details.")


def _normalize_semester_label(sem_val, fallback=None):
    val = str(sem_val).strip() if sem_val is not None else ""
    if val:
        return val
    fb = str(fallback).strip() if fallback is not None else ""
    return fb if fb else "General"


def _semester_sort_key(sem_label: str):
    digits = "".join(ch for ch in sem_label if ch.isdigit())
    if digits:
        return (0, int(digits), sem_label)
    if sem_label.lower() == "general":
        return (2, 0, sem_label)
    return (1, 0, sem_label.lower())


def _standing_status(pct: Optional[float], total_classes: int) -> str:
    if total_classes == 0 or pct is None:
        return "NO_DATA"
    if pct >= 85.0:
        return "SAFE"
    if pct >= 75.0:
        return "WARNING"
    return "DEBARRED"


_METHOD_LABELS = {
    "qr": "QR Code",
    "qr_face": "QR + Face",
    "face": "Face Recognition",
    "photo": "Group Photo",
    "voice": "Voice Pipeline",
    "manual": "Manual / Batch",
}


def _compute_habits_from_logs(logs_desc):
    days = {
        "Monday": [0, 0], "Tuesday": [0, 0], "Wednesday": [0, 0],
        "Thursday": [0, 0], "Friday": [0, 0], "Saturday": [0, 0], "Sunday": [0, 0]
    }
    for l in logs_desc:
        try:
            dt = to_ist_datetime(l["timestamp"])
            day_name = dt.strftime("%A")
            if day_name in days:
                days[day_name][1] += 1
                if l.get("is_present"):
                    days[day_name][0] += 1
        except Exception:
            pass

    return [
        {"day": day, "attended": att, "total": tot, "pct": round(att / tot * 100, 1)}
        for day, (att, tot) in days.items()
        if tot > 0
    ]


def _compute_streak_from_logs(logs_desc):
    streak = 0
    for l in logs_desc:
        if l.get("is_present"):
            streak += 1
        else:
            break
    return streak


def _format_method_label(raw_method: Optional[str]) -> str:
    key = str(raw_method or "qr").strip().lower()
    if key == "photo":
        return "Photo"
    return _METHOD_LABELS.get(key, key.replace("_", " ").title() if key else "QR Code")


@router.get("/student-standing/{student_id}")
def get_student_standing(student_id: int):
    """Student Standing Gauge: semester-wise overall %, subject-wise report, timestamp entries, and methods."""
    try:
        student = get_student_by_id(student_id)
        if not student:
            raise HTTPException(status_code=404, detail="Student not found.")

        enrolled_res = (
            supabase.table("subject_students")
            .select("subject_id, subjects(subject_id, subject_code, name, section, semester)")
            .eq("student_id", student_id)
            .execute()
        )
        enrolled_rows = enrolled_res.data or []

        try:
            logs_res = (
                supabase.table("attendance_logs")
                .select("id, subject_id, timestamp, is_present, method, subjects(subject_id, subject_code, name, section, semester)")
                .eq("student_id", student_id)
                .order("timestamp", desc=True)
                .execute()
            )
        except Exception:
            logs_res = (
                supabase.table("attendance_logs")
                .select("id, subject_id, timestamp, is_present, subjects(subject_id, subject_code, name, section, semester)")
                .eq("student_id", student_id)
                .order("timestamp", desc=True)
                .execute()
            )
        raw_logs = logs_res.data or []
        logs_asc = dedupe_attendance_logs_first_wins(raw_logs)
        logs_desc = list(reversed(logs_asc))

        total_classes = len(logs_desc)
        attended_classes = sum(1 for l in logs_desc if l.get("is_present"))
        overall_pct = round((attended_classes / total_classes * 100), 1) if total_classes > 0 else 100.0
        safe_skips = (
            max(0, math.floor((attended_classes - 0.75 * total_classes) / 0.75))
            if total_classes > 0 and overall_pct >= 75.0
            else 0
        )

        # Streak & habits overall
        streak = _compute_streak_from_logs(logs_desc)
        habits = _compute_habits_from_logs(logs_desc)

        risk_profile = compute_risk(logs_asc) if logs_asc else None

        # Build subject map from both enrolled subjects and logged subjects
        student_sem = student.get("semester")
        subject_map: Dict[int, Dict[str, Any]] = {}

        for row in enrolled_rows:
            sub = row.get("subjects") or {}
            sid = row.get("subject_id") or sub.get("subject_id")
            if not sid:
                continue
            subject_map[sid] = {
                "subject_id": sid,
                "subject_code": sub.get("subject_code") or "GEN",
                "subject_name": sub.get("name") or f"Course #{sid}",
                "section": sub.get("section") or "A",
                "semester": _normalize_semester_label(sub.get("semester"), student_sem),
                "total_classes": 0,
                "attended_classes": 0,
                "records": [],
            }

        recent_records = []
        logs_by_semester_desc: Dict[str, List[Dict[str, Any]]] = {}
        for l in logs_desc:
            sid = l.get("subject_id")
            sub = l.get("subjects") or {}
            if sid not in subject_map:
                subject_map[sid] = {
                    "subject_id": sid,
                    "subject_code": sub.get("subject_code") or "GEN",
                    "subject_name": sub.get("name") or f"Course #{sid}",
                    "section": sub.get("section") or "A",
                    "semester": _normalize_semester_label(sub.get("semester"), student_sem),
                    "total_classes": 0,
                    "attended_classes": 0,
                    "records": [],
                }
            entry = subject_map[sid]
            entry["total_classes"] += 1
            is_pres = bool(l.get("is_present"))
            if is_pres:
                entry["attended_classes"] += 1
            raw_method = l.get("method") or "qr"
            method_label = _format_method_label(raw_method)

            sem_label = entry["semester"]
            logs_by_semester_desc.setdefault(sem_label, []).append(l)

            if len(entry["records"]) < 200:
                entry["records"].append({
                    "id": l.get("id"),
                    "timestamp": l.get("timestamp"),
                    "is_present": is_pres,
                    "method": raw_method,
                    "method_label": method_label,
                })
            if len(recent_records) < 500:
                recent_records.append({
                    "id": l.get("id"),
                    "subject_id": sid,
                    "subject_name": entry["subject_name"],
                    "subject_code": entry["subject_code"],
                    "semester": sem_label,
                    "timestamp": l.get("timestamp"),
                    "is_present": is_pres,
                    "method": raw_method,
                    "method_label": method_label,
                })

        subject_reports = []
        semester_buckets: Dict[str, Dict[str, Any]] = {}
        if student_sem:
            norm_stu_sem = _normalize_semester_label(student_sem)
            semester_buckets[norm_stu_sem] = {
                "semester": norm_stu_sem,
                "total_classes": 0,
                "attended_classes": 0,
                "subject_count": 0,
                "subject_reports": [],
            }

        for sid, info in subject_map.items():
            tot = info["total_classes"]
            att = info["attended_classes"]
            pct = round((att / tot * 100), 1) if tot > 0 else None
            sem_key = info["semester"]
            if sem_key not in semester_buckets:
                semester_buckets[sem_key] = {
                    "semester": sem_key,
                    "total_classes": 0,
                    "attended_classes": 0,
                    "subject_count": 0,
                    "subject_reports": [],
                }
            semester_buckets[sem_key]["total_classes"] += tot
            semester_buckets[sem_key]["attended_classes"] += att
            semester_buckets[sem_key]["subject_count"] += 1

            sub_report_obj = {
                "subject_id": sid,
                "subject_code": info["subject_code"],
                "subject_name": info["subject_name"],
                "section": info["section"],
                "semester": sem_key,
                "is_current_semester": bool(student_sem and str(sem_key) == str(student_sem).strip()),
                "total_classes": tot,
                "attended_classes": att,
                "absent_classes": max(0, tot - att),
                "attendance_pct": pct,
                "status": _standing_status(pct, tot),
                "records": info["records"],
            }
            subject_reports.append(sub_report_obj)
            semester_buckets[sem_key]["subject_reports"].append(sub_report_obj)

        subject_reports.sort(key=lambda s: (_semester_sort_key(s["semester"]), s["subject_name"].lower()))

        semester_summary = []
        semester_views = {}
        for sem_key in sorted(semester_buckets.keys(), key=_semester_sort_key):
            b = semester_buckets[sem_key]
            tot = b["total_classes"]
            att = b["attended_classes"]
            pct = round((att / tot * 100), 1) if tot > 0 else None
            is_cur = bool(student_sem and str(sem_key) == str(student_sem).strip())
            status_str = _standing_status(pct, tot)

            semester_summary.append({
                "semester": sem_key,
                "is_current_semester": is_cur,
                "total_classes": tot,
                "attended_classes": att,
                "attendance_pct": pct,
                "subject_count": b["subject_count"],
                "status": status_str,
            })

            sem_logs_desc = logs_by_semester_desc.get(sem_key, [])
            sem_logs_asc = list(reversed(sem_logs_desc))
            sem_safe_skips = (
                max(0, math.floor((att - 0.75 * tot) / 0.75))
                if tot > 0 and pct is not None and pct >= 75.0
                else 0
            )
            sem_subs_sorted = sorted(b["subject_reports"], key=lambda s: s["subject_name"].lower())
            sem_records = [r for r in recent_records if str(r.get("semester")) == str(sem_key)]

            semester_views[sem_key] = {
                "semester": sem_key,
                "is_current_semester": is_cur,
                "total_classes": tot,
                "attended_classes": att,
                "overall_pct": pct if pct is not None else 100.0,
                "streak": _compute_streak_from_logs(sem_logs_desc),
                "safe_skips": sem_safe_skips,
                "habits": _compute_habits_from_logs(sem_logs_desc),
                "risk_profile": compute_risk(sem_logs_asc) if sem_logs_asc else None,
                "status": status_str,
                "subject_count": b["subject_count"],
                "subject_reports": sem_subs_sorted,
                "records": sem_records,
            }

        return {
            "success": True,
            "student": student,
            "overall": {
                "total_classes": total_classes,
                "attended_classes": attended_classes,
                "overall_pct": overall_pct,
                "streak": streak,
                "safe_skips": safe_skips,
                "habits": habits,
                "risk_profile": risk_profile,
            },
            "semester_summary": semester_summary,
            "semester_views": semester_views,
            "subject_reports": subject_reports,
            "recent_records": recent_records,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to load attendance analytics.")
