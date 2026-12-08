from __future__ import annotations

from datetime import date as Date, datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.normalize import (
    normalize_city,
    normalize_inn,
    normalize_name,
    normalize_regions,
    normalize_vehicle_id,
    parse_birth_date,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SourceName(StrEnum):
    FEDRESURS = "fedresurs"
    SUDRF = "sudrf"
    FSSP = "fssp"


class SourceStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    NOT_FOUND = "not_found"
    CAPTCHA_REQUIRED = "captcha_required"
    MANUAL_REQUIRED = "manual_required"
    AUTH_REQUIRED = "auth_required"
    INSUFFICIENT_INPUT = "insufficient_input"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class FindingKind(StrEnum):
    BANKRUPTCY_NOTICE = "bankruptcy_notice"
    COURT_CASE_GENERAL = "court_case_general"
    COURT_CASE_ARBITRATION = "court_case_arbitration"
    ENFORCEMENT_PROCEEDING = "enforcement_proceeding"
    OTHER = "other"


class MatchConfidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class RiskLevel(StrEnum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class Recommendation(StrEnum):
    AVOID = "avoid"
    DEMO = "demo"
    PENDING = "pending"
    INSUFFICIENT = "insufficient"
    CLARIFY = "clarify"
    PROCEED = "proceed"


class BankruptcyStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class CheckStatus(StrEnum):
    RUNNING = "running"
    WAITING_CAPTCHA = "waiting_captcha"
    WAITING_MANUAL = "waiting_manual"
    DONE = "done"


class SellerQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    last_name: str
    first_name: str
    patronymic: str | None = None
    birth_date: Date
    regions: list[str]
    inn: str | None = None
    vehicle_id: str | None = None
    city: str | None = None
    consent: bool | None = None

    @field_validator("last_name", "first_name", mode="before")
    @classmethod
    def validate_required_name(cls, value: Any) -> str:
        return normalize_name(value) or ""

    @field_validator("patronymic", mode="before")
    @classmethod
    def validate_patronymic(cls, value: Any) -> str | None:
        return normalize_name(value, required=False)

    @field_validator("birth_date", mode="before")
    @classmethod
    def validate_birth_date(cls, value: Any) -> Date:
        return parse_birth_date(value)

    @field_validator("regions", mode="before")
    @classmethod
    def validate_regions(cls, value: Any) -> list[str]:
        return normalize_regions(value)

    @field_validator("inn", mode="before")
    @classmethod
    def validate_inn(cls, value: Any) -> str | None:
        return normalize_inn(value)

    @field_validator("vehicle_id", mode="before")
    @classmethod
    def validate_vehicle_id(cls, value: Any) -> str | None:
        return normalize_vehicle_id(value)

    @field_validator("city", mode="before")
    @classmethod
    def validate_city(cls, value: Any) -> str | None:
        return normalize_city(value)

    @model_validator(mode="after")
    def validate_consent(self) -> SellerQuery:
        if self.consent is False:
            raise ValueError("Подтвердите цель проверки и понимание ограничений")
        return self


class Finding(BaseModel):
    source: SourceName
    kind: FindingKind
    title: str
    date: Date | None = None
    amount: int | None = Field(default=None, ge=0)
    status: str | None = None
    case_number: str | None = None
    court_or_authority: str | None = None
    url: str
    match_confidence: MatchConfidence
    raw_excerpt: str | None = None
    match_basis: str | None = None
    bankruptcy_status: BankruptcyStatus = BankruptcyStatus.UNKNOWN
    bankruptcy_status_verified: bool = False
    enforcement_ended: bool | None = None
    debt_paid: bool | None = None
    amount_text: str | None = None
    court_role: str | None = None
    participant_group: str | None = None
    category: str | None = None
    stage: str | None = None
    origin: str | None = None
    court_hearing: str | None = None
    court_first_decision: str | None = None
    court_appeal_decision: str | None = None
    court_date_label: str | None = None
    court_subject: str | None = None
    court_outcome: str | None = None


class SourceState(BaseModel):
    source: SourceName
    status: SourceStatus
    message: str
    demo: bool = True
    partial_coverage: bool = False
    incomplete: bool = False
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    findings: list[Finding] = Field(default_factory=list)
    captcha_token: str | None = None
    captcha_image: str | None = None
    action_token: str | None = None
    manual_url: str
    coverage: str


class RecommendationBasis(BaseModel):
    source: SourceName
    finding_index: int = Field(ge=0)


class RiskSummary(BaseModel):
    level: RiskLevel
    label: str
    triggers: list[str]
    complete: bool
    recommendation: Recommendation = Recommendation.INSUFFICIENT
    reason: str = "Сведения по продавцу пока недоступны."
    basis: RecommendationBasis | None = None
    incomplete_reason: str | None = None


class CheckResult(BaseModel):
    id: str
    status: CheckStatus
    demo: bool = True
    created_at: datetime
    expires_at: datetime
    risk: RiskSummary
    sources: dict[SourceName, SourceState]
    next_steps: list[str]


class CaptchaAnswer(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    answer: str = Field(min_length=1, max_length=64)


class BrowserAction(BaseModel):
    token: str = Field(min_length=1, max_length=512)
