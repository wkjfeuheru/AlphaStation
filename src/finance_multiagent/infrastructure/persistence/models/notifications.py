from datetime import datetime
from uuid import UUID
from sqlalchemy import BigInteger, DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from .models import Base

class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    user_seq: Mapped[int] = mapped_column(BigInteger)
    tone: Mapped[str]
    title: Mapped[str]
    body: Mapped[str | None]
    icon: Mapped[str | None]
    href: Mapped[str | None]
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str | None]
    source_event_id: Mapped[UUID | None]


class NotificationEvent(Base):
    __tablename__ = "notification_events"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    seq: Mapped[int] = mapped_column(BigInteger)
    notification_id: Mapped[UUID | None]
    type: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int]
    enabled: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

