from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from adapters.storage.db import async_session_factory as default_session_factory
from modules.reminders.models import PlannerSetting, Reminder, Task, now_wib_naive

VALID_RECURRENCE = {"none", "daily", "weekly"}
VALID_PROFILES = {"liburan", "kuliah", "all"}
VALID_MODES = {"liburan", "kuliah"}
VALID_PRIORITIES = {"low", "medium", "high"}
DEFAULT_ACTIVE_MODE = "liburan"


@dataclass(frozen=True)
class ReminderRecord:
    id: int
    target_jid: str
    title: str
    remind_at: datetime
    recurrence: str
    profile: str
    status: str
    created_at: datetime


@dataclass(frozen=True)
class TaskRecord:
    id: int
    target_jid: str
    title: str
    deadline: Optional[datetime]
    priority: str
    status: str
    created_at: datetime


def _to_reminder_record(row: Reminder) -> ReminderRecord:
    return ReminderRecord(
        id=row.id,
        target_jid=row.target_jid,
        title=row.title,
        remind_at=row.remind_at,
        recurrence=row.recurrence,
        profile=row.profile or "all",
        status=row.status,
        created_at=row.created_at,
    )


def _to_task_record(row: Task) -> TaskRecord:
    return TaskRecord(
        id=row.id,
        target_jid=row.target_jid,
        title=row.title,
        deadline=row.deadline,
        priority=row.priority or "medium",
        status=row.status,
        created_at=row.created_at,
    )


def _normalize_wib_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        from modules.reminders.models import WIB_TZ

        return dt.astimezone(WIB_TZ).replace(tzinfo=None)
    return dt


class ReminderRepository:
    """Async SQLite repository for proactive reminders and planner_settings."""

    def __init__(
        self,
        session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
    ) -> None:
        self._session_factory = session_factory or default_session_factory

    async def get_active_mode(self) -> str:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(PlannerSetting).where(PlannerSetting.key == "active_mode")
                )
            ).scalar_one_or_none()
            if not row or row.value not in VALID_MODES:
                return DEFAULT_ACTIVE_MODE
            return row.value

    async def set_active_mode(self, mode: str) -> str:
        clean = (mode or "").strip().lower()
        if clean not in VALID_MODES:
            raise ValueError(f"Mode tidak valid: '{mode}'. Pilih 'liburan' atau 'kuliah'.")

        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(PlannerSetting).where(PlannerSetting.key == "active_mode")
                )
            ).scalar_one_or_none()
            if row:
                row.value = clean
            else:
                session.add(PlannerSetting(key="active_mode", value=clean))
            await session.commit()
            return clean

    async def get_active_semester(self) -> str:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(PlannerSetting).where(PlannerSetting.key == "active_semester")
                )
            ).scalar_one_or_none()
            if not row or not row.value.strip():
                return "sem1"
            return row.value.strip().lower()

    async def set_active_semester(self, semester: str) -> str:
        clean = (semester or "").strip().lower()
        if not clean or not clean.isalnum() or len(clean) > 16:
            raise ValueError(f"Nama semester tidak valid: '{semester}'. Contoh: 'sem1' atau 'sem2'.")

        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(PlannerSetting).where(PlannerSetting.key == "active_semester")
                )
            ).scalar_one_or_none()
            if row:
                row.value = clean
            else:
                session.add(PlannerSetting(key="active_semester", value=clean))
            await session.commit()
            return clean

    async def create(
        self,
        target_jid: str,
        title: str,
        remind_at: datetime,
        recurrence: str = "none",
        profile: str = "all",
    ) -> ReminderRecord:
        clean_rec = (recurrence or "none").strip().lower()
        if clean_rec not in VALID_RECURRENCE:
            clean_rec = "none"

        clean_profile = (profile or "all").strip().lower()
        if clean_profile not in VALID_PROFILES:
            clean_profile = "all"

        clean_title = (title or "Pengingat").strip()[:300]
        target_dt = _normalize_wib_naive(remind_at)

        async with self._session_factory() as session:
            row = Reminder(
                target_jid=target_jid.strip(),
                title=clean_title,
                remind_at=target_dt,
                recurrence=clean_rec,
                profile=clean_profile,
                status="pending",
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _to_reminder_record(row)

    async def list_pending(
        self,
        target_jid: Optional[str] = None,
        active_mode: Optional[str] = None,
    ) -> List[ReminderRecord]:
        async with self._session_factory() as session:
            stmt = select(Reminder).where(Reminder.status == "pending")
            if target_jid:
                stmt = stmt.where(Reminder.target_jid == target_jid)
            if active_mode and active_mode in VALID_MODES:
                stmt = stmt.where(or_(Reminder.profile == "all", Reminder.profile == active_mode))
            stmt = stmt.order_by(Reminder.remind_at.asc(), Reminder.id.asc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_reminder_record(r) for r in rows]

    async def list_for_day(
        self,
        day_wib: datetime,
        active_mode: str,
        target_jid: Optional[str] = None,
    ) -> List[ReminderRecord]:
        """Return active pending reminders scheduled on the given WIB calendar date."""
        ref = _normalize_wib_naive(day_wib)
        day_start = datetime(ref.year, ref.month, ref.day, 0, 0, 0)
        day_end = day_start + timedelta(days=1)

        async with self._session_factory() as session:
            stmt = select(Reminder).where(
                Reminder.status == "pending",
                Reminder.remind_at >= day_start,
                Reminder.remind_at < day_end,
            )
            if target_jid:
                stmt = stmt.where(Reminder.target_jid == target_jid)
            if active_mode in VALID_MODES:
                stmt = stmt.where(or_(Reminder.profile == "all", Reminder.profile == active_mode))
            stmt = stmt.order_by(Reminder.remind_at.asc(), Reminder.id.asc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_reminder_record(r) for r in rows]

    async def cancel(self, reminder_id: int, target_jid: Optional[str] = None) -> Optional[ReminderRecord]:
        async with self._session_factory() as session:
            stmt = select(Reminder).where(Reminder.id == int(reminder_id))
            if target_jid:
                stmt = stmt.where(Reminder.target_jid == target_jid)
            row = (await session.execute(stmt)).scalar_one_or_none()
            if not row:
                return None
            row.status = "cancelled"
            await session.commit()
            await session.refresh(row)
            return _to_reminder_record(row)

    async def get_due(
        self,
        now_wib: Optional[datetime] = None,
        active_mode: Optional[str] = None,
    ) -> List[ReminderRecord]:
        cutoff = _normalize_wib_naive(now_wib or now_wib_naive())
        async with self._session_factory() as session:
            stmt = select(Reminder).where(
                Reminder.status == "pending",
                Reminder.remind_at <= cutoff,
            )
            if active_mode and active_mode in VALID_MODES:
                stmt = stmt.where(or_(Reminder.profile == "all", Reminder.profile == active_mode))
            stmt = stmt.order_by(Reminder.remind_at.asc(), Reminder.id.asc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_reminder_record(r) for r in rows]

    async def mark_sent_or_advance(self, reminder_id: int, now_wib: Optional[datetime] = None) -> Optional[ReminderRecord]:
        """Mark one-off reminder as 'sent', or advance recurring reminder forward past now_wib."""
        ref_now = _normalize_wib_naive(now_wib or now_wib_naive())
        async with self._session_factory() as session:
            row = (
                await session.execute(select(Reminder).where(Reminder.id == int(reminder_id)))
            ).scalar_one_or_none()
            if not row:
                return None

            if row.recurrence == "daily":
                next_dt = row.remind_at + timedelta(days=1)
                while next_dt <= ref_now:
                    next_dt += timedelta(days=1)
                row.remind_at = next_dt
                row.status = "pending"
            elif row.recurrence == "weekly":
                next_dt = row.remind_at + timedelta(weeks=1)
                while next_dt <= ref_now:
                    next_dt += timedelta(weeks=1)
                row.remind_at = next_dt
                row.status = "pending"
            else:
                row.status = "sent"

            await session.commit()
            await session.refresh(row)
            return _to_reminder_record(row)


class TaskRepository:
    """Async SQLite repository for assignments and tasks with optional deadlines."""

    def __init__(
        self,
        session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
    ) -> None:
        self._session_factory = session_factory or default_session_factory

    async def create(
        self,
        target_jid: str,
        title: str,
        deadline: Optional[datetime] = None,
        priority: str = "medium",
    ) -> TaskRecord:
        clean_priority = (priority or "medium").strip().lower()
        if clean_priority not in VALID_PRIORITIES:
            clean_priority = "medium"

        clean_deadline = _normalize_wib_naive(deadline) if deadline else None
        async with self._session_factory() as session:
            row = Task(
                target_jid=target_jid.strip(),
                title=(title or "Tugas").strip()[:300],
                deadline=clean_deadline,
                priority=clean_priority,
                status="todo",
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _to_task_record(row)

    async def list_todo(self, target_jid: Optional[str] = None) -> List[TaskRecord]:
        async with self._session_factory() as session:
            stmt = select(Task).where(Task.status == "todo")
            if target_jid:
                stmt = stmt.where(Task.target_jid == target_jid)
            # Deadlines first (closest first), null deadlines last
            stmt = stmt.order_by(Task.deadline.is_(None), Task.deadline.asc(), Task.id.asc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_task_record(r) for r in rows]

    async def mark_done(self, task_id: int, target_jid: Optional[str] = None) -> Optional[TaskRecord]:
        async with self._session_factory() as session:
            stmt = select(Task).where(Task.id == int(task_id))
            if target_jid:
                stmt = stmt.where(Task.target_jid == target_jid)
            row = (await session.execute(stmt)).scalar_one_or_none()
            if not row:
                return None
            row.status = "done"
            await session.commit()
            await session.refresh(row)
            return _to_task_record(row)
