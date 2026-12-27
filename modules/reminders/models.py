from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo
from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from adapters.storage.base_model import Base

WIB_TZ = ZoneInfo("Asia/Jakarta")


def now_wib_naive() -> datetime:
    """Return current Asia/Jakarta (WIB) wall-clock time as naive datetime for SQLite."""
    return datetime.now(WIB_TZ).replace(tzinfo=None)


class PlannerSetting(Base):
    """Key-value planner configuration (e.g. active_mode = 'liburan' | 'kuliah')."""

    __tablename__ = "planner_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)


class Reminder(Base):
    """Scheduled proactive WhatsApp reminder stored in WIB (Asia/Jakarta)."""

    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_jid: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False, index=True)
    recurrence: Mapped[str] = mapped_column(String(24), default="none", nullable=False)  # none | daily | weekly
    profile: Mapped[str] = mapped_column(String(24), default="all", nullable=False, index=True)  # liburan | kuliah | all
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False, index=True)  # pending | sent | cancelled
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=now_wib_naive, nullable=False)


class Task(Base):
    """Tracked assignment/task with optional WIB deadline, separate from recurring reminders."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_jid: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    deadline: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True, index=True)
    priority: Mapped[str] = mapped_column(String(16), default="medium", nullable=False)  # low | medium | high
    status: Mapped[str] = mapped_column(String(16), default="todo", nullable=False, index=True)  # todo | done
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=now_wib_naive, nullable=False)
