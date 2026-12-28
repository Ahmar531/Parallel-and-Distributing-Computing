"""Quiz assignment, publishing, scheduling, and lifecycle transition service."""

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.models import (
    Notification,
    NotificationType,
    Question,
    Quiz,
    QuizAssignment,
    QuizAttempt,
    QuizLobbyCheckin,
    QuizStatus,
    StudentProfile,
    User,
    UserRole,
)
from app.schemas.assignment import (
    AssignedStudentStatusItem,
    LobbyStudentItem,
    QuizAssignmentsResponse,
    QuizAssignmentUpdateRequest,
    QuizLobbyStatusResponse,
    QuizPublishRequest,
    QuizPublishResponse,
    QuizStatusChangeRequest,
)
from app.schemas.quiz import QuizDetailResponse
from app.services.quiz_service import get_quiz_detail
from app.services.scheduler_service import sync_quiz_lifecycle_statuses


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_quiz_or_404(db: Session, quiz_id: int) -> Quiz:
    quiz = db.scalar(select(Quiz).where(Quiz.id == quiz_id))
    if not quiz:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found.")
    return quiz


def get_quiz_assignments(db: Session, quiz_id: int) -> QuizAssignmentsResponse:
    """Return assigned audience and live attempt status for every assigned student."""
    quiz = _get_quiz_or_404(db, quiz_id)

    explicit_ids = list(
        db.scalars(
            select(QuizAssignment.student_id).where(QuizAssignment.quiz_id == quiz.id)
        ).all()
    )

    if quiz.assign_to_all:
        students = (
            db.scalars(
                select(User)
                .join(StudentProfile, StudentProfile.user_id == User.id)
                .options(joinedload(User.student_profile))
                .where(User.role == UserRole.STUDENT.value, User.is_active.is_(True))
                .order_by(User.full_name.asc())
            )
            .unique()
            .all()
        )
    elif explicit_ids:
        students = (
            db.scalars(
                select(User)
                .join(StudentProfile, StudentProfile.user_id == User.id)
                .options(joinedload(User.student_profile))
                .where(User.id.in_(explicit_ids), User.role == UserRole.STUDENT.value)
                .order_by(User.full_name.asc())
            )
            .unique()
            .all()
        )
    else:
        students = []

    student_ids = [s.id for s in students]
    attempts_by_student: dict[int, list[QuizAttempt]] = {}
    if student_ids:
        attempts = (
            db.scalars(
                select(QuizAttempt)
                .options(joinedload(QuizAttempt.result))
                .where(QuizAttempt.quiz_id == quiz.id, QuizAttempt.student_id.in_(student_ids))
                .order_by(QuizAttempt.attempt_number.desc(), QuizAttempt.id.desc())
            )
            .unique()
            .all()
        )
        for att in attempts:
            attempts_by_student.setdefault(att.student_id, []).append(att)

    items: list[AssignedStudentStatusItem] = []
    for stu in students:
        stu_attempts = attempts_by_student.get(stu.id, [])
        latest = stu_attempts[0] if stu_attempts else None
        items.append(
            AssignedStudentStatusItem(
                student_id=stu.id,
                full_name=stu.full_name,
                email=stu.email,
                registration_number=(
                    stu.student_profile.registration_number if stu.student_profile else "N/A"
                ),
                is_active=stu.is_active,
                attempts_used=len(stu_attempts),
                attempt_status=latest.status if latest else "not_started",
                latest_percentage=(
                    float(latest.result.percentage) if latest and latest.result is not None else None
                ),
            )
        )

    return QuizAssignmentsResponse(
        quiz_id=quiz.id,
        assign_to_all=quiz.assign_to_all,
        assigned_count=len(items),
        assigned_student_ids=explicit_ids,
        students=items,
    )


def update_quiz_assignments(
    db: Session,
    quiz_id: int,
    admin_id: int,
    payload: QuizAssignmentUpdateRequest,
) -> QuizAssignmentsResponse:
    """Atomically assign a quiz to all students or a curated list of student IDs."""
    quiz = _get_quiz_or_404(db, quiz_id)

    unique_ids = sorted(set(payload.student_ids))
    if not payload.assign_to_all and unique_ids:
        valid_ids = set(
            db.scalars(
                select(User.id).where(
                    User.id.in_(unique_ids), User.role == UserRole.STUDENT.value
                )
            ).all()
        )
        missing = sorted(set(unique_ids) - valid_ids)
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid student ID(s) provided: {missing}",
            )

    try:
        quiz.assign_to_all = payload.assign_to_all
        existing_rows = db.scalars(
            select(QuizAssignment).where(QuizAssignment.quiz_id == quiz.id)
        ).all()
        for row in existing_rows:
            db.delete(row)
        db.flush()

        if not payload.assign_to_all:
            for sid in unique_ids:
                db.add(
                    QuizAssignment(
                        quiz_id=quiz.id,
                        student_id=sid,
                        assigned_by_admin_id=admin_id,
                    )
                )

        db.commit()
    except Exception:
        db.rollback()
        raise

    return get_quiz_assignments(db, quiz.id)


def publish_quiz(
    db: Session,
    quiz_id: int,
    payload: QuizPublishRequest,
) -> QuizPublishResponse:
    """Validate readiness, set scheduled/active status, and notify assigned students atomically."""
    quiz = _get_quiz_or_404(db, quiz_id)
    now = datetime.now(timezone.utc)

    questions_count = (
        db.scalar(select(func.count(Question.id)).where(Question.quiz_id == quiz.id)) or 0
    )
    if questions_count < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot publish a quiz with zero questions. Add at least one question first.",
        )

    if quiz.passing_marks > quiz.total_marks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Passing marks ({quiz.passing_marks}) cannot exceed total quiz marks "
                f"({quiz.total_marks}). Adjust passing marks or add more questions before publishing."
            ),
        )

    # Apply optional schedule overrides from publish request
    start_time = _ensure_utc(payload.start_time if payload.start_time is not None else quiz.start_time)
    end_time = _ensure_utc(payload.end_time if payload.end_time is not None else quiz.end_time)

    if start_time and end_time and end_time <= start_time:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="End time must be later than start time.",
        )
    if end_time and end_time <= now:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="End time must be in the future before publishing.",
        )

    # Resolve target student audience
    if quiz.assign_to_all:
        target_student_ids = list(
            db.scalars(
                select(User.id).where(User.role == UserRole.STUDENT.value, User.is_active.is_(True))
            ).all()
        )
    else:
        target_student_ids = list(
            db.scalars(
                select(QuizAssignment.student_id)
                .join(User, User.id == QuizAssignment.student_id)
                .where(QuizAssignment.quiz_id == quiz.id, User.is_active.is_(True))
            ).all()
        )

    if not quiz.assign_to_all and len(target_student_ids) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assign this quiz to all students or select at least one active student before publishing.",
        )

    if payload.wait_for_admin_start:
        next_status = QuizStatus.PUBLISHED.value
        start_time = None
    else:
        next_status = (
            QuizStatus.SCHEDULED.value if (start_time and start_time > now) else QuizStatus.ACTIVE.value
        )

    try:
        quiz.start_time = start_time
        quiz.end_time = end_time
        quiz.status = next_status
        quiz.published_at = now

        # Create automated quiz assignment notifications for students
        if next_status == QuizStatus.PUBLISHED.value:
            notif_title = f"Waiting Room Open: {quiz.title}"
            notif_msg = (
                f"'{quiz.title}' ({quiz.subject}) waiting room is open. "
                "Open the quiz link now and wait for your administrator to start the exam."
            )
            notif_link = f"/quiz/{quiz.id}"
        elif next_status == QuizStatus.SCHEDULED.value:
            notif_title = f"New Quiz Assigned: {quiz.title}"
            schedule_note = f" Opens at {start_time.strftime('%Y-%m-%d %H:%M UTC')}." if start_time else ""
            notif_msg = f"'{quiz.title}' ({quiz.subject}) has been scheduled.{schedule_note}"
            notif_link = f"/quiz/{quiz.id}"
        else:
            notif_title = f"New Quiz Assigned: {quiz.title}"
            notif_msg = f"'{quiz.title}' ({quiz.subject}) has been published and now active."
            notif_link = f"/quiz/{quiz.id}"

        for sid in target_student_ids:
            db.add(
                Notification(
                    user_id=sid,
                    title=notif_title,
                    message=notif_msg,
                    notification_type=NotificationType.QUIZ_ASSIGNED.value,
                    link=notif_link,
                )
            )

        db.commit()
    except Exception:
        db.rollback()
        raise

    if next_status == QuizStatus.PUBLISHED.value:
        summary_msg = (
            f"Waiting Room opened for '{quiz.title}' ({len(target_student_ids)} assigned). "
            "Share the quiz link and click 'Start Quiz Now' once students have joined."
        )
    elif next_status == QuizStatus.SCHEDULED.value:
        summary_msg = f"Quiz '{quiz.title}' scheduled for {start_time.strftime('%Y-%m-%d %H:%M UTC')}."
    else:
        summary_msg = f"Quiz '{quiz.title}' is now LIVE and assigned to {len(target_student_ids)} active student(s)."

    return QuizPublishResponse(
        quiz=get_quiz_detail(db, quiz.id),
        notified_students_count=len(target_student_ids),
        message=summary_msg,
    )


def get_quiz_lobby_status(db: Session, quiz_id: int) -> QuizLobbyStatusResponse:
    """Return real-time list of students currently waiting in the quiz lobby before/during launch."""
    sync_quiz_lifecycle_statuses(db)
    quiz = _get_quiz_or_404(db, quiz_id)
    now = datetime.now(timezone.utc)
    online_cutoff = now - timedelta(seconds=35)

    if quiz.assign_to_all:
        assigned_count = int(
            db.scalar(
                select(func.count(User.id)).where(
                    User.role == UserRole.STUDENT.value, User.is_active.is_(True)
                )
            )
            or 0
        )
    else:
        assigned_count = int(
            db.scalar(
                select(func.count(QuizAssignment.id)).where(QuizAssignment.quiz_id == quiz.id)
            )
            or 0
        )

    checkins = db.execute(
        select(QuizLobbyCheckin, User, StudentProfile)
        .join(User, User.id == QuizLobbyCheckin.student_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .where(QuizLobbyCheckin.quiz_id == quiz.id)
        .order_by(QuizLobbyCheckin.last_seen_at.desc())
    ).all()

    attempts = db.scalars(
        select(QuizAttempt)
        .where(QuizAttempt.quiz_id == quiz.id)
        .order_by(QuizAttempt.attempt_number.desc(), QuizAttempt.id.desc())
    ).all()
    latest_attempt_status: dict[int, str] = {}
    for att in attempts:
        latest_attempt_status.setdefault(att.student_id, att.status)

    students: list[LobbyStudentItem] = []
    online_count = 0
    for chk, usr, prof in checkins:
        seen_utc = _ensure_utc(chk.last_seen_at) or now
        is_online = seen_utc >= online_cutoff
        if is_online:
            online_count += 1
        students.append(
            LobbyStudentItem(
                student_id=usr.id,
                full_name=usr.full_name,
                email=usr.email,
                registration_number=prof.registration_number if prof else "N/A",
                department=prof.department if prof else None,
                joined_at=chk.joined_at,
                last_seen_at=chk.last_seen_at,
                is_online=is_online,
                attempt_status=latest_attempt_status.get(usr.id, "waiting"),
            )
        )

    started_students = len(latest_attempt_status)
    return QuizLobbyStatusResponse(
        quiz_id=quiz.id,
        title=quiz.title,
        status=quiz.status,
        assigned_count=assigned_count,
        waiting_online_count=online_count,
        total_checked_in_count=len(students),
        started_attempts_count=started_students,
        students=students,
    )


def start_quiz_live_now(db: Session, quiz_id: int) -> QuizPublishResponse:
    """Admin manually triggers quiz start immediately for all waiting/assigned students."""
    quiz = _get_quiz_or_404(db, quiz_id)
    now = datetime.now(timezone.utc)

    questions_count = (
        db.scalar(select(func.count(Question.id)).where(Question.quiz_id == quiz.id)) or 0
    )
    if questions_count < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot start a quiz with zero questions.",
        )

    if quiz.passing_marks > quiz.total_marks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Passing marks cannot exceed total marks.",
        )

    end_utc = _ensure_utc(quiz.end_time)
    if end_utc and end_utc <= now:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Quiz end time has already passed. Clear or extend the end time first.",
        )

    if quiz.assign_to_all:
        target_student_ids = list(
            db.scalars(
                select(User.id).where(User.role == UserRole.STUDENT.value, User.is_active.is_(True))
            ).all()
        )
    else:
        target_student_ids = list(
            db.scalars(
                select(QuizAssignment.student_id)
                .join(User, User.id == QuizAssignment.student_id)
                .where(QuizAssignment.quiz_id == quiz.id, User.is_active.is_(True))
            ).all()
        )

    if not quiz.assign_to_all and len(target_student_ids) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assign at least one active student (or All Active Students) before starting.",
        )

    try:
        quiz.status = QuizStatus.ACTIVE.value
        quiz.start_time = now
        if not quiz.published_at:
            quiz.published_at = now

        for sid in target_student_ids:
            db.add(
                Notification(
                    user_id=sid,
                    title=f"Exam Started LIVE: {quiz.title}",
                    message=f"Your administrator has started '{quiz.title}'. Click to enter the exam room now!",
                    notification_type=NotificationType.QUIZ_ASSIGNED.value,
                    link=f"/quiz/{quiz.id}",
                )
            )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return QuizPublishResponse(
        quiz=get_quiz_detail(db, quiz.id),
        notified_students_count=len(target_student_ids),
        message=f"Quiz '{quiz.title}' is now LIVE! All waiting students can enter immediately.",
    )


def change_quiz_status(
    db: Session,
    quiz_id: int,
    payload: QuizStatusChangeRequest,
) -> QuizDetailResponse:
    """Explicit Admin lifecycle state transitions (complete, archive, revert to draft, reopen)."""
    quiz = _get_quiz_or_404(db, quiz_id)
    target = payload.status

    if target == QuizStatus.DRAFT.value:
        attempts_count = (
            db.scalar(select(func.count(QuizAttempt.id)).where(QuizAttempt.quiz_id == quiz.id)) or 0
        )
        if attempts_count > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot revert a quiz to draft after students have already attempted it.",
            )

    if target in (QuizStatus.ACTIVE.value, QuizStatus.PUBLISHED.value, QuizStatus.SCHEDULED.value):
        questions_count = (
            db.scalar(select(func.count(Question.id)).where(Question.quiz_id == quiz.id)) or 0
        )
        if questions_count < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Quiz must contain at least one question.",
            )

    quiz.status = target
    db.commit()
    sync_quiz_lifecycle_statuses(db)
    return get_quiz_detail(db, quiz.id)
