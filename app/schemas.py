import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.models import Category, EventStatus, Priority


def reject_nul(value: str) -> str:
    # PostgreSQL text columns cannot store NUL, so refuse it here instead of failing on insert.
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


Text = Annotated[str, AfterValidator(reject_nul)]
Identifier = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(reject_nul)
]


class EventIngest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "source": "email",
                "external_id": "msg-1001",
                "sender": "dana@example.com",
                "subject": "Checkout is down",
                "body": "Customers get a 500 error when they pay. Please help ASAP.",
            }
        }
    )

    source: Annotated[Identifier, Field(max_length=100)]
    external_id: Annotated[
        Identifier, Field(max_length=255, description="Idempotency key, unique per source")
    ]
    sender: Annotated[Identifier, Field(max_length=320)]
    subject: Annotated[Text, Field(max_length=500)]
    body: Annotated[Text, Field(min_length=1, max_length=50_000)]


class EventUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[EventStatus.RESOLVED, EventStatus.ARCHIVED] | None = None
    notes: Annotated[
        Annotated[Text, Field(max_length=10_000)] | None,
        Field(description="Replaces the current notes; null clears them"),
    ] = None
    priority: Annotated[
        Priority | None, Field(description="Corrects the LLM, which learns from it")
    ] = None

    @model_validator(mode="after")
    def check_something_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("provide status, notes or priority")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        if "priority" in self.model_fields_set and self.priority is None:
            raise ValueError("priority cannot be null")
        return self


class EventIds(BaseModel):
    ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=100)]


class ChangedEvents(BaseModel):
    ids: list[uuid.UUID]


class PreferencesBody(BaseModel):
    about: Annotated[
        Text,
        StringConstraints(strip_whitespace=True),
        Field(max_length=2_000, description="Who the user is and what matters to them"),
    ]


class TriageResult(BaseModel):
    """What the LLM must return. Anything that does not fit is rejected and retried."""

    priority: Priority
    category: Category
    summary: Annotated[Identifier, Field(max_length=1_000)]
    suggested_reply: Annotated[Identifier, Field(max_length=5_000)]
    confidence: float = Field(ge=0, le=1)


class TriageOut(TriageResult):
    model_config = ConfigDict(from_attributes=True)

    latency_ms: int = Field(description="Total triage time, including retries")
    triaged_at: datetime


class EventSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source: str
    external_id: str
    sender: str
    subject: str
    status: EventStatus
    priority: Priority | None
    category: Category | None
    summary: str | None
    created_at: datetime
    updated_at: datetime


class EventDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source: str
    external_id: str
    sender: str
    subject: str
    body: str
    status: EventStatus
    notes: str | None
    error_message: str | None
    triage: TriageOut | None
    corrected_at: datetime | None = Field(description="When the user last changed the priority")
    created_at: datetime
    updated_at: datetime


class EventPage(BaseModel):
    items: list[EventSummary]
    total: int
    limit: int
    offset: int


class Stats(BaseModel):
    total: int
    by_status: dict[EventStatus, int]
    by_priority: dict[Priority, int] = Field(description="Triaged events only")
    by_category: dict[Category, int] = Field(description="Triaged events only")


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable"]


class ErrorResponse(BaseModel):
    detail: str
