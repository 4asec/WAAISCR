from datetime import datetime, timedelta
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from adapters.storage.base_model import Base
from core.router import CommandContext, router
import modules.reminders.commands as rem_commands
import modules.reminders.models  # noqa: F401
from modules.reminders.repository import ReminderRepository, TaskRepository
from modules.reminders.schemas import ReminderIntent, TaskIntent
from modules.reminders.service import ReminderService, has_reminder_keyword


class _StubLLM:
    def __init__(self, intent=None, text_reply: str = "• 12:30–13:30 — Istirahat\n• 13:30–15:00 — Kerjakan tugas"):
        self._intent = intent
        self._text_reply = text_reply
        self.last_prompt = ""

    async def generate_structured(self, prompt, schema, system_instruction=None):
        self.last_prompt = prompt
        if isinstance(self._intent, dict):
            return self._intent[schema.__name__]
        return self._intent

    async def generate_text(self, prompt, system_instruction=None):
        self.last_prompt = prompt
        return self._text_reply

    async def health_check(self):
        return True


async def _make_isolated_repos(tmp_path):
    db_file = tmp_path / "test_planner.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    return ReminderRepository(session_factory=factory), TaskRepository(session_factory=factory), engine


def test_has_reminder_keyword():
    assert has_reminder_keyword("ingetin besok jam 07:30 ada kuliah")
    assert has_reminder_keyword("Tolong buat reminder cek server")
    assert has_reminder_keyword("cek jadwal hari ini")
    assert not has_reminder_keyword("https://github.com/nmap/nmap")


@pytest.mark.asyncio
async def test_reminder_commands_create_list_cancel(tmp_path, monkeypatch):
    rem_repo, task_repo, engine = await _make_isolated_repos(tmp_path)
    stub_intent = ReminderIntent(
        is_reminder=True,
        title="Kuliah Basis Data",
        remind_at_iso="2026-12-28T07:30:00",
        recurrence="none",
        profile="all",
    )
    service = ReminderService(llm=_StubLLM(stub_intent), repository=rem_repo, task_repository=task_repo)
    monkeypatch.setattr(rem_commands, "repository", rem_repo)
    monkeypatch.setattr(rem_commands, "task_repository", task_repo)
    monkeypatch.setattr(rem_commands, "reminder_service", service)

    try:
        ctx = CommandContext(
            sender="628123",
            jid="628123@s.whatsapp.net",
            is_group=False,
            raw_message={},
            args=[],
            text="",
        )
        create_out = await router.dispatch("/ingetin besok jam 07:30 ada kuliah basis data", ctx)
        assert "PENGINGAT TERSIMPAN" in create_out
        assert "Kuliah Basis Data" in create_out
        assert "#1" in create_out

        list_out = await router.dispatch("/jadwal", ctx)
        assert "JADWAL PENGINGAT AKTIF" in list_out
        assert "Kuliah Basis Data" in list_out

        cancel_out = await router.dispatch("/batal 1", ctx)
        assert "dibatalkan" in cancel_out.lower()

        empty_out = await router.dispatch("/jadwal", ctx)
        assert "Belum ada jadwal pengingat aktif" in empty_out
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_process_due_reminders_respects_active_mode_and_recurrence(tmp_path):
    rem_repo, task_repo, engine = await _make_isolated_repos(tmp_path)
    now_wib = datetime(2026, 12, 27, 12, 0, 0)
    sent_messages = []

    async def mock_send(to: str, text: str) -> bool:
        sent_messages.append((to, text))
        return True

    try:
        # Default active_mode must be 'liburan'
        assert await rem_repo.get_active_mode() == "liburan"

        r_all = await rem_repo.create(
            target_jid="628111@s.whatsapp.net",
            title="Minum Air",
            remind_at=now_wib - timedelta(minutes=1),
            recurrence="none",
            profile="all",
        )
        r_kuliah = await rem_repo.create(
            target_jid="628111@s.whatsapp.net",
            title="Masuk Kelas TI-1F",
            remind_at=now_wib - timedelta(minutes=1),
            recurrence="weekly",
            profile="kuliah",
        )
        r_liburan = await rem_repo.create(
            target_jid="628111@s.whatsapp.net",
            title="Project Mandiri Liburan",
            remind_at=now_wib,
            recurrence="daily",
            profile="liburan",
        )

        service = ReminderService(
            llm=_StubLLM(ReminderIntent(is_reminder=False)),
            repository=rem_repo,
            task_repository=task_repo,
        )
        count = await service.process_due_reminders(mock_send, now_wib=now_wib)

        # Under mode='liburan', only 'all' and 'liburan' fire — 'kuliah' stays silent!
        assert count == 2
        titles_sent = " ".join(text for _, text in sent_messages)
        assert "Minum Air" in titles_sent
        assert "Project Mandiri Liburan" in titles_sent
        assert "Masuk Kelas TI-1F" not in titles_sent

        pending = await rem_repo.list_pending()
        pending_ids = {r.id for r in pending}
        assert r_all.id not in pending_ids
        assert r_kuliah.id in pending_ids
        assert r_liburan.id in pending_ids

        # Switch to 'kuliah' -> now r_kuliah fires and advances weekly!
        await rem_repo.set_active_mode("kuliah")
        sent_messages.clear()
        count2 = await service.process_due_reminders(mock_send, now_wib=now_wib)
        assert count2 == 1
        assert "Masuk Kelas TI-1F" in sent_messages[0][1]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_mode_tasks_done_and_replan_commands(tmp_path, monkeypatch):
    rem_repo, task_repo, engine = await _make_isolated_repos(tmp_path)
    stub_llm = _StubLLM(
        intent={
            "TaskIntent": TaskIntent(
                title="Laporan Jaringan",
                deadline_iso="2026-12-28T23:59:00",
                priority="high",
            )
        },
        text_reply="• 12:30–13:30 — Makan siang & istirahat\n• 13:30–15:30 — Laporan Jaringan",
    )
    service = ReminderService(llm=stub_llm, repository=rem_repo, task_repository=task_repo)
    monkeypatch.setattr(rem_commands, "repository", rem_repo)
    monkeypatch.setattr(rem_commands, "task_repository", task_repo)
    monkeypatch.setattr(rem_commands, "reminder_service", service)

    try:
        ctx = CommandContext(
            sender="628123",
            jid="628123@s.whatsapp.net",
            is_group=False,
            raw_message={},
            args=[],
            text="",
        )

        # /mode check & switch
        mode_default = await router.dispatch("/mode", ctx)
        assert "liburan" in mode_default
        mode_switch = await router.dispatch("/mode kuliah", ctx)
        assert "kuliah" in mode_switch

        # /tugas create & list
        add_task = await router.dispatch("/tugas Laporan Jaringan besok malam", ctx)
        assert "TUGAS TERSIMPAN" in add_task
        assert "Laporan Jaringan" in add_task

        list_tasks = await router.dispatch("/tugas", ctx)
        assert "DAFTAR TUGAS AKTIF" in list_tasks
        assert "Laporan Jaringan" in list_tasks

        # /replan includes todo tasks and condition
        replan_out = await router.dispatch("/replan pulang lebih awal jam 12:00", ctx)
        assert "RENCANA HARIAN DINAMIS" in replan_out
        assert "Makan siang & istirahat" in replan_out
        assert "Laporan Jaringan" in stub_llm.last_prompt
        assert "pulang lebih awal jam 12:00" in stub_llm.last_prompt

        # /selesai marks task done
        done_out = await router.dispatch("/selesai 1", ctx)
        assert "selesai" in done_out.lower()
        empty_tasks = await router.dispatch("/tugas", ctx)
        assert "Tidak ada tugas aktif" in empty_tasks
    finally:
        await engine.dispose()
