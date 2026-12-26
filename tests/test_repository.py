import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from adapters.llm.gemini import sanitize_schema_for_gemini
from adapters.storage.base_model import Base
from core.router import CommandContext, router
import modules.link_curator.commands as wa_commands
import modules.link_curator.models  # noqa: F401
from modules.link_curator.repository import LinkCuratorRepository
from modules.link_curator.schemas import CuratedItemAnalysis
from renderers.whatsapp_reply import WhatsAppReplyRenderer


def _make_analysis(title: str, theme: str, explanation: str, notes: str = "Cukup solid.", score: int = 4) -> CuratedItemAnalysis:
    return CuratedItemAnalysis(
        title=title,
        short_summary=f"Ringkasan singkat tentang {title}.",
        simple_explanation=explanation,
        key_benefits=["Cepat dipahami", "Praktis dipakai"],
        drawbacks_or_risks=["Perlu validasi manual"],
        attention_score=score,
        score_reason="Relevan dengan workflow harian",
        critical_notes=notes,
        suggested_theme=theme,
        confidence=0.92,
        important_terms=["Local-First", "RAG"],
    )


async def _make_isolated_repo(tmp_path):
    db_file = tmp_path / "test_curator.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    return LinkCuratorRepository(session_factory=factory), engine


@pytest.mark.asyncio
async def test_category_auto_numbering_and_dedup(tmp_path):
    repo, engine = await _make_isolated_repo(tmp_path)
    try:
        r1, c1 = await repo.save_analysis(
            "https://example.com/rea?utm_source=wa",
            _make_analysis("REA", "AI", "Tools analisis riset AI."),
        )
        r2, c2 = await repo.save_analysis(
            "https://example.com/llm",
            _make_analysis("LLM", "ai", "Model bahasa besar lokal."),
        )
        r3, c3 = await repo.save_analysis(
            "https://example.com/nmap",
            _make_analysis("Nmap", "Cysec", "Scanner jaringan untuk audit defensif."),
        )

        # Sequential numbering per category + case-insensitive merge ('ai' -> 'AI')
        assert c1 is True and r1.code == "1.1" and r1.category_name == "AI"
        assert c2 is True and r2.code == "1.2" and r2.category_name == "AI"
        assert c3 is True and r3.code == "2.1" and r3.category_name == "Cysec"

        # Duplicate URL with different tracking params returns existing without crashing
        dup, created_dup = await repo.save_analysis(
            "https://example.com/rea?utm_campaign=share&fbclid=xyz",
            _make_analysis("REA Duplicate", "Other", "Should not overwrite."),
        )
        assert created_dup is False
        assert dup.code == "1.1"
        assert dup.title == "REA"

        # Tree rendering matches requested format
        grouped = await repo.list_all_grouped()
        tree = WhatsAppReplyRenderer.format_category_tree(grouped)
        assert "1.) *AI*" in tree
        assert "   1.) REA" in tree
        assert "   2.) LLM" in tree
        assert "2.) *Cysec*" in tree
        assert "   1.) Nmap" in tree

        # Single category lookup by name & seq_num
        cat_by_name = await repo.list_by_category("cysec")
        assert cat_by_name is not None and len(cat_by_name[1]) == 1
        cat_by_num = await repo.list_by_category("1")
        assert cat_by_num is not None and len(cat_by_num[1]) == 2

        # Hierarchical index lookup
        item_1_2 = await repo.get_by_index("1.2")
        assert item_1_2 is not None and item_1_2.title == "LLM"

        # Case-insensitive search across fields & category
        hits_nmap = await repo.search("defensif")
        assert len(hits_nmap) == 1 and hits_nmap[0].code == "2.1"
        hits_cat = await repo.search("cysec")
        assert len(hits_cat) == 1 and hits_cat[0].title == "Nmap"
        hits_url = await repo.search("example.com/llm")
        assert len(hits_url) == 1 and hits_url[0].code == "1.2"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_commands_list_search_and_item(tmp_path, monkeypatch):
    repo, engine = await _make_isolated_repo(tmp_path)
    monkeypatch.setattr(wa_commands, "repository", repo)
    try:
        await repo.save_analysis("https://example.com/rea", _make_analysis("REA", "AI", "Riset AI."))
        await repo.save_analysis("https://example.com/llm", _make_analysis("LLM", "AI", "Large Language Model."))
        await repo.save_analysis("https://example.com/nmap", _make_analysis("Nmap", "Cysec", "Network mapper."))

        ctx = CommandContext(sender="6281", jid="6281@s.whatsapp.net", is_group=False, raw_message={}, args=[], text="")
        list_out = await router.dispatch("/list", ctx)
        assert "1.) *AI*" in list_out and "2.) *Cysec*" in list_out

        list_ai = await router.dispatch("/list AI", ctx)
        assert "REA" in list_ai and "LLM" in list_ai and "Nmap" not in list_ai

        search_out = await router.dispatch("/search nmap", ctx)
        assert "[2.1]" in search_out and "Nmap" in search_out

        item_out = await router.dispatch("/item 1.2", ctx)
        assert "[1.2] AI → LLM" in item_out
        assert "Apa ini" in item_out
        assert "Manfaat" in item_out
        assert "Kekurangan / Minus" in item_out
        assert "https://example.com/llm" in item_out
    finally:
        await engine.dispose()


def test_sanitize_schema_for_gemini():
    raw_schema = CuratedItemAnalysis.model_json_schema()
    cleaned = sanitize_schema_for_gemini(raw_schema)
    assert "title" not in cleaned
    assert "$defs" not in cleaned
    assert "default" not in cleaned["properties"]["key_benefits"]
    assert "title" not in cleaned["properties"]["title"]
    assert cleaned["properties"]["attention_score"]["type"] == "integer"
