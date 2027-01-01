import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Self

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class EventStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    TRIAGED = "triaged"
    FAILED = "failed"
    RESOLVED = "resolved"
    ARCHIVED = "archived"


class Priority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class Category(StrEnum):
    # Each triage profile uses some of these: see app/services/profiles.py.
    SUPPORT = "support"
    BILLING = "billing"
    SALES = "sales"
    BUG = "bug"
    PERSONAL = "personal"
    WORK = "work"
    JOBS = "jobs"
    BILLS = "bills"
    DELIVERIES = "deliveries"
    NEWSLETTERS = "newsletters"
    SECURITY = "security"
    SPAM = "spam"
    OTHER = "other"


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware datetimes on every backend (SQLite drops the offset)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        return None if value is None else value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


def utcnow() -> datetime:
    return datetime.now(UTC)


def enum_column(enum: type[StrEnum]) -> Enum:
    """Store enum values as plain strings, so adding a member needs no migration."""
    return Enum(
        enum, native_enum=False, length=20, values_callable=lambda e: [member.value for member in e]
    )


class Base(DeclarativeBase):
    pass


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_events_source_external_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(100))
    external_id: Mapped[str] = mapped_column(String(255))
    sender: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text)

    status: Mapped[EventStatus] = mapped_column(
        enum_column(EventStatus), default=EventStatus.QUEUED, index=True
    )
    notes: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)

    priority: Mapped[Priority | None] = mapped_column(enum_column(Priority), index=True)
    category: Mapped[Category | None] = mapped_column(enum_column(Category), index=True)
    summary: Mapped[str | None] = mapped_column(Text)
    suggested_reply: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int | None] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    triaged_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # When the user last changed the priority. Later triage learns from these events.
    corrected_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    @property
    def triage(self) -> Self | None:
        """The nested `triage` object in API responses; None until triage has succeeded."""
        return self if self.triaged_at is not None else None


class Preferences(Base):
    """What the user says about themselves. There is a single row."""

    __tablename__ = "preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    about: Mapped[str] = mapped_column(Text)


class MailboxCursor(Base):
    """How far each watched mailbox has been read."""

    __tablename__ = "mailbox_cursors"

    address: Mapped[str] = mapped_column(String(320), primary_key=True)
    uid_validity: Mapped[int] = mapped_column(BigInteger)
    last_uid: Mapped[int] = mapped_column(BigInteger)
