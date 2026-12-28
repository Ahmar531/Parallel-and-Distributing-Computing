from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.dependencies.db import get_db
from app.main import app
from app.models import (
    Notification,
    QuizAttempt,
    StudentProfile,
    User,
    UserRole,
)
from app.services.scheduler_service import sync_quiz_lifecycle_statuses
from app.utils.security import hash_password


@pytest.fixture()
def schedule_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    db: Session = TestingSessionLocal()
    admin = User(
        email="admin@quizzhub.edu",
        password_hash=hash_password("Admin@1234"),
        full_name="Schedule Admin",
        role=UserRole.ADMIN.value,
        is_active=True,
    )
    stu1 = User(
        email="stu1@quizzhub.edu",
        password_hash=hash_password("Student@1234"),
        full_name="Student One",
        role=UserRole.STUDENT.value,
        is_active=True,
    )
    stu2 = User(
        email="stu2@quizzhub.edu",
        password_hash=hash_password("Student@1234"),
        full_name="Student Two",
        role=UserRole.STUDENT.value,
        is_active=True,
    )
    db.add_all([admin, stu1, stu2])
    db.flush()
    db.add_all(
        [
            StudentProfile(user_id=stu1.id, registration_number="QH-S-001"),
            StudentProfile(user_id=stu2.id, registration_number="QH-S-002"),
        ]
    )
    db.commit()
    stu1_id, stu2_id = stu1.id, stu2.id
    db.close()

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            admin_tok = client.post(
                "/api/v1/auth/login",
                json={"email": "admin@quizzhub.edu", "password": "Admin@1234"},
            ).json()["access_token"]
            yield (
                client,
                {"Authorization": f"Bearer {admin_tok}"},
                TestingSessionLocal,
                (stu1_id, stu2_id),
            )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _create_quiz_with_one_question(client: TestClient, headers: dict, title: str) -> int:
    quiz_id = client.post(
        "/api/v1/admin/quizzes",
        headers=headers,
        json={"title": title, "subject": "Software Engineering", "duration_minutes": 30},
    ).json()["id"]
    client.post(
        f"/api/v1/admin/quizzes/{quiz_id}/questions",
        headers=headers,
        json={
            "question_type": "true_false",
            "statement": "Unit tests improve code reliability.",
            "marks": 2,
            "options": [
                {"option_text": "True", "is_correct": True},
                {"option_text": "False", "is_correct": False},
            ],
        },
    )
    return quiz_id


def test_publish_readiness_guards(schedule_env):
    client, headers, _, (stu1_id, _) = schedule_env

    # Empty quiz cannot be published
    empty_id = client.post(
        "/api/v1/admin/quizzes",
        headers=headers,
        json={"title": "Empty Quiz", "subject": "CS", "duration_minutes": 15},
    ).json()["id"]
    assert client.post(f"/api/v1/admin/quizzes/{empty_id}/publish", headers=headers).status_code == 400

    # Quiz with question but no assigned students cannot be published
    quiz_id = _create_quiz_with_one_question(client, headers, "Unassigned Quiz")
    assert client.post(f"/api/v1/admin/quizzes/{quiz_id}/publish", headers=headers).status_code == 400

    # Past end_time rejected
    client.put(
        f"/api/v1/admin/quizzes/{quiz_id}/assignments",
        headers=headers,
        json={"assign_to_all": False, "student_ids": [stu1_id]},
    )
    past_end = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    res = client.post(
        f"/api/v1/admin/quizzes/{quiz_id}/publish",
        headers=headers,
        json={"end_time": past_end},
    )
    assert res.status_code == 422


def test_assignment_scheduling_notifications_and_lifecycle_scheduler(schedule_env):
    client, headers, SessionFactory, (stu1_id, stu2_id) = schedule_env
    quiz_id = _create_quiz_with_one_question(client, headers, "Scheduled Midterm")

    # 1. Assign to Student 1 only
    assign_res = client.put(
        f"/api/v1/admin/quizzes/{quiz_id}/assignments",
        headers=headers,
        json={"assign_to_all": False, "student_ids": [stu1_id]},
    )
    assert assign_res.status_code == 200
    assert assign_res.json()["assigned_count"] == 1
    assert assign_res.json()["students"][0]["attempt_status"] == "not_started"

    # Switch to assign_to_all -> both students assigned
    all_res = client.put(
        f"/api/v1/admin/quizzes/{quiz_id}/assignments",
        headers=headers,
        json={"assign_to_all": True, "student_ids": []},
    )
    assert all_res.status_code == 200
    assert all_res.json()["assigned_count"] == 2

    # 2. Schedule for +2 hours to +4 hours
    now = datetime.now(timezone.utc)
    start_dt = now + timedelta(hours=2)
    end_dt = now + timedelta(hours=4)

    pub_res = client.post(
        f"/api/v1/admin/quizzes/{quiz_id}/publish",
        headers=headers,
        json={"start_time": start_dt.isoformat(), "end_time": end_dt.isoformat()},
    )
    assert pub_res.status_code == 200
    pub_body = pub_res.json()
    assert pub_body["quiz"]["status"] == "scheduled"
    assert pub_body["notified_students_count"] == 2

    # Verify automated notifications saved in PostgreSQL/DB for both students
    db = SessionFactory()
    notifs = db.scalars(select(Notification)).all()
    assert len(notifs) == 2
    assert {n.user_id for n in notifs} == {stu1_id, stu2_id}

    # 3. Run automated lifecycle worker at +3 hours -> transitions scheduled -> active
    sync1 = sync_quiz_lifecycle_statuses(db, now=now + timedelta(hours=3))
    assert sync1["activated"] == 1
    assert sync1["expired"] == 0

    # 4. Run automated lifecycle worker at +5 hours -> transitions active -> expired
    sync2 = sync_quiz_lifecycle_statuses(db, now=now + timedelta(hours=5))
    assert sync2["expired"] == 1
    db.close()

    detail = client.get(f"/api/v1/admin/quizzes/{quiz_id}", headers=headers).json()
    assert detail["status"] == "expired"

    # 5. Archive & revert-to-draft protection once an attempt exists
    archived = client.patch(
        f"/api/v1/admin/quizzes/{quiz_id}/status",
        headers=headers,
        json={"status": "archived"},
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"

    # Revert works when 0 attempts exist
    reverted = client.patch(
        f"/api/v1/admin/quizzes/{quiz_id}/status",
        headers=headers,
        json={"status": "draft"},
    )
    assert reverted.status_code == 200
    assert reverted.json()["status"] == "draft"

    # Once an attempt exists, reverting to draft is blocked (400)
    db = SessionFactory()
    db.add(QuizAttempt(quiz_id=quiz_id, student_id=stu1_id, attempt_number=1, remaining_seconds=1800))
    db.commit()
    db.close()

    blocked_revert = client.patch(
        f"/api/v1/admin/quizzes/{quiz_id}/status",
        headers=headers,
        json={"status": "draft"},
    )
    assert blocked_revert.status_code == 400


def test_waiting_room_lobby_checkin_and_admin_manual_start_live(schedule_env):
    client, admin_headers, SessionFactory, (stu1_id, stu2_id) = schedule_env
    quiz_id = _create_quiz_with_one_question(client, admin_headers, "Live Synchronized Exam")

    # Assign quiz to all students
    assign_res = client.put(
        f"/api/v1/admin/quizzes/{quiz_id}/assignments",
        headers=admin_headers,
        json={"assign_to_all": True, "student_ids": []},
    )
    assert assign_res.status_code == 200
    assert assign_res.json()["assigned_count"] == 2

    # 1. Admin opens Waiting Room (wait_for_admin_start=True -> status='published')
    pub_res = client.post(
        f"/api/v1/admin/quizzes/{quiz_id}/publish",
        headers=admin_headers,
        json={"wait_for_admin_start": True},
    )
    assert pub_res.status_code == 200
    assert pub_res.json()["quiz"]["status"] == "published"
    assert pub_res.json()["notified_students_count"] == 2

    # Lifecycle sync must NOT auto-activate a Waiting Room ('published') quiz!
    db = SessionFactory()
    sync_out = sync_quiz_lifecycle_statuses(db)
    assert sync_out["activated"] == 0
    db.close()

    # 2. Both students log in and open the direct share link (/student/quizzes/{id})
    stu1_tok = client.post(
        "/api/v1/auth/login",
        json={"email": "stu1@quizzhub.edu", "password": "Student@1234"},
    ).json()["access_token"]
    stu2_tok = client.post(
        "/api/v1/auth/login",
        json={"email": "stu2@quizzhub.edu", "password": "Student@1234"},
    ).json()["access_token"]
    stu1_headers = {"Authorization": f"Bearer {stu1_tok}"}
    stu2_headers = {"Authorization": f"Bearer {stu2_tok}"}

    entry1 = client.get(f"/api/v1/student/quizzes/{quiz_id}", headers=stu1_headers)
    assert entry1.status_code == 200
    e1 = entry1.json()
    assert e1["status"] == "published"
    assert e1["can_start"] is False
    assert e1["waiting_students_count"] == 1

    # Student 1 cannot start early while in Waiting Room
    early_start = client.post(f"/api/v1/student/quizzes/{quiz_id}/start", headers=stu1_headers)
    assert early_start.status_code == 400
    assert "waiting room" in early_start.json()["detail"].lower()

    # Student 2 joins Waiting Room
    entry2 = client.get(f"/api/v1/student/quizzes/{quiz_id}", headers=stu2_headers)
    assert entry2.status_code == 200
    assert entry2.json()["waiting_students_count"] == 2

    # 3. Admin inspects Live Waiting Room roster
    lobby_res = client.get(f"/api/v1/admin/quizzes/{quiz_id}/lobby", headers=admin_headers)
    assert lobby_res.status_code == 200
    lobby = lobby_res.json()
    assert lobby["status"] == "published"
    assert lobby["assigned_count"] == 2
    assert lobby["waiting_online_count"] == 2
    assert lobby["total_checked_in_count"] == 2
    assert lobby["started_attempts_count"] == 0
    assert len(lobby["students"]) == 2
    assert all(s["is_online"] is True for s in lobby["students"])

    # 4. Admin clicks "Start Quiz Now"
    start_live_res = client.post(f"/api/v1/admin/quizzes/{quiz_id}/start-live", headers=admin_headers)
    assert start_live_res.status_code == 200
    live_body = start_live_res.json()
    assert live_body["quiz"]["status"] == "active"
    assert live_body["notified_students_count"] == 2

    # 5. Student 1 polls quiz link -> now can_start=True and /start succeeds!
    entry1_after = client.get(f"/api/v1/student/quizzes/{quiz_id}", headers=stu1_headers)
    assert entry1_after.status_code == 200
    assert entry1_after.json()["status"] == "active"
    assert entry1_after.json()["can_start"] is True

    start_attempt = client.post(f"/api/v1/student/quizzes/{quiz_id}/start", headers=stu1_headers)
    assert start_attempt.status_code == 200
    assert start_attempt.json()["status"] == "in_progress"

    # Admin lobby now reports 1 started attempt
    lobby_after = client.get(f"/api/v1/admin/quizzes/{quiz_id}/lobby", headers=admin_headers).json()
    assert lobby_after["status"] == "active"
    assert lobby_after["started_attempts_count"] == 1
