from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from adapters.storage.base_model import Base
from core.router import CommandContext, router
import modules.link_curator.commands as wa_commands
from modules.link_curator.models import CuratedItem
from modules.link_curator.repository import LinkCuratorRepository
from modules.link_curator.schemas import CuratedItemAnalysis


def _make_analysis(title: str, theme: str, explanation: str = "Ringkasan uji.") -> CuratedItemAnalysis:
    return CuratedItemAnalysis(
        title=title,
        short_summary=f"Ringkasan {title}.",
        simple_explanation=explanation,
        key_benefits=["Bermanfaat"],
        drawbacks_or_risks=["Perlu cek ulang"],
        attention_score=4,
        score_reason="Relevan",
        critical_notes="Solid.",
        suggested_theme=theme,
        confidence=0.9,
        important_terms=["Test"],
    )


def _ctx(text: str = "") -> CommandContext:
    return CommandContext(
        sender="6281",
        jid="6281@s.whatsapp.net",
        is_group=False,
        raw_message={},
        args=[],
        text=text,
    )


async def _make_repo(tmp_path):
    db_file = tmp_path / "test_mgmt.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    return LinkCuratorRepository(session_factory=factory), factory, engine


@pytest.mark.asyncio
async def test_cmd_hapus_valid_invalid_and_missing(tmp_path, monkeypatch):
    repo, _factory, engine = await _make_repo(tmp_path)
    monkeypatch.setattr(wa_commands, "repository", repo)
    try:
        await repo.save_analysis("https://example.com/a", _make_analysis("Alpha", "AI"))
        await repo.save_analysis("https://example.com/b", _make_analysis("Beta", "AI"))

        # Invalid format
        bad = await router.dispatch("/hapus abc", _ctx())
        assert "Contoh penggunaan" in bad

        # Non-existent index
        missing = await router.dispatch("/hapus 9.9", _ctx())
        assert "tidak ditemukan" in missing

        # Valid deletion
        ok = await router.dispatch("/hapus 1.2", _ctx())
        assert "[1.2]" in ok and "Beta" in ok and "https://example.com/b" in ok

        # Confirm gone from DB while 1.1 remains untouched
        assert await repo.get_by_index("1.2") is None
        remain = await repo.get_by_index("1.1")
        assert remain is not None and remain.title == "Alpha"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cmd_pindah_existing_new_and_same_category(tmp_path, monkeypatch):
    repo, _factory, engine = await _make_repo(tmp_path)
    monkeypatch.setattr(wa_commands, "repository", repo)
    try:
        await repo.save_analysis("https://example.com/a", _make_analysis("Alpha", "AI"))
        await repo.save_analysis("https://example.com/b", _make_analysis("Beta", "AI"))
        await repo.save_analysis("https://example.com/c", _make_analysis("Nmap", "Cysec"))

        # Missing args / invalid format
        assert "Contoh penggunaan" in await router.dispatch("/pindah 1.1", _ctx())
        assert "Contoh penggunaan" in await router.dispatch("/pindah xyz AI", _ctx())

        # Missing source item
        assert "tidak ditemukan" in await router.dispatch("/pindah 9.9 Cysec", _ctx())

        # Move to existing category -> appends cat_seq (2.2)
        moved_existing = await router.dispatch("/pindah 1.2 Cysec", _ctx())
        assert "[1.2]" in moved_existing and "[2.2]" in moved_existing and "Cysec" in moved_existing
        assert await repo.get_by_index("1.2") is None
        new_2_2 = await repo.get_by_index("2.2")
        assert new_2_2 is not None and new_2_2.title == "Beta"

        # Move to brand-new category -> auto-creates category 3 & code 3.1
        moved_new = await router.dispatch("/pindah 1.1 AI Engineering", _ctx())
        assert "[1.1]" in moved_new and "[3.1]" in moved_new and "AI Engineering" in moved_new
        new_3_1 = await repo.get_by_index("3.1")
        assert new_3_1 is not None and new_3_1.title == "Alpha"

        # Same-category no-op preserves index
        same = await router.dispatch("/pindah 3.1 ai engineering", _ctx())
        assert "sudah berada" in same
        assert await repo.get_by_index("3.1") is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cmd_rekap_default_custom_and_empty(tmp_path, monkeypatch):
    repo, factory, engine = await _make_repo(tmp_path)
    monkeypatch.setattr(wa_commands, "repository", repo)
    try:
        # Empty DB
        empty = await router.dispatch("/rekap", _ctx())
        assert "7 HARI" in empty and "Belum ada link" in empty

        # Invalid days argument
        bad = await router.dispatch("/rekap abc", _ctx())
        assert "Contoh penggunaan" in bad

        # Seed items at different timestamps
        await repo.save_analysis("https://example.com/1", _make_analysis("Item 1", "AI"))
        r2, _ = await repo.save_analysis("https://example.com/2", _make_analysis("Item 2", "AI"))
        r3, _ = await repo.save_analysis("https://example.com/3", _make_analysis("Item 3", "Cysec"))

        now = datetime.now(timezone.utc)
        async with factory() as session:
            # 12 days ago: excluded from /rekap (7d), included in /rekap 30
            await session.execute(
                update(CuratedItem)
                .where(CuratedItem.id == r2.id)
                .values(created_at=now - timedelta(days=12))
            )
            # 45 days ago: excluded from both /rekap and /rekap 30
            await session.execute(
                update(CuratedItem)
                .where(CuratedItem.id == r3.id)
                .values(created_at=now - timedelta(days=45))
            )
            await session.commit()

        recap_7 = await router.dispatch("/rekap", _ctx())
        assert "REKAP 7 HARI" in recap_7
        assert "*1 link*" in recap_7
        assert "*AI* — 1 link" in recap_7
        assert "Cysec" not in recap_7

        recap_30 = await router.dispatch("/rekap 30", _ctx())
        assert "REKAP 30 HARI" in recap_30
        assert "*2 link*" in recap_30
        assert "*AI* — 2 link" in recap_30
        assert "Cysec" not in recap_30
    finally:
        await engine.dispose()
