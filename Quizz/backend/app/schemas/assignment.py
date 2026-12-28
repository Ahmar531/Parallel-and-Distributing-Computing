from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.quiz import QuizDetailResponse, QuizStatusLiteral


class QuizAssignmentUpdateRequest(BaseModel):
    assign_to_all: bool = False
    student_ids: list[int] = Field(default_factory=list)


class AssignedStudentStatusItem(BaseModel):
    student_id: int
    full_name: str
    email: str
    registration_number: str
    is_active: bool
    attempts_used: int = 0
    attempt_status: str = "not_started"
    latest_percentage: float | None = None


class QuizAssignmentsResponse(BaseModel):
    quiz_id: int
    assign_to_all: bool
    assigned_count: int
    assigned_student_ids: list[int]
    students: list[AssignedStudentStatusItem]


class QuizPublishRequest(BaseModel):
    start_time: datetime | None = None
    end_time: datetime | None = None
    wait_for_admin_start: bool = False


class QuizStatusChangeRequest(BaseModel):
    status: Literal["draft", "scheduled", "published", "active", "completed", "expired", "archived"]


class QuizPublishResponse(BaseModel):
    quiz: QuizDetailResponse
    notified_students_count: int
    message: str


class LobbyStudentItem(BaseModel):
    student_id: int
    full_name: str
    email: str
    registration_number: str
    department: str | None = None
    joined_at: datetime
    last_seen_at: datetime
    is_online: bool
    attempt_status: str = "waiting"


class QuizLobbyStatusResponse(BaseModel):
    quiz_id: int
    title: str
    status: QuizStatusLiteral
    assigned_count: int
    waiting_online_count: int
    total_checked_in_count: int
    started_attempts_count: int
    students: list[LobbyStudentItem]
