from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    _IST_TZ = ZoneInfo("Asia/Kolkata")
except Exception:
    _IST_TZ = timezone(timedelta(hours=5, minutes=30))
from src.database.config import supabase
import bcrypt



def hash_pass(pwd):
    return bcrypt.hashpw(pwd.encode(), bcrypt.gensalt()).decode()

def check_pass(pwd, hashed):
    return bcrypt.checkpw(pwd.encode(), hashed.encode())


def check_teacher_exists(username):
    # Check for unique username, returns false when username is already taken
    response = supabase.table("teachers").select("username").eq("username", username).execute()
    return len(response.data) > 0 



def create_teacher(username, password, name):

    data = { "username" : username, "password": hash_pass(password), "name": name}
    response = supabase.table("teachers").insert(data).execute()
    return response.data


def teacher_login(username, password):
    response = supabase.table("teachers").select("*").eq("username", username).execute()
    if response.data:
        teacher = response.data[0]
        if check_pass(password, teacher['password']):
            return teacher
    return None

def update_teacher_profile(teacher_id, name, username, password=None, department=None, contact=None, bio=None):
    data = {"name": name, "username": username}
    if password:
        data["password"] = hash_pass(password)
    
    # Try updating with extended fields if schema supports them
    extended_data = dict(data)
    if department is not None:
        extended_data["department"] = department
    if contact is not None:
        extended_data["contact"] = contact
    if bio is not None:
        extended_data["bio"] = bio
        
    try:
        response = supabase.table("teachers").update(extended_data).eq("teacher_id", teacher_id).execute()
        return response.data
    except Exception:
        # Fallback to core fields
        response = supabase.table("teachers").update(data).eq("teacher_id", teacher_id).execute()
        return response.data



def get_all_students():
    response = supabase.table('students').select("*").execute()
    return response.data

def get_student_by_id(student_id):
    response = (
        supabase.table("students")
        .select("student_id, name, enrollment_number, semester, voice_embedding, created_at")
        .eq("student_id", student_id)
        .execute()
    )
    if not response.data:
        return None
    row = response.data[0]
    return {
        "student_id": row.get("student_id"),
        "name": row.get("name"),
        "enrollment_number": row.get("enrollment_number"),
        "semester": row.get("semester"),
        "voice_enrolled": bool(row.get("voice_embedding")),
        "created_at": row.get("created_at"),
    }

def check_enrollment_exists(enrollment_number):
    response = (
        supabase.table("students")
        .select("student_id")
        .eq("enrollment_number", enrollment_number)
        .execute()
    )
    return len(response.data or []) > 0

def create_student(new_name, face_embedding=None, voice_embedding=None, enrollment_number=None, semester=None):
    data = {'name': new_name, 'face_embedding': face_embedding, 'voice_embedding': voice_embedding}
    if enrollment_number is not None:
        data['enrollment_number'] = enrollment_number
    if semester is not None:
        data['semester'] = semester
    response = supabase.table('students').insert(data).execute()
    return response.data


def to_ist_datetime(ts_val=None):
    if ts_val is None:
        return datetime.now(timezone.utc).astimezone(_IST_TZ)
    if isinstance(ts_val, datetime):
        dt = ts_val if ts_val.tzinfo else ts_val.replace(tzinfo=timezone.utc)
        return dt.astimezone(_IST_TZ)
    try:
        dt = datetime.fromisoformat(str(ts_val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_IST_TZ)
    except Exception:
        return datetime.now(timezone.utc).astimezone(_IST_TZ)


def to_ist_date_str(ts_val=None):
    return to_ist_datetime(ts_val).strftime("%Y-%m-%d")


def dedupe_attendance_logs_first_wins(logs):
    """Keep strictly the earliest log per (student_id, subject_id, IST date)."""
    if not logs:
        return []
    ordered = sorted(
        logs,
        key=lambda r: (
            str(r.get("timestamp") or ""),
            int(r.get("id") or 0),
        ),
    )
    seen = set()
    deduped = []
    for row in ordered:
        sid = row.get("student_id")
        sub_id = row.get("subject_id")
        d_str = to_ist_date_str(row.get("timestamp"))
        key = (sid, sub_id, d_str)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def create_subject(subject_code, name, section, teacher_id, semester=None):
    data = {"subject_code": subject_code, "name": name, "section": section, "teacher_id": teacher_id}
    if semester is not None:
        data["semester"] = semester
    response = supabase.table("subjects").insert(data).execute()
    return response.data


def _cleanup_transition_subject_refs(teacher_id, removed_subject_ids, target_sem_norm=None):
    removed_set = {int(x) for x in (removed_subject_ids or [])}
    try:
        res = (
            supabase.table("semester_transition_requests")
            .select("transition_id, target_semester, subject_ids")
            .eq("teacher_id", teacher_id)
            .execute()
        )
        for row in (res.data or []):
            tid = row.get("transition_id")
            if target_sem_norm and normalize_semester_token(row.get("target_semester")) == target_sem_norm:
                supabase.table("semester_transition_requests").delete().eq("transition_id", tid).eq("teacher_id", teacher_id).execute()
                continue
            sids = [int(x) for x in (row.get("subject_ids") or [])]
            filtered = [x for x in sids if x not in removed_set]
            if len(filtered) != len(sids):
                if filtered:
                    supabase.table("semester_transition_requests").update({"subject_ids": filtered}).eq("transition_id", tid).eq("teacher_id", teacher_id).execute()
                else:
                    supabase.table("semester_transition_requests").delete().eq("transition_id", tid).eq("teacher_id", teacher_id).execute()
    except Exception:
        pass


def delete_subject(subject_id, teacher_id):
    """Explicitly remove attendance logs, student enrollments, and requests, then delete the owned subject."""
    sub_res = (
        supabase.table("subjects")
        .select("subject_id, teacher_id")
        .eq("subject_id", subject_id)
        .eq("teacher_id", teacher_id)
        .execute()
    )
    if not sub_res.data:
        return []

    supabase.table("attendance_logs").delete().eq("subject_id", subject_id).execute()
    supabase.table("subject_students").delete().eq("subject_id", subject_id).execute()
    try:
        supabase.table("student_requests").delete().eq("subject_id", subject_id).execute()
    except Exception:
        pass
    _cleanup_transition_subject_refs(teacher_id, [subject_id])

    response = (
        supabase.table("subjects")
        .delete()
        .eq("subject_id", subject_id)
        .eq("teacher_id", teacher_id)
        .execute()
    )
    return response.data or sub_res.data


def delete_teacher_semester(teacher_id, semester):
    """Delete all courses owned by teacher_id in the given semester along with all enrollments & attendance logs."""
    sem_norm = normalize_semester_token(semester)
    if not sem_norm:
        return None, "INVALID_SEMESTER"

    subs_res = (
        supabase.table("subjects")
        .select("subject_id, subject_code, name, semester")
        .eq("teacher_id", teacher_id)
        .execute()
    )
    owned = subs_res.data or []
    matching = [s for s in owned if normalize_semester_token(s.get("semester")) == sem_norm]
    if not matching:
        return None, "NOT_FOUND"

    target_ids = [int(s["subject_id"]) for s in matching]

    supabase.table("attendance_logs").delete().in_("subject_id", target_ids).execute()
    supabase.table("subject_students").delete().in_("subject_id", target_ids).execute()
    try:
        supabase.table("student_requests").delete().in_("subject_id", target_ids).execute()
    except Exception:
        pass
    _cleanup_transition_subject_refs(teacher_id, target_ids, target_sem_norm=sem_norm)

    supabase.table("subjects").delete().eq("teacher_id", teacher_id).in_("subject_id", target_ids).execute()

    return {
        "deleted_semester": str(semester).strip(),
        "deleted_subject_count": len(target_ids),
        "deleted_subject_ids": target_ids,
    }, "OK"


def get_teacher_subjects_with_summary(teacher_id):
    subs_res = (
        supabase.table("subjects")
        .select("*")
        .eq("teacher_id", teacher_id)
        .order("subject_id")
        .execute()
    )
    subjects = subs_res.data or []
    subject_ids = [s["subject_id"] for s in subjects]

    if not subject_ids:
        return [], {
            "active_courses": 0,
            "enrolled_students": 0,
            "total_enrollments": 0,
            "class_sessions": 0,
        }

    enr_res = (
        supabase.table("subject_students")
        .select("subject_id, student_id")
        .in_("subject_id", subject_ids)
        .execute()
    )
    students_by_sub = {}
    unique_students = set()
    total_enrollments = 0
    for row in (enr_res.data or []):
        sid = row.get("subject_id")
        stu_id = row.get("student_id")
        if sid is not None and stu_id is not None:
            students_by_sub.setdefault(sid, set()).add(stu_id)
            unique_students.add(stu_id)
            total_enrollments += 1

    logs_res = (
        supabase.table("attendance_logs")
        .select("subject_id, timestamp")
        .in_("subject_id", subject_ids)
        .execute()
    )
    sessions_by_sub = {}
    all_sessions = set()
    for row in (logs_res.data or []):
        sid = row.get("subject_id")
        ts = row.get("timestamp")
        if sid is not None and ts:
            d_str = to_ist_date_str(ts)
            sessions_by_sub.setdefault(sid, set()).add(d_str)
            all_sessions.add((sid, d_str))

    for sub in subjects:
        sid = sub["subject_id"]
        sub["total_students"] = len(students_by_sub.get(sid, set()))
        sub["total_classes"] = len(sessions_by_sub.get(sid, set()))

    summary = {
        "active_courses": len(subjects),
        "enrolled_students": len(unique_students),
        "total_enrollments": total_enrollments,
        "class_sessions": len(all_sessions),
    }
    return subjects, summary


def get_teacher_subjects(teacher_id):
    subjects, _ = get_teacher_subjects_with_summary(teacher_id)
    return subjects


def  enroll_student_to_subject(student_id, subject_id):
    data = {'student_id': student_id, "subject_id": subject_id}
    response= supabase.table('subject_students').insert(data).execute()
    return response.data


def  unenroll_student_to_subject(student_id, subject_id):
    response= supabase.table('subject_students').delete().eq('student_id', student_id).eq('subject_id', subject_id).execute()
    return response.data



def get_student_subjects(student_id):
    response = supabase.table('subject_students').select('*, subjects(*, teachers(teacher_id, name))').eq('student_id', student_id).execute()
    return response.data


def get_student_attendance(student_id):
    response = supabase.table('attendance_logs').select('*, subjects(*)').eq('student_id', student_id).execute()
    return response.data


def get_existing_attendance_map(student_ids, subject_ids, target_dates=None):
    """Fetch earliest attendance record per (student_id, subject_id, IST date) in batch."""
    unique_stu_ids = list({int(x) for x in (student_ids or []) if x is not None})
    unique_sub_ids = list({int(x) for x in (subject_ids or []) if x is not None})
    if not unique_stu_ids or not unique_sub_ids:
        return {}

    query = (
        supabase.table("attendance_logs")
        .select("id, student_id, subject_id, timestamp, is_present, method")
        .in_("student_id", unique_stu_ids)
        .in_("subject_id", unique_sub_ids)
    )
    if target_dates:
        sorted_dates = sorted(target_dates)
        start_ist = datetime.strptime(sorted_dates[0], "%Y-%m-%d").replace(tzinfo=_IST_TZ)
        end_ist = datetime.strptime(sorted_dates[-1], "%Y-%m-%d").replace(tzinfo=_IST_TZ) + timedelta(days=1)
        query = (
            query
            .gte("timestamp", start_ist.astimezone(timezone.utc).isoformat())
            .lt("timestamp", end_ist.astimezone(timezone.utc).isoformat())
        )

    try:
        res = query.order("timestamp", desc=False).execute()
    except Exception:
        # Fallback if method column unavailable
        fallback_q = (
            supabase.table("attendance_logs")
            .select("id, student_id, subject_id, timestamp, is_present")
            .in_("student_id", unique_stu_ids)
            .in_("subject_id", unique_sub_ids)
        )
        if target_dates:
            sorted_dates = sorted(target_dates)
            start_ist = datetime.strptime(sorted_dates[0], "%Y-%m-%d").replace(tzinfo=_IST_TZ)
            end_ist = datetime.strptime(sorted_dates[-1], "%Y-%m-%d").replace(tzinfo=_IST_TZ) + timedelta(days=1)
            fallback_q = (
                fallback_q
                .gte("timestamp", start_ist.astimezone(timezone.utc).isoformat())
                .lt("timestamp", end_ist.astimezone(timezone.utc).isoformat())
            )
        res = fallback_q.order("timestamp", desc=False).execute()

    existing_map = {}
    for row in (res.data or []):
        d_str = to_ist_date_str(row.get("timestamp"))
        key = (int(row["student_id"]), int(row["subject_id"]), d_str)
        if key not in existing_map:
            existing_map[key] = row
    return existing_map


def insert_attendance_deduped(logs):
    """Insert attendance logs enforcing strictly 1 record per (student_id, subject_id, IST date) — first marked wins."""
    if not logs:
        return {"inserted": [], "skipped_existing": []}

    normalized = []
    seen_in_batch = set()
    skipped_existing = []
    student_ids = set()
    subject_ids = set()
    date_strs = set()

    for log in logs:
        item = dict(log)
        item.setdefault("method", "qr")
        if not item.get("timestamp"):
            item["timestamp"] = datetime.now(timezone.utc).isoformat()
        d_str = to_ist_date_str(item["timestamp"])
        key = (int(item["student_id"]), int(item["subject_id"]), d_str)
        if key in seen_in_batch:
            skipped_existing.append({"key": key, "reason": "duplicate_in_batch"})
            continue
        seen_in_batch.add(key)
        student_ids.add(key[0])
        subject_ids.add(key[1])
        date_strs.add(d_str)
        normalized.append((key, item))

    existing_map = get_existing_attendance_map(student_ids, subject_ids, target_dates=date_strs)

    to_insert = []
    for key, item in normalized:
        if key in existing_map:
            skipped_existing.append(existing_map[key])
        else:
            to_insert.append(item)

    if not to_insert:
        return {"inserted": [], "skipped_existing": skipped_existing}

    try:
        response = supabase.table("attendance_logs").insert(to_insert).execute()
        return {"inserted": response.data or [], "skipped_existing": skipped_existing}
    except Exception as exc:
        err_low = str(exc).lower()
        if "method" in err_low and "column" in err_low:
            fallback_logs = [{k: v for k, v in item.items() if k != "method"} for item in to_insert]
            response = supabase.table("attendance_logs").insert(fallback_logs).execute()
            return {"inserted": response.data or [], "skipped_existing": skipped_existing}
        if "23505" in err_low or "duplicate key" in err_low or "unique" in err_low:
            # Handle concurrent same-day race gracefully row-by-row
            inserted_rows = []
            for item in to_insert:
                try:
                    r = supabase.table("attendance_logs").insert([item]).execute()
                    if r.data:
                        inserted_rows.extend(r.data)
                except Exception:
                    skipped_existing.append(item)
            return {"inserted": inserted_rows, "skipped_existing": skipped_existing}
        raise


def create_attendance(logs):
    result = insert_attendance_deduped(logs)
    return result["inserted"]

def get_attendance_for_teacher(teacher_id):
    response = supabase.table('attendance_logs').select(
        "*, subjects!inner(*), students(name)"
    ).eq('subjects.teacher_id', teacher_id).execute()
    return response.data


def get_subject_with_teacher(subject_id):
    response = (
        supabase.table("subjects")
        .select("subject_id, subject_code, name, section, semester, teacher_id, teachers(teacher_id, name)")
        .eq("subject_id", subject_id)
        .execute()
    )
    return response.data[0] if response.data else None


def find_subjects_by_code(subject_code):
    response = (
        supabase.table("subjects")
        .select("subject_id, subject_code, name, section, semester")
        .ilike("subject_code", subject_code.strip())
        .execute()
    )
    return response.data or []


def get_request_subject_options(student_id):
    enrolled_res = (
        supabase.table("subject_students")
        .select("subject_id")
        .eq("student_id", student_id)
        .execute()
    )
    enrolled_ids = {row["subject_id"] for row in (enrolled_res.data or [])}

    subjects_res = (
        supabase.table("subjects")
        .select("subject_id, subject_code, name, section, semester, teacher_id, teachers(teacher_id, name)")
        .order("subject_id")
        .execute()
    )
    options = []
    for sub in (subjects_res.data or []):
        if not sub.get("teacher_id"):
            continue
        teacher_info = sub.get("teachers") or {}
        options.append({
            "subject_id": sub.get("subject_id"),
            "subject_code": sub.get("subject_code"),
            "name": sub.get("name"),
            "section": sub.get("section"),
            "semester": sub.get("semester"),
            "teacher_id": sub.get("teacher_id"),
            "teacher_name": teacher_info.get("name") or "Faculty",
            "is_enrolled": sub.get("subject_id") in enrolled_ids,
        })
    # Sort enrolled subjects first, then by subject name
    options.sort(key=lambda item: (not item["is_enrolled"], (item.get("name") or "").lower()))
    return options


def create_student_request(student_id, subject_id, teacher_id, category, title, description):
    data = {
        "student_id": student_id,
        "subject_id": subject_id,
        "teacher_id": teacher_id,
        "category": category,
        "title": title,
        "description": description,
        "status": "open",
    }
    response = supabase.table("student_requests").insert(data).execute()
    return response.data[0] if response.data else None


def get_student_requests_by_student(student_id):
    response = (
        supabase.table("student_requests")
        .select(
            "request_id, student_id, subject_id, teacher_id, category, title, description, status, created_at, updated_at, "
            "subjects(subject_id, subject_code, name, section, semester), "
            "teachers(teacher_id, name)"
        )
        .eq("student_id", student_id)
        .order("created_at", desc=True)
        .execute()
    )
    return response.data or []


def get_student_requests_by_teacher(teacher_id, status_filter=None):
    query = (
        supabase.table("student_requests")
        .select(
            "request_id, student_id, subject_id, teacher_id, category, title, description, status, created_at, updated_at, "
            "students(student_id, name, enrollment_number, semester), "
            "subjects(subject_id, subject_code, name, section, semester)"
        )
        .eq("teacher_id", teacher_id)
    )
    if status_filter in ("open", "resolved"):
        query = query.eq("status", status_filter)
    response = query.order("created_at", desc=True).execute()
    return response.data or []


def update_student_request_status(request_id, teacher_id, status):
    now_iso = datetime.now(timezone.utc).isoformat()
    response = (
        supabase.table("student_requests")
        .update({"status": status, "updated_at": now_iso})
        .eq("request_id", request_id)
        .eq("teacher_id", teacher_id)
        .execute()
    )
    return response.data[0] if response.data else None


def get_students_for_transition(teacher_id):
    students_res = (
        supabase.table("students")
        .select("student_id, name, enrollment_number, semester")
        .order("student_id")
        .execute()
    )
    teacher_subs_res = (
        supabase.table("subjects")
        .select("subject_id")
        .eq("teacher_id", teacher_id)
        .execute()
    )
    teacher_sub_ids = [s["subject_id"] for s in (teacher_subs_res.data or [])]
    enrolled_map = {}
    if teacher_sub_ids:
        enr_res = (
            supabase.table("subject_students")
            .select("student_id, subject_id")
            .in_("subject_id", teacher_sub_ids)
            .execute()
        )
        for row in (enr_res.data or []):
            enrolled_map.setdefault(row["student_id"], []).append(row["subject_id"])

    result = []
    for stu in (students_res.data or []):
        sid = stu["student_id"]
        result.append({
            "student_id": sid,
            "name": stu.get("name"),
            "enrollment_number": stu.get("enrollment_number"),
            "semester": stu.get("semester"),
            "is_enrolled_with_teacher": sid in enrolled_map,
        })
    return result


def _resolve_subjects_lookup(subject_ids):
    unique_ids = list({int(sid) for sid in (subject_ids or []) if sid is not None})
    if not unique_ids:
        return {}
    res = (
        supabase.table("subjects")
        .select("subject_id, subject_code, name, section, semester, teacher_id")
        .in_("subject_id", unique_ids)
        .execute()
    )
    return {row["subject_id"]: row for row in (res.data or [])}


def create_semester_transition_requests(teacher_id, student_ids, target_semester, subject_ids, message=None):
    unique_student_ids = list(dict.fromkeys(int(sid) for sid in student_ids))
    unique_subject_ids = list(dict.fromkeys(int(sid) for sid in subject_ids))

    # Validate students and capture current semester
    stu_res = (
        supabase.table("students")
        .select("student_id, semester")
        .in_("student_id", unique_student_ids)
        .execute()
    )
    stu_map = {row["student_id"]: row.get("semester") for row in (stu_res.data or [])}
    valid_student_ids = [sid for sid in unique_student_ids if sid in stu_map]
    if not valid_student_ids:
        return []

    rows = [
        {
            "student_id": sid,
            "teacher_id": teacher_id,
            "from_semester": stu_map.get(sid),
            "target_semester": target_semester,
            "subject_ids": unique_subject_ids,
            "message": message,
            "status": "pending",
        }
        for sid in valid_student_ids
    ]
    res = supabase.table("semester_transition_requests").insert(rows).execute()
    return res.data or []


def get_semester_transitions_for_student(student_id):
    try:
        res = (
            supabase.table("semester_transition_requests")
            .select("transition_id, student_id, teacher_id, from_semester, target_semester, subject_ids, message, status, is_read, created_at, responded_at, teachers(teacher_id, name)")
            .eq("student_id", student_id)
            .order("created_at", desc=True)
            .execute()
        )
    except Exception:
        res = (
            supabase.table("semester_transition_requests")
            .select("transition_id, student_id, teacher_id, from_semester, target_semester, subject_ids, message, status, created_at, responded_at, teachers(teacher_id, name)")
            .eq("student_id", student_id)
            .order("created_at", desc=True)
            .execute()
        )
    rows = res.data or []
    all_subject_ids = []
    for r in rows:
        all_subject_ids.extend(r.get("subject_ids") or [])
    subjects_map = _resolve_subjects_lookup(all_subject_ids)

    enriched = []
    for r in rows:
        sids = [int(x) for x in (r.get("subject_ids") or [])]
        resolved_subs = [subjects_map[sid] for sid in sids if sid in subjects_map]
        teacher_info = r.get("teachers") or {}
        is_read_val = r.get("is_read")
        if is_read_val is None:
            is_read_val = (r.get("status") != "pending")
        enriched.append({
            "transition_id": r.get("transition_id"),
            "student_id": r.get("student_id"),
            "teacher_id": r.get("teacher_id"),
            "teacher_name": teacher_info.get("name") or "Faculty",
            "from_semester": r.get("from_semester"),
            "target_semester": r.get("target_semester"),
            "subjects": resolved_subs,
            "message": r.get("message"),
            "status": r.get("status"),
            "is_read": bool(is_read_val),
            "created_at": r.get("created_at"),
            "responded_at": r.get("responded_at"),
        })
    return enriched


def get_semester_transitions_for_teacher(teacher_id):
    res = (
        supabase.table("semester_transition_requests")
        .select("transition_id, student_id, teacher_id, from_semester, target_semester, subject_ids, message, status, created_at, responded_at, students(student_id, name, enrollment_number, semester)")
        .eq("teacher_id", teacher_id)
        .order("created_at", desc=True)
        .limit(100)
        .execute()
    )
    rows = res.data or []
    all_subject_ids = []
    for r in rows:
        all_subject_ids.extend(r.get("subject_ids") or [])
    subjects_map = _resolve_subjects_lookup(all_subject_ids)

    enriched = []
    for r in rows:
        sids = [int(x) for x in (r.get("subject_ids") or [])]
        resolved_subs = [subjects_map[sid] for sid in sids if sid in subjects_map]
        stu_info = r.get("students") or {}
        enriched.append({
            "transition_id": r.get("transition_id"),
            "student_id": r.get("student_id"),
            "student_name": stu_info.get("name") or f"Student #{r.get('student_id')}",
            "enrollment_number": stu_info.get("enrollment_number"),
            "current_semester": stu_info.get("semester"),
            "from_semester": r.get("from_semester"),
            "target_semester": r.get("target_semester"),
            "subjects": resolved_subs,
            "message": r.get("message"),
            "status": r.get("status"),
            "created_at": r.get("created_at"),
            "responded_at": r.get("responded_at"),
        })
    return enriched


def accept_semester_transition(transition_id, student_id):
    res = (
        supabase.table("semester_transition_requests")
        .select("*")
        .eq("transition_id", transition_id)
        .eq("student_id", student_id)
        .execute()
    )
    if not res.data:
        return None, "NOT_FOUND"

    req_row = res.data[0]
    if req_row.get("status") == "accepted":
        return req_row, "ALREADY_ACCEPTED"
    if req_row.get("status") != "pending":
        return req_row, "NOT_PENDING"

    target_semester = req_row.get("target_semester")
    subject_ids = [int(x) for x in (req_row.get("subject_ids") or [])]

    # 1. Update student's active semester (preserves all attendance_logs history)
    supabase.table("students").update({"semester": target_semester}).eq("student_id", student_id).execute()

    # 2. Enroll in target semester subjects without duplicating existing enrollments
    if subject_ids:
        existing_res = (
            supabase.table("subject_students")
            .select("subject_id")
            .eq("student_id", student_id)
            .in_("subject_id", subject_ids)
            .execute()
        )
        existing_ids = {row["subject_id"] for row in (existing_res.data or [])}
        valid_subjects = _resolve_subjects_lookup(subject_ids)
        to_insert = [
            {"student_id": student_id, "subject_id": sid}
            for sid in dict.fromkeys(subject_ids)
            if sid in valid_subjects and sid not in existing_ids
        ]
        if to_insert:
            supabase.table("subject_students").insert(to_insert).execute()

    # 3. Mark transition request accepted (and read)
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        upd_res = (
            supabase.table("semester_transition_requests")
            .update({"status": "accepted", "is_read": True, "responded_at": now_iso})
            .eq("transition_id", transition_id)
            .eq("student_id", student_id)
            .eq("status", "pending")
            .execute()
        )
    except Exception:
        upd_res = (
            supabase.table("semester_transition_requests")
            .update({"status": "accepted", "responded_at": now_iso})
            .eq("transition_id", transition_id)
            .eq("student_id", student_id)
            .eq("status", "pending")
            .execute()
        )
    updated_row = upd_res.data[0] if upd_res.data else req_row
    return updated_row, "OK"


def decline_semester_transition(transition_id, student_id):
    res = (
        supabase.table("semester_transition_requests")
        .select("*")
        .eq("transition_id", transition_id)
        .eq("student_id", student_id)
        .execute()
    )
    if not res.data:
        return None, "NOT_FOUND"
    req_row = res.data[0]
    if req_row.get("status") != "pending":
        return req_row, "NOT_PENDING"

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        upd_res = (
            supabase.table("semester_transition_requests")
            .update({"status": "declined", "is_read": True, "responded_at": now_iso})
            .eq("transition_id", transition_id)
            .eq("student_id", student_id)
            .execute()
        )
    except Exception:
        upd_res = (
            supabase.table("semester_transition_requests")
            .update({"status": "declined", "responded_at": now_iso})
            .eq("transition_id", transition_id)
            .eq("student_id", student_id)
            .execute()
        )
    return (upd_res.data[0] if upd_res.data else req_row), "OK"


def normalize_semester_token(sem_val):
    if sem_val is None:
        return ""
    s = str(sem_val).strip()
    if not s:
        return ""
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits if digits else s.lower()


def has_accepted_semester_transition(student_id, target_semester="6"):
    target_norm = normalize_semester_token(target_semester)
    res = (
        supabase.table("semester_transition_requests")
        .select("transition_id, target_semester, status")
        .eq("student_id", student_id)
        .eq("status", "accepted")
        .execute()
    )
    for row in (res.data or []):
        if normalize_semester_token(row.get("target_semester")) == target_norm:
            return True
    return False


def get_unread_transition_counts(student_id):
    try:
        res = (
            supabase.table("semester_transition_requests")
            .select("transition_id, status, is_read")
            .eq("student_id", student_id)
            .execute()
        )
    except Exception:
        res = (
            supabase.table("semester_transition_requests")
            .select("transition_id, status")
            .eq("student_id", student_id)
            .execute()
        )
    rows = res.data or []
    pending_count = sum(1 for r in rows if r.get("status") == "pending")
    unread_count = sum(
        1 for r in rows
        if (r.get("is_read") is False) or (r.get("is_read") is None and r.get("status") == "pending")
    )
    return {"unread_count": unread_count, "pending_count": pending_count}


def mark_student_transitions_read(student_id):
    try:
        supabase.table("semester_transition_requests").update({"is_read": True}).eq("student_id", student_id).eq("is_read", False).execute()
    except Exception:
        pass


def get_subject_roster_for_teacher(subject_id, teacher_id):
    sub = get_subject_with_teacher(subject_id)
    if not sub:
        return None, "NOT_FOUND"
    if int(sub.get("teacher_id") or 0) != int(teacher_id):
        return None, "FORBIDDEN"

    enr_res = (
        supabase.table("subject_students")
        .select("student_id, students(student_id, name, enrollment_number, semester)")
        .eq("subject_id", subject_id)
        .execute()
    )
    enrolled_ids = set()
    enrolled_students = []
    for row in (enr_res.data or []):
        stu = row.get("students")
        if stu:
            enrolled_ids.add(stu["student_id"])
            enrolled_students.append(stu)

    all_res = (
        supabase.table("students")
        .select("student_id, name, enrollment_number, semester")
        .order("student_id")
        .execute()
    )
    all_students = []
    for stu in (all_res.data or []):
        all_students.append({
            **stu,
            "is_enrolled": stu["student_id"] in enrolled_ids,
        })

    return {
        "subject": sub,
        "enrolled_students": enrolled_students,
        "all_students": all_students,
    }, "OK"


def teacher_enroll_student(subject_id, teacher_id, student_id):
    sub = get_subject_with_teacher(subject_id)
    if not sub:
        return None, "SUBJECT_NOT_FOUND"
    if int(sub.get("teacher_id") or 0) != int(teacher_id):
        return None, "FORBIDDEN"
    if not get_student_by_id(student_id):
        return None, "STUDENT_NOT_FOUND"

    existing = (
        supabase.table("subject_students")
        .select("id")
        .eq("subject_id", subject_id)
        .eq("student_id", student_id)
        .execute()
    )
    if existing.data:
        return existing.data[0], "ALREADY_ENROLLED"

    res = supabase.table("subject_students").insert({"subject_id": subject_id, "student_id": student_id}).execute()
    return (res.data[0] if res.data else None), "OK"


def teacher_unenroll_student(subject_id, teacher_id, student_id):
    sub = get_subject_with_teacher(subject_id)
    if not sub:
        return None, "SUBJECT_NOT_FOUND"
    if int(sub.get("teacher_id") or 0) != int(teacher_id):
        return None, "FORBIDDEN"
    res = (
        supabase.table("subject_students")
        .delete()
        .eq("subject_id", subject_id)
        .eq("student_id", student_id)
        .execute()
    )
    return res.data, "OK"


def is_student_in_subject_semester(student_row, subject_row):
    """Enforce that student belongs to the subject's active semester when both semesters are specified."""
    stu_sem = normalize_semester_token((student_row or {}).get("semester"))
    sub_sem = normalize_semester_token((subject_row or {}).get("semester"))
    if stu_sem and sub_sem:
        return stu_sem == sub_sem
    return True


def _semester_sort_key(sem_val):
    s = normalize_semester_token(sem_val)
    if s.isdigit():
        return (0, int(s), s)
    return (1, 0, s)


def get_attendance_records_for_teacher(teacher_id, subject_id=None, semester=None):
    subs_res = (
        supabase.table("subjects")
        .select("subject_id, subject_code, name, section, semester")
        .eq("teacher_id", teacher_id)
        .order("subject_id")
        .execute()
    )
    owned_subjects = subs_res.data or []
    all_owned_map = {s["subject_id"]: s for s in owned_subjects}

    available_semesters = sorted(
        {
            normalize_semester_token(s.get("semester"))
            for s in owned_subjects
            if normalize_semester_token(s.get("semester"))
        },
        key=_semester_sort_key,
    )

    sem_token = normalize_semester_token(semester) if semester and str(semester).strip().lower() != "all" else ""
    if sem_token:
        filtered_subjects = [s for s in owned_subjects if normalize_semester_token(s.get("semester")) == sem_token]
    else:
        filtered_subjects = owned_subjects

    filtered_map = {s["subject_id"]: s for s in filtered_subjects}

    if subject_id is not None:
        if subject_id not in all_owned_map:
            return None, "FORBIDDEN"
        if sem_token and subject_id not in filtered_map:
            target_subject_ids = []
        else:
            target_subject_ids = [subject_id]
    else:
        target_subject_ids = list(filtered_map.keys())

    if not target_subject_ids:
        return {
            "subjects": owned_subjects,
            "filtered_subjects": filtered_subjects,
            "available_semesters": available_semesters,
            "records": [],
        }, "OK"

    try:
        logs_res = (
            supabase.table("attendance_logs")
            .select("id, student_id, subject_id, timestamp, is_present, method, students(student_id, name, enrollment_number, semester)")
            .in_("subject_id", target_subject_ids)
            .order("timestamp", desc=True)
            .limit(1000)
            .execute()
        )
    except Exception:
        logs_res = (
            supabase.table("attendance_logs")
            .select("id, student_id, subject_id, timestamp, is_present, students(student_id, name, enrollment_number, semester)")
            .in_("subject_id", target_subject_ids)
            .order("timestamp", desc=True)
            .limit(1000)
            .execute()
        )

    records = []
    for row in (logs_res.data or []):
        sub = all_owned_map.get(row.get("subject_id"), {})
        stu = row.get("students") or {}
        records.append({
            "id": row.get("id"),
            "subject_id": row.get("subject_id"),
            "subject_code": sub.get("subject_code") or "GEN",
            "subject_name": sub.get("name") or f"Course #{row.get('subject_id')}",
            "section": sub.get("section") or "A",
            "semester": sub.get("semester"),
            "student_id": row.get("student_id"),
            "student_name": stu.get("name") or f"Student #{row.get('student_id')}",
            "enrollment_number": stu.get("enrollment_number") or "--",
            "student_semester": stu.get("semester"),
            "timestamp": row.get("timestamp"),
            "is_present": bool(row.get("is_present")),
            "method": row.get("method") or "qr",
        })

    return {
        "subjects": owned_subjects,
        "filtered_subjects": filtered_subjects,
        "available_semesters": available_semesters,
        "records": records,
    }, "OK"
