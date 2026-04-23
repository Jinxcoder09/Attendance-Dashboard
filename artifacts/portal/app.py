"""Attendance Portal — Flask application.

Features
--------
* Secure login with hashed passwords (Werkzeug PBKDF2).
* Teacher dashboard with live charts, summary tiles, recent activity.
* Student dashboard with per-subject progress rings.
* Anti-fraud QR attendance:
    - Rotating token (refreshes every few seconds, signed with HMAC).
    - Login required on the student device before scan succeeds.
    - Device fingerprint enforced (one device = one student per session).
    - IP rate-limit per session (helps catch shared-WiFi farming).
    - Optional geofence (student must be within N meters of teacher).
    - Audit trail recorded for every mark.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import math
import os
import secrets
import time
from datetime import datetime, timedelta
from functools import wraps

import openpyxl
import qrcode
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import db_cursor, init_db

# ── App setup ────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = os.environ.get("SESSION_SECRET", "attendance-portal-dev-secret")

QR_DIR = os.path.join(os.path.dirname(__file__), "static", "qr_codes")
os.makedirs(QR_DIR, exist_ok=True)

init_db()


# ── Helpers ──────────────────────────────────────────────────────────────────
def login_required(role: str | None = None):
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login", next=request.path))
            if role and session.get("role") != role:
                flash("You don't have permission to view that page.", "error")
                return redirect(url_for("index"))
            return f(*args, **kwargs)
        return wrapped
    return decorator


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def haversine_m(lat1, lng1, lat2, lng2) -> float:
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def rotation_window(rotation_seconds: int) -> int:
    """The current rotation step (integer) — increments every N seconds."""
    return int(time.time() // max(1, rotation_seconds))


def make_rotating_token(session_id: int, secret: str, rotation_seconds: int, step: int | None = None) -> str:
    if step is None:
        step = rotation_window(rotation_seconds)
    msg = f"{session_id}:{step}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()[:24]
    return f"{step}.{sig}"


def verify_rotating_token(token: str, session_id: int, secret: str, rotation_seconds: int) -> bool:
    """Accept current step or one step back (covers small clock drift / scan latency)."""
    try:
        step_str, sig = token.split(".", 1)
        step = int(step_str)
    except Exception:
        return False
    current = rotation_window(rotation_seconds)
    if step not in (current, current - 1):
        return False
    expected = make_rotating_token(session_id, secret, rotation_seconds, step)
    return hmac.compare_digest(token, expected)


def client_ip() -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "0.0.0.0"


# ── Public routes ────────────────────────────────────────────────────────────
@app.route("/")
def index():
    if "user_id" in session:
        if session["role"] == "teacher":
            return redirect(url_for("teacher_dashboard"))
        return redirect(url_for("student_dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        with db_cursor() as conn:
            user = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()

        if user and check_password_hash(user["password"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            session["full_name"] = user["full_name"] or user["username"]
            session.permanent = True
            nxt = request.args.get("next") or (
                url_for("teacher_dashboard") if user["role"] == "teacher" else url_for("student_dashboard")
            )
            return redirect(nxt)
        error = "Invalid username or password."
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ── Teacher ──────────────────────────────────────────────────────────────────
@app.route("/teacher")
@login_required("teacher")
def teacher_dashboard():
    with db_cursor() as conn:
        teacher_id = session["user_id"]
        subjects = conn.execute(
            "SELECT * FROM subjects WHERE teacher_id = ? ORDER BY name", (teacher_id,)
        ).fetchall()

        total_students = conn.execute("SELECT COUNT(*) c FROM students").fetchone()["c"]
        total_sessions = conn.execute(
            """SELECT COUNT(*) c FROM sessions
                   WHERE subject_id IN (SELECT id FROM subjects WHERE teacher_id=?)""",
            (teacher_id,),
        ).fetchone()["c"]
        total_marks = conn.execute(
            """SELECT COUNT(*) c FROM attendance a
                   JOIN sessions s ON s.id = a.session_id
                   JOIN subjects sub ON sub.id = s.subject_id
                   WHERE sub.teacher_id = ?""",
            (teacher_id,),
        ).fetchone()["c"]

        recent = conn.execute(
            """SELECT s.id, s.started_at, s.expires_at, sub.name AS subject_name, sub.code,
                          (SELECT COUNT(*) FROM attendance a WHERE a.session_id = s.id) AS count
                       FROM sessions s
                       JOIN subjects sub ON sub.id = s.subject_id
                       WHERE sub.teacher_id = ?
                       ORDER BY s.started_at DESC LIMIT 10""",
            (teacher_id,),
        ).fetchall()

        # 7-day attendance trend
        trend_rows = conn.execute(
            """SELECT date(a.marked_at) AS day, COUNT(*) AS c
                       FROM attendance a
                       JOIN sessions s ON s.id = a.session_id
                       JOIN subjects sub ON sub.id = s.subject_id
                       WHERE sub.teacher_id = ?
                         AND date(a.marked_at) >= date('now','-6 days')
                       GROUP BY day ORDER BY day""",
            (teacher_id,),
        ).fetchall()

        # Per-subject totals for the bar chart
        subj_rows = conn.execute(
            """SELECT sub.name, sub.code,
                          (SELECT COUNT(*) FROM sessions ss WHERE ss.subject_id=sub.id) AS sessions,
                          (SELECT COUNT(*) FROM attendance a JOIN sessions ss ON ss.id=a.session_id
                           WHERE ss.subject_id=sub.id) AS marks
                       FROM subjects sub WHERE sub.teacher_id = ?""",
            (teacher_id,),
        ).fetchall()

    # Fill in zero days for trend
    trend_map = {r["day"]: r["c"] for r in trend_rows}
    days = []
    for i in range(6, -1, -1):
        d = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
        days.append({"day": d, "count": trend_map.get(d, 0)})

    avg_per_session = round(total_marks / total_sessions, 1) if total_sessions else 0

    return render_template(
        "teacher_dashboard.html",
        subjects=subjects,
        recent_sessions=recent,
        kpi={
            "students": total_students,
            "sessions": total_sessions,
            "marks": total_marks,
            "avg": avg_per_session,
        },
        trend=days,
        subject_stats=[dict(r) for r in subj_rows],
    )


@app.route("/teacher/start_session", methods=["POST"])
@login_required("teacher")
def start_session():
    subject_id = int(request.form["subject_id"])
    duration = int(request.form.get("duration", 15))
    require_geo = 1 if request.form.get("require_geo") == "on" else 0
    radius_m = int(request.form.get("radius_m", 80))
    teacher_lat = request.form.get("teacher_lat") or None
    teacher_lng = request.form.get("teacher_lng") or None

    secret = secrets.token_urlsafe(24)
    started = datetime.now()
    expires = started + timedelta(minutes=duration)

    with db_cursor() as conn:
        # ownership check
        own = conn.execute(
            "SELECT id FROM subjects WHERE id=? AND teacher_id=?",
            (subject_id, session["user_id"]),
        ).fetchone()
        if not own:
            abort(403)
        sid = conn.execute(
            """INSERT INTO sessions (subject_id, secret, rotation_seconds, duration_minutes,
                       started_at, expires_at, teacher_lat, teacher_lng, radius_m, require_geo)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                subject_id,
                secret,
                6,
                duration,
                started.strftime("%Y-%m-%d %H:%M:%S"),
                expires.strftime("%Y-%m-%d %H:%M:%S"),
                float(teacher_lat) if teacher_lat else None,
                float(teacher_lng) if teacher_lng else None,
                radius_m,
                require_geo,
            ),
        ).lastrowid

    return redirect(url_for("session_qr", session_id=sid))


@app.route("/teacher/session/<int:session_id>")
@login_required("teacher")
def session_qr(session_id):
    with db_cursor() as conn:
        s = conn.execute(
            """SELECT s.*, sub.name AS subject_name, sub.code, sub.teacher_id
                       FROM sessions s JOIN subjects sub ON sub.id=s.subject_id
                       WHERE s.id=?""",
            (session_id,),
        ).fetchone()
        if not s or s["teacher_id"] != session["user_id"]:
            abort(404)
        marks = conn.execute(
            """SELECT a.marked_at, st.name, st.roll_number
                       FROM attendance a JOIN students st ON st.id=a.student_id
                       WHERE a.session_id=? ORDER BY a.marked_at DESC""",
            (session_id,),
        ).fetchall()
    return render_template("teacher_session.html", s=s, marks=marks)


@app.route("/api/session/<int:session_id>/qr.png")
@login_required("teacher")
def session_qr_image(session_id):
    """Returns the rotating QR PNG. Browser polls this every few seconds."""
    with db_cursor() as conn:
        s = conn.execute(
            """SELECT s.* FROM sessions s
                       JOIN subjects sub ON sub.id=s.subject_id
                       WHERE s.id=? AND sub.teacher_id=?""",
            (session_id, session["user_id"]),
        ).fetchone()
    if not s:
        abort(404)
    token = make_rotating_token(session_id, s["secret"], s["rotation_seconds"])
    scan_url = url_for("scan", session_id=session_id, t=token, _external=True)
    img = qrcode.make(scan_url, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    resp = send_file(buf, mimetype="image/png")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/session/<int:session_id>/marks")
@login_required("teacher")
def session_marks_json(session_id):
    with db_cursor() as conn:
        s = conn.execute(
            """SELECT s.* FROM sessions s
                       JOIN subjects sub ON sub.id=s.subject_id
                       WHERE s.id=? AND sub.teacher_id=?""",
            (session_id, session["user_id"]),
        ).fetchone()
        if not s:
            abort(404)
        rows = conn.execute(
            """SELECT a.marked_at, a.distance_m, st.name, st.roll_number
                       FROM attendance a JOIN students st ON st.id=a.student_id
                       WHERE a.session_id=? ORDER BY a.marked_at DESC""",
            (session_id,),
        ).fetchall()
    return jsonify(
        {
            "expires_at": s["expires_at"],
            "rotation_seconds": s["rotation_seconds"],
            "marks": [dict(r) for r in rows],
        }
    )


# ── Reports ──────────────────────────────────────────────────────────────────
@app.route("/teacher/report")
@login_required("teacher")
def attendance_report():
    subject_id = request.args.get("subject_id", type=int)
    report = []
    sessions_count = 0
    subj = None

    with db_cursor() as conn:
        subjects = conn.execute(
            "SELECT * FROM subjects WHERE teacher_id=? ORDER BY name", (session["user_id"],)
        ).fetchall()
        if subject_id:
            subj = conn.execute(
                "SELECT * FROM subjects WHERE id=? AND teacher_id=?",
                (subject_id, session["user_id"]),
            ).fetchone()
            if subj:
                sessions_count = conn.execute(
                    "SELECT COUNT(*) c FROM sessions WHERE subject_id=?", (subject_id,)
                ).fetchone()["c"]
                rows = conn.execute(
                    """SELECT st.name, st.roll_number,
                                       (SELECT COUNT(*) FROM attendance a
                                        JOIN sessions ss ON ss.id=a.session_id
                                        WHERE ss.subject_id=? AND a.student_id=st.id) AS attended
                                FROM students st ORDER BY st.roll_number""",
                    (subject_id,),
                ).fetchall()
                for r in rows:
                    pct = round((r["attended"] / sessions_count) * 100, 1) if sessions_count else 0
                    report.append(
                        {
                            "name": r["name"],
                            "roll": r["roll_number"],
                            "attended": r["attended"],
                            "total": sessions_count,
                            "pct": pct,
                        }
                    )
    return render_template(
        "attendance_report.html",
        subjects=subjects,
        report=report,
        subject_id=subject_id,
        subject=subj,
        sessions_count=sessions_count,
    )


@app.route("/teacher/export_excel")
@login_required("teacher")
def export_excel():
    subject_id = request.args.get("subject_id", type=int)
    with db_cursor() as conn:
        subj = conn.execute(
            "SELECT * FROM subjects WHERE id=? AND teacher_id=?",
            (subject_id, session["user_id"]),
        ).fetchone()
        if not subj:
            abort(404)
        students = conn.execute("SELECT * FROM students ORDER BY roll_number").fetchall()
        sessions_ = conn.execute(
            "SELECT * FROM sessions WHERE subject_id=? ORDER BY started_at", (subject_id,)
        ).fetchall()
        attendance_rows = conn.execute(
            """SELECT a.session_id, a.student_id FROM attendance a
                       JOIN sessions s ON s.id=a.session_id WHERE s.subject_id=?""",
            (subject_id,),
        ).fetchall()

    present = {(r["session_id"], r["student_id"]) for r in attendance_rows}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = subj["code"]
    headers = ["Roll", "Name"] + [s["started_at"] for s in sessions_] + ["Total", "Percentage"]
    ws.append(headers)
    for st in students:
        row = [st["roll_number"], st["name"]]
        attended = 0
        for s in sessions_:
            ok = (s["id"], st["id"]) in present
            row.append("P" if ok else "A")
            if ok:
                attended += 1
        total = len(sessions_)
        pct = round((attended / total) * 100, 1) if total else 0
        row.append(f"{attended}/{total}")
        row.append(f"{pct}%")
        ws.append(row)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf,
        download_name=f'attendance_{subj["code"]}.xlsx',
        as_attachment=True,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ── Student ──────────────────────────────────────────────────────────────────
@app.route("/student")
@login_required("student")
def student_dashboard():
    uid = session["user_id"]
    with db_cursor() as conn:
        student = conn.execute("SELECT * FROM students WHERE user_id=?", (uid,)).fetchone()
        subjects = conn.execute("SELECT * FROM subjects ORDER BY name").fetchall()
        records = []
        if student:
            for sub in subjects:
                total = conn.execute(
                    "SELECT COUNT(*) c FROM sessions WHERE subject_id=?", (sub["id"],)
                ).fetchone()["c"]
                attended = conn.execute(
                    """SELECT COUNT(*) c FROM attendance a
                               JOIN sessions s ON s.id=a.session_id
                               WHERE a.student_id=? AND s.subject_id=?""",
                    (student["id"], sub["id"]),
                ).fetchone()["c"]
                pct = round((attended / total) * 100, 1) if total else 0
                records.append(
                    {
                        "name": sub["name"],
                        "code": sub["code"],
                        "total_sessions": total,
                        "attended": attended,
                        "pct": pct,
                    }
                )
        recent = []
        if student:
            recent = conn.execute(
                """SELECT a.marked_at, sub.name AS subject_name, sub.code
                                  FROM attendance a
                                  JOIN sessions s ON s.id=a.session_id
                                  JOIN subjects sub ON sub.id=s.subject_id
                                  WHERE a.student_id=?
                                  ORDER BY a.marked_at DESC LIMIT 8""",
                (student["id"],),
            ).fetchall()
    overall_total = sum(r["total_sessions"] for r in records)
    overall_attended = sum(r["attended"] for r in records)
    overall_pct = round((overall_attended / overall_total) * 100, 1) if overall_total else 0
    return render_template(
        "student_dashboard.html",
        student=student,
        records=records,
        recent=recent,
        overall_pct=overall_pct,
        overall_attended=overall_attended,
        overall_total=overall_total,
    )


# ── Scan endpoint (the anti-fraud heart) ─────────────────────────────────────
@app.route("/scan/<int:session_id>", methods=["GET", "POST"])
def scan(session_id):
    """Student lands here from the QR code. Multi-layer fraud protection:
       1. Student must be logged in (otherwise redirect with `next`).
       2. Rotating token must match the current/previous time window.
       3. Attendance window must still be open.
       4. Device fingerprint required and unique-per-session.
       5. IP rate-limited per session.
       6. Geofence enforced when the teacher requires it.
    """
    token = request.args.get("t", "")

    # Login gate first — preserve scan URL so we come back here.
    if "user_id" not in session:
        return redirect(url_for("login", next=request.full_path))
    if session.get("role") != "student":
        return render_template("student_scan.html", success=False,
                               message="Only student accounts can mark attendance.")

    with db_cursor() as conn:
        s = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not s:
            return render_template("student_scan.html", success=False, message="Invalid session.")

        # window
        if datetime.now() > parse_dt(s["expires_at"]):
            return render_template("student_scan.html", success=False, message="Session expired.")
        # rotating token
        if not verify_rotating_token(token, session_id, s["secret"], s["rotation_seconds"]):
            return render_template(
                "student_scan.html",
                success=False,
                message="QR code has rotated — please rescan the live screen.",
            )

        student = conn.execute(
            "SELECT * FROM students WHERE user_id=?", (session["user_id"],)
        ).fetchone()
        if not student:
            return render_template("student_scan.html", success=False,
                                   message="Student profile not found.")

        # Already marked?
        already = conn.execute(
            "SELECT id FROM attendance WHERE session_id=? AND student_id=?",
            (session_id, student["id"]),
        ).fetchone()
        if already:
            return render_template(
                "student_scan.html", success=True,
                message="You're already marked present for this session.",
                subject=s,
            )

        # On GET, we render the confirmation page that captures fingerprint + geo.
        if request.method == "GET":
            return render_template(
                "student_scan.html", success=None, message=None,
                session_id=session_id, token=token, require_geo=bool(s["require_geo"]),
                subject=s,
            )

        # POST — final mark
        device_fp = (request.form.get("device_fp") or "").strip()
        if not device_fp or len(device_fp) < 8:
            return render_template("student_scan.html", success=False,
                                   message="Device verification failed. Enable JavaScript and retry.")

        # Same device used by another student in this session?
        dup_dev = conn.execute(
            "SELECT id FROM attendance WHERE session_id=? AND device_fp=?",
            (session_id, device_fp),
        ).fetchone()
        if dup_dev:
            return render_template("student_scan.html", success=False,
                                   message="This device has already marked attendance for this session.")

        ip = client_ip()
        ip_count = conn.execute(
            "SELECT COUNT(*) c FROM attendance WHERE session_id=? AND ip_address=?",
            (session_id, ip),
        ).fetchone()["c"]
        if ip_count >= 4:
            return render_template("student_scan.html", success=False,
                                   message="Too many marks from this network. Ask teacher for help.")

        lat = request.form.get("lat")
        lng = request.form.get("lng")
        distance_m = None
        if s["require_geo"]:
            if not (lat and lng):
                return render_template(
                    "student_scan.html", success=False,
                    message="Location is required. Enable GPS and try again.")
            if s["teacher_lat"] is not None and s["teacher_lng"] is not None:
                distance_m = haversine_m(
                    float(lat), float(lng), s["teacher_lat"], s["teacher_lng"]
                )
                if distance_m > s["radius_m"]:
                    return render_template(
                        "student_scan.html", success=False,
                        message=f"You are too far from the class ({int(distance_m)} m).",
                    )

        try:
            conn.execute(
                """INSERT INTO attendance (session_id, student_id, marked_at, ip_address,
                       device_fp, user_agent, lat, lng, distance_m)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    session_id,
                    student["id"],
                    now_str(),
                    ip,
                    device_fp,
                    request.headers.get("User-Agent", "")[:300],
                    float(lat) if lat else None,
                    float(lng) if lng else None,
                    distance_m,
                ),
            )
        except Exception:
            return render_template("student_scan.html", success=False,
                                   message="Could not save attendance. Try once more.")

        return render_template(
            "student_scan.html", success=True,
            message="Attendance marked successfully!", subject=s,
        )


# ── Health ───────────────────────────────────────────────────────────────────
@app.route("/healthz")
def healthz():
    return {"ok": True}


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
