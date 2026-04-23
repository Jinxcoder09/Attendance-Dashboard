"""SQLite database layer for the Attendance Portal.

Uses Python's built-in sqlite3 to keep the app fully self-contained.
Schema covers users, students, subjects, sessions, attendance and the
anti-fraud audit trail (device fingerprint, IP, geolocation).
"""

import os
import sqlite3
from contextlib import contextmanager
from werkzeug.security import generate_password_hash

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "attendance.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_cursor():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username     TEXT UNIQUE NOT NULL,
    password     TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('teacher','student')),
    full_name    TEXT,
    created_at   TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS students (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER UNIQUE NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    roll_number  TEXT UNIQUE NOT NULL,
    course       TEXT,
    semester     TEXT
);

CREATE TABLE IF NOT EXISTS subjects (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    code         TEXT UNIQUE NOT NULL,
    teacher_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id   INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    secret       TEXT NOT NULL,
    rotation_seconds INTEGER DEFAULT 6,
    duration_minutes INTEGER DEFAULT 15,
    started_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    teacher_lat  REAL,
    teacher_lng  REAL,
    radius_m     INTEGER DEFAULT 80,
    require_geo  INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS attendance (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    student_id   INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    marked_at    TEXT NOT NULL,
    ip_address   TEXT,
    device_fp    TEXT,
    user_agent   TEXT,
    lat          REAL,
    lng          REAL,
    distance_m   REAL,
    UNIQUE(session_id, student_id)
);

CREATE INDEX IF NOT EXISTS idx_att_device ON attendance(session_id, device_fp);
CREATE INDEX IF NOT EXISTS idx_att_ip ON attendance(session_id, ip_address);
"""


def init_db():
    with db_cursor() as conn:
        conn.executescript(SCHEMA)

        # Seed only if no users exist.
        existing = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if existing > 0:
            return

        teacher_pw = generate_password_hash("teacher123")
        student_pw = generate_password_hash("student123")

        teacher_id = conn.execute(
            "INSERT INTO users (username, password, role, full_name) VALUES (?,?,?,?)",
            ("teacher1", teacher_pw, "teacher", "Prof. Anita Rao"),
        ).lastrowid

        students = [
            ("student1", "Rahul Sharma", "BCA001", "BCA", "5"),
            ("student2", "Priya Verma", "BCA002", "BCA", "5"),
            ("student3", "Amit Kumar", "BCA003", "BCA", "5"),
            ("student4", "Neha Singh", "BCA004", "BCA", "5"),
            ("student5", "Karan Mehta", "BCA005", "BCA", "5"),
        ]
        student_ids = []
        for username, name, roll, course, sem in students:
            uid = conn.execute(
                "INSERT INTO users (username, password, role, full_name) VALUES (?,?,?,?)",
                (username, student_pw, "student", name),
            ).lastrowid
            conn.execute(
                "INSERT INTO students (user_id, name, roll_number, course, semester) VALUES (?,?,?,?,?)",
                (uid, name, roll, course, sem),
            )
            student_ids.append(uid)

        conn.executemany(
            "INSERT INTO subjects (name, code, teacher_id) VALUES (?,?,?)",
            [
                ("Data Structures", "CS301", teacher_id),
                ("Web Technologies", "CS302", teacher_id),
                ("Python Programming", "CS303", teacher_id),
            ],
        )
