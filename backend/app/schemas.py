from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

ScopeMode = Literal["selected", "collection", "all"]
PG_INT_MAX = 2_147_483_647
PG_BIGINT_MAX = 9_223_372_036_854_775_807


def _validate_password(value: str) -> str:
    if len(value) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(value) > 128:
        raise ValueError("Password must be at most 128 characters long.")
    if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("Password must include at least one letter and one number.")
    return value


# ---------------------------------------------------------------- Auth


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    remember: bool = True
    invite_token: str | None = Field(default=None, max_length=200)

    _validate_pw = field_validator("password")(_validate_password)

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Please enter your full name.")
        return cleaned


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    remember: bool = True
    mfa_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=8, max_length=128)

    _validate_pw = field_validator("password")(_validate_password)


class ChangePasswordRequest(BaseModel):
    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    _validate_pw = field_validator("new_password")(_validate_password)


# ---------------------------------------------------------------- Preferences / me


class Preferences(BaseModel):
    theme: Literal["light", "dark", "system"] = "system"
    accent: Literal["blue", "indigo", "violet", "teal", "orange", "pink"] = "blue"
    density: Literal["comfortable", "compact"] = "comfortable"
    response_style: Literal["concise", "balanced", "detailed"] = "balanced"
    strict_grounding: bool = True
    citation_count: int = Field(default=6, ge=3, le=10)
    inline_citations: bool = True
    reduce_motion: bool = False
    avatar_seed: str | None = Field(default=None, max_length=120)


class UserUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=100)
    avatar_url: str | None = Field(default=None, max_length=500)
    preferences: dict[str, Any] | None = None

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Please enter your full name.")
        return cleaned

    @field_validator("avatar_url")
    @classmethod
    def clean_avatar_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return ""
        if any(ord(ch) < 32 or ord(ch) == 127 or ch in {'"', "'", "\\", "(", ")", " ", "\t"} for ch in cleaned):
            raise ValueError("Avatar URL contains invalid characters.")
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Avatar URL must be a valid http:// or https:// URL.")
        return cleaned


class DeleteAccountRequest(BaseModel):
    password: str | None = Field(default=None, max_length=128)


# ---------------------------------------------------------------- Collections


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    color: str = Field(default="#007AFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    icon: str = Field(default="folder", max_length=32)
    parent_id: str | None = None
    is_smart: bool = False
    smart_rules_json: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Collection name cannot be empty.")
        return cleaned


class CollectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    icon: str | None = Field(default=None, max_length=32)
    parent_id: str | None = None
    is_smart: bool | None = None
    smart_rules_json: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Collection name cannot be empty.")
        return cleaned


# ---------------------------------------------------------------- Documents


class DocumentUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    collection_id: str | None = None
    tags: list[str] | None = Field(default=None, max_length=20)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Document title cannot be empty.")
        return cleaned


class UnlockDocumentRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


# ---------------------------------------------------------------- Conversations


class ConversationCreate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    scope_mode: ScopeMode = "selected"
    collection_id: str | None = None
    document_ids: list[str] = Field(default_factory=list, max_length=100)


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    scope_mode: ScopeMode | None = None
    collection_id: str | None = None
    document_ids: list[str] | None = Field(default=None, max_length=100)
    is_pinned: bool | None = None
    is_archived: bool | None = None

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Conversation title cannot be empty.")
        return cleaned


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=8000)

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        return cleaned


class FeedbackRequest(BaseModel):
    feedback: Literal[-1, 1] | None


# ---------------------------------------------------------------- Saved notes


class SavedNoteCreate(BaseModel):
    message_id: str | None = None
    title: str | None = Field(default=None, max_length=240)
    content: str | None = Field(default=None, max_length=40000)
    tags: list[str] = Field(default_factory=list, max_length=12)
    citations: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    folder: str | None = Field(default=None, max_length=120)


class SavedNoteUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    tags: list[str] | None = Field(default=None, max_length=12)
    content: str | None = Field(default=None, max_length=40000)
    citations: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    folder: str | None = Field(default=None, max_length=120)


# ---------------------------------------------------------------- Export


class ExportRequest(BaseModel):
    format: Literal["md", "txt", "pdf"] = "md"


# ---------------------------------------------------------------- Ops


class OAuthRequest(BaseModel):
    provider: Literal["google", "apple"] | None = None
    id_token: str | None = Field(default=None, max_length=8192)
    code: str | None = Field(default=None, max_length=4096)


class FirebaseAuthRequest(BaseModel):
    id_token: str = Field(min_length=20, max_length=8192)
    remember: bool = True
    invite_token: str | None = Field(default=None, max_length=200)
    mfa_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)


class MfaChallengeRequest(BaseModel):
    mfa_token: str = Field(min_length=10, max_length=4096)
    mfa_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)


# ---------------------------------------------------------------- Admin


Role = Literal["user", "moderator", "admin", "super_admin"]
UserStatus = Literal["active", "suspended", "pending_verification", "deleted"]
PlanTier = Annotated[str, Field(min_length=1, max_length=24, pattern=r"^[a-z0-9][a-z0-9_-]*$")]


class AdminUserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=100)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: Role = "user"
    plan_tier: PlanTier = "free"
    storage_quota_bytes: int | None = Field(default=None, ge=0, le=PG_BIGINT_MAX)
    daily_chat_limit: int | None = Field(default=None, ge=0, le=PG_INT_MAX)
    daily_quiz_limit: int | None = Field(default=None, ge=0, le=PG_INT_MAX)
    max_file_mb_override: int | None = Field(default=None, ge=1, le=10000)
    email_verified: bool = True
    force_password_reset: bool = False

    @field_validator("password")
    @classmethod
    def validate_optional_password(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_password(value)

    @field_validator("full_name")
    @classmethod
    def clean_admin_name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Please enter a full name.")
        return cleaned


class AdminUserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=100)
    email: EmailStr | None = None
    role: Role | None = None
    plan_tier: PlanTier | None = None
    storage_quota_bytes: int | None = Field(default=None, ge=0, le=PG_BIGINT_MAX)
    daily_chat_limit: int | None = Field(default=None, ge=0, le=PG_INT_MAX)
    daily_quiz_limit: int | None = Field(default=None, ge=0, le=PG_INT_MAX)
    max_file_mb_override: int | None = Field(default=None, ge=1, le=10000)
    email_verified: bool | None = None
    force_password_reset: bool | None = None

    @field_validator("full_name")
    @classmethod
    def clean_admin_update_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Please enter a full name.")
        return cleaned


class AdminSuspendRequest(BaseModel):
    reason: str = Field(min_length=2, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Please provide a suspension reason.")
        return cleaned


class AdminDeleteUserRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class AdminBulkActionRequest(BaseModel):
    action: Literal["suspend", "activate", "change_plan", "adjust_quota", "soft_delete"]
    user_ids: list[str] = Field(min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=500)
    plan_tier: PlanTier | None = None
    storage_quota_bytes: int | None = Field(default=None, ge=0, le=PG_BIGINT_MAX)
    password: str | None = Field(default=None, max_length=128)


class AdminResetPasswordRequest(BaseModel):
    force_reset: bool = False


# ---------------------------------------------------------------- Quiz


class QuizConfig(BaseModel):
    question_count: int = Field(default=10, ge=5, le=30)
    difficulty: Literal["easy", "medium", "hard", "mixed"] = "medium"
    question_type: Literal["mcq", "true_false", "short_answer", "mixed"] = "mcq"
    include_timer: bool = False
    source_scope: Literal["single_pdf", "all_pdfs", "collection"] = "all_pdfs"
    selected_pdf_ids: list[str] = Field(default_factory=list, max_length=100)
    collection_id: str | None = None


class QuizSubmitRequest(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)

    @field_validator("answers")
    @classmethod
    def limit_answers(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 100:
            raise ValueError("Too many quiz answers submitted.")
        return value


class QuizQuestionPublic(BaseModel):
    id: str
    question: str
    question_type: str
    difficulty: str
    options: dict[str, str] = Field(default_factory=dict)
    correct_answer_index: int | None = None
    correct_answer_bool: bool | None = None
    answer_text: str | None = None
    explanation: str = ""
    source_document: str = ""
    source_page: int = 1
    source_section: str = ""
    topic: str | None = None


class QuizQuestionResult(BaseModel):
    id: str
    question: str
    question_type: str
    difficulty: str = "medium"
    options: dict[str, str] = Field(default_factory=dict)
    selected_answer: str | None = None
    correct_answer: str = ""
    is_correct: bool = False
    explanation: str = ""
    source_page: int | None = None
    source_document: str | None = None
    source_section: str | None = None


class QuizTopicStat(BaseModel):
    topic: str
    correct: int
    total: int


class QuizResult(BaseModel):
    attempt_id: str
    score: int
    total: int
    percentage: float
    passed: bool
    time_taken_seconds: int
    questions_details: list[QuizQuestionResult] = Field(default_factory=list)
    topic_breakdown: list[QuizTopicStat] = Field(default_factory=list)


class QuizAttemptOut(BaseModel):
    quiz_id: str
    title: str | None = None
    config: QuizConfig
    questions: list[QuizQuestionPublic] = Field(default_factory=list)
    total_questions: int = 0
    estimated_time_minutes: int = 0
    status: str = "in_progress"
    started_at: str | None = None
    completed_at: str | None = None
    created_at: str | None = None
    deadline_at: str | None = None
    saved_answers: dict[str, Any] = Field(default_factory=dict)
    result: QuizResult | None = None


class QuizHistoryItem(BaseModel):
    id: str
    score: int
    total: int
    percentage: float
    passed: bool
    status: str
    question_count: int = 0
    source_titles: list[str] = Field(default_factory=list)
    started_at: str | None = None
    completed_at: str | None = None
    time_taken_seconds: int | None = None


class QuizHistoryResponse(BaseModel):
    items: list[QuizHistoryItem] = Field(default_factory=list)
    total: int = 0


class QuizStats(BaseModel):
    quizzes_taken: int = 0
    average_score: float = 0.0
    best_score: float = 0.0
    questions_answered: int = 0
    correct_answers: int = 0


# ---------------------------------------------------------------- Bulk / import


class DocumentBulkRequest(BaseModel):
    action: Literal["move", "tag", "reindex", "delete"]
    document_ids: list[str] = Field(min_length=1, max_length=200)
    collection_id: str | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class DocumentZipRequest(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=100)


class ImportUrlRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    collection_id: str | None = None


class QuizProgressRequest(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)

    @field_validator("answers")
    @classmethod
    def limit_answers(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 100:
            raise ValueError("Too many quiz answers submitted.")
        return value
