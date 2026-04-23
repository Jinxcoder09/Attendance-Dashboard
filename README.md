# Attendly · Anti-Fraud Attendance Portal

A polished, production-ready attendance portal built with **Flask + SQLite**.
Teachers run live, rotating-QR sessions; students scan with their phone, prove
they are physically present, and get marked. The dashboard turns the data into
beautiful charts and progress rings.

> Demo accounts (created automatically on first run):
> - Teacher → `teacher1` / `teacher123`
> - Students → `student1` … `student5` / `student123`

---

## Highlights

### Beautiful, production-grade dashboards
- Modern dark UI with gradient accents, glassmorphism cards and soft shadows.
- KPI tiles, a 7-day attendance trend line chart, a per-subject bar chart, and
  animated SVG progress rings for the overall engagement score.
- Student dashboard shows a big overall ring + a breakdown ring for every
  subject, plus a live activity feed.
- Live "Marks recorded" feed on the teacher's session screen, refreshing every
  4 seconds.

### Anti-fraud attendance marking
We assume students *will* try to game the system. The QR scan flow is layered
to make that very hard:

1. **Rotating, signed QR token**
   The QR refreshes every 6 seconds. Each token is an HMAC-SHA256 signature of
   `(session_id, time_window)` using a secret stored on the server. Screenshotting
   the QR or sharing it via WhatsApp is useless after a few seconds. Two-step
   tolerance is allowed for slow scanners.
2. **Login wall**
   Scanning the QR doesn't mark you — it opens a confirmation screen that
   requires you to be logged in as a *student*. If you aren't, you're sent to
   login first and bounced back to the same scan URL.
3. **Device fingerprint**
   The student's browser computes a stable SHA-256 fingerprint (UA, screen,
   timezone, hardware concurrency, canvas paint) and stores it in
   `localStorage`. **One device can only mark one student per session.** That
   blocks the most common cheat: a single student bringing 5 friends' phones.
4. **IP rate-limit per session**
   At most 4 marks per IP address per session, to catch farming on a shared
   hotspot.
5. **Geofence**
   When the teacher starts a session, their browser captures GPS once. Each
   student's scan must be within `N` metres (default 80m, configurable per
   session). Distance is calculated server-side via Haversine. If the teacher
   denies GPS, the geofence is disabled for that session and clearly indicated.
6. **Audit trail**
   Every mark stores `marked_at`, `ip_address`, `device_fp`, `user_agent`,
   `lat`, `lng` and computed `distance_m`. Reviewable in the database.

### Better, hardened login
- Passwords stored using Werkzeug's PBKDF2 (no plaintext anywhere).
- Sessions are signed with `SESSION_SECRET` (set via env var in production).
- Role-based access (`teacher` / `student`) checked on every protected route.
- Login form preserves the original URL via `?next=...` so the QR flow is
  uninterrupted after authentication.

### Reports & exports
- Per-subject report with attended / total / percentage and status badges.
- One-click Excel export (`openpyxl`) with one column per session.

---

## Architecture

```
artifacts/api-server/
├── app.py              # Flask routes + anti-fraud logic
├── database.py         # SQLite schema + seed data
├── requirements.txt
├── data/attendance.db  # auto-created on first run
├── static/
│   ├── css/style.css   # All styling (no Tailwind, zero CDN deps)
│   └── js/dashboard.js # Charts, progress rings, fingerprint helper
└── templates/
    ├── base.html
    ├── _layout.html
    ├── login.html
    ├── teacher_dashboard.html
    ├── teacher_session.html
    ├── student_dashboard.html
    ├── student_scan.html
    └── attendance_report.html
```

### Database schema (SQLite)

| Table | Key columns |
|---|---|
| `users` | `id, username UNIQUE, password (hashed), role` |
| `students` | `user_id FK, name, roll_number UNIQUE` |
| `subjects` | `name, code UNIQUE, teacher_id FK` |
| `sessions` | `subject_id FK, secret, rotation_seconds, expires_at, teacher_lat, teacher_lng, radius_m, require_geo` |
| `attendance` | `session_id, student_id, marked_at, ip_address, device_fp, user_agent, lat, lng, distance_m` (UNIQUE pair) |

---

## Run locally

The app auto-runs in this Replit workspace at `/`. To run it elsewhere:

```bash
pip install -r artifacts/api-server/requirements.txt
SESSION_SECRET=change-me PORT=8080 python artifacts/api-server/app.py
```

Then open `http://localhost:8080`.

---

## Production checklist

- Set `SESSION_SECRET` to a long, random value.
- Put the app behind HTTPS (geolocation requires a secure context).
- Rotate the `SESSION_SECRET` if compromised — existing sessions get logged out.
- Tune the geofence radius per classroom (smaller is stricter).
- Periodically inspect `attendance.device_fp` for any device that appears under
  multiple students — that's the smoking gun for sharing.

---

## Routes

| Route | Role | Purpose |
|---|---|---|
| `/login` · `/logout` | – | Auth |
| `/teacher` | Teacher | KPI dashboard + session starter |
| `/teacher/start_session` (POST) | Teacher | Create a new live session |
| `/teacher/session/<id>` | Teacher | Live QR + marks feed |
| `/api/session/<id>/qr.png` | Teacher | Rotating QR PNG endpoint |
| `/api/session/<id>/marks` | Teacher | JSON polled by the live feed |
| `/teacher/report` | Teacher | Per-subject attendance report |
| `/teacher/export_excel?subject_id=…` | Teacher | Excel export |
| `/student` | Student | Personal attendance overview |
| `/scan/<session_id>?t=<token>` | Student | Attendance confirmation flow |
