from pathlib import Path
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from adapters.storage.base_model import Base
from core.config import PROJECT_ROOT
from core.router import CommandContext, router
import modules.knowledge.commands as kb_commands
from modules.knowledge.service import KnowledgeService, MAX_CONTEXT_CHARS
import modules.reminders.models  # noqa: F401
from modules.reminders.repository import ReminderRepository


class _StubKnowledgeLLM:
    def __init__(self, reply: str = "Ringkasan singkat dari arsip lokal."):
        self.reply = reply
        self.last_prompt = ""

    async def generate_text(self, prompt, system_instruction=None):
        self.last_prompt = prompt
        return self.reply

    async def generate_structured(self, prompt, schema, system_instruction=None):
        raise NotImplementedError

    async def health_check(self):
        return True


async def _make_isolated_settings_repo(tmp_path):
    db_file = tmp_path / "test_kb.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    return ReminderRepository(session_factory=factory), engine


def test_all_eight_sem1_markdown_files_exist():
    sem1_dir = PROJECT_ROOT / "data" / "knowledge" / "sem1"
    expected = {
        "daspro.md",
        "fisika.md",
        "matdas.md",
        "pancasila.md",
        "k3l.md",
        "kti.md",
        "ctps.md",
        "bahasa_inggris_1.md",
    }
    actual = {p.name for p in sem1_dir.glob("*.md")}
    assert expected.issubset(actual)
    for fname in expected:
        assert (sem1_dir / fname).stat().st_size > 200
    assert (PROJECT_ROOT / "data" / "knowledge" / "sem2" / ".gitkeep").exists()


@pytest.mark.asyncio
async def test_semester_matkul_and_tanya_commands(tmp_path, monkeypatch):
    settings_repo, engine = await _make_isolated_settings_repo(tmp_path)
    stub_llm = _StubKnowledgeLLM("Hukum Ohm: V = I * R, dan untuk kapasitor seri pakai kebalikan resistor.")
    kb_service = KnowledgeService(settings_repo=settings_repo, llm=stub_llm)

    monkeypatch.setattr(kb_commands, "settings_repo", settings_repo)
    monkeypatch.setattr(kb_commands, "knowledge_service", kb_service)

    try:
        ctx = CommandContext(
            sender="628123",
            jid="628123@s.whatsapp.net",
            is_group=False,
            raw_message={},
            args=[],
            text="",
        )

        # Default semester is sem1
        sem_out = await router.dispatch("/semester", ctx)
        assert "sem1" in sem_out

        # /matkul lists all 8 files in sem1
        matkul_out = await router.dispatch("/matkul", ctx)
        assert "daspro.md" in matkul_out
        assert "fisika.md" in matkul_out
        assert "kti.md" in matkul_out
        assert "bahasa_inggris_1.md" in matkul_out

        # /tanya retrieves compact excerpts (<= 2 chunks, <= 1200 chars)
        chunks = kb_service.retrieve_relevant_chunks("fisika hukum ohm kapasitor", active_semester="sem1")
        assert 1 <= len(chunks) <= 2
        compact = kb_service.build_compact_context(chunks)
        assert len(compact) <= MAX_CONTEXT_CHARS

        tanya_out = await router.dispatch("/tanya fisika hukum ohm", ctx)
        assert "Sumber:" in tanya_out
        assert "sem1/fisika.md" in tanya_out
        assert "V = I * R" in tanya_out

        # Switch to sem2 -> empty notice, but explicit 'sem1' query still works!
        switch_out = await router.dispatch("/semester sem2", ctx)
        assert "sem2" in switch_out
        matkul_sem2 = await router.dispatch("/matkul", ctx)
        assert "Belum ada catatan" in matkul_sem2

        cross_out = await router.dispatch("/tanya sem1 daspro array jagged", ctx)
        assert "sem1/daspro.md" in cross_out
    finally:
        await engine.dispose()
