import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from adapters.storage.db import async_session_factory as default_session_factory
from fetchers.normalizer import URLNormalizer
from modules.link_curator.models import Category, CuratedItem
from modules.link_curator.schemas import CuratedItemAnalysis


@dataclass(frozen=True)
class CategorySummary:
    id: int
    seq_num: int
    name: str
    item_count: int = 0


@dataclass(frozen=True)
class RecapCategoryEntry:
    seq_num: int
    name: str
    count: int


def parse_item_index(raw_index: str) -> Optional[Tuple[int, int]]:
    """Parse hierarchical item code such as '1.2' or '[1.2]' into (cat_seq_num, item_cat_seq)."""
    cleaned = (raw_index or "").strip().strip("[]()")
    match = re.fullmatch(r"(\d+)\s*[.\-:/]\s*(\d+)", cleaned)
    if not match:
        return None
    cat_seq_num = int(match.group(1))
    item_cat_seq = int(match.group(2))
    if cat_seq_num < 1 or item_cat_seq < 1:
        return None
    return cat_seq_num, item_cat_seq


@dataclass(frozen=True)
class StoredCuratedItem:
    id: int
    category_id: int
    category_seq: int
    category_name: str
    cat_seq: int
    url: str
    platform: str
    title: str
    short_summary: str
    simple_explanation: str
    key_benefits: List[str]
    drawbacks_or_risks: List[str]
    attention_score: int
    score_reason: str
    critical_notes: str
    important_terms: List[str]
    confidence: float
    created_at: Optional[datetime]

    @property
    def code(self) -> str:
        """Stable hierarchical index such as '1.2'."""
        return f"{self.category_seq}.{self.cat_seq}"

    def to_analysis(self) -> CuratedItemAnalysis:
        """Convert stored row back to CuratedItemAnalysis schema."""
        score = max(1, min(5, int(self.attention_score or 3)))
        conf = max(0.0, min(1.0, float(self.confidence or 0.0)))
        return CuratedItemAnalysis(
            title=self.title,
            short_summary=self.short_summary or self.simple_explanation,
            simple_explanation=self.simple_explanation,
            key_benefits=list(self.key_benefits),
            drawbacks_or_risks=list(self.drawbacks_or_risks),
            attention_score=score,
            score_reason=self.score_reason,
            critical_notes=self.critical_notes,
            suggested_theme=self.category_name,
            confidence=conf,
            important_terms=list(self.important_terms),
        )


def _safe_json_list(raw: str) -> List[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _normalize_category_name(raw_name: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw_name or "").strip())
    return cleaned[:120] if cleaned else "Umum"


def _to_record(item: CuratedItem, category: Category) -> StoredCuratedItem:
    return StoredCuratedItem(
        id=item.id,
        category_id=category.id,
        category_seq=category.seq_num,
        category_name=category.name,
        cat_seq=item.cat_seq,
        url=item.url,
        platform=item.platform,
        title=item.title,
        short_summary=item.short_summary,
        simple_explanation=item.simple_explanation,
        key_benefits=_safe_json_list(item.key_benefits_json),
        drawbacks_or_risks=_safe_json_list(item.drawbacks_json),
        attention_score=item.attention_score,
        score_reason=item.score_reason,
        critical_notes=item.critical_notes,
        important_terms=_safe_json_list(item.important_terms_json),
        confidence=item.confidence,
        created_at=item.created_at,
    )


class LinkCuratorRepository:
    """Async SQLite repository handling category auto-numbering, dedup, and search."""

    def __init__(
        self,
        session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
    ) -> None:
        self._session_factory = session_factory or default_session_factory

    async def get_by_url(self, raw_or_normalized_url: str) -> Optional[StoredCuratedItem]:
        """Lookup existing item by normalized URL."""
        norm_url = URLNormalizer.normalize_url(raw_or_normalized_url)
        async with self._session_factory() as session:
            stmt = (
                select(CuratedItem)
                .options(selectinload(CuratedItem.category))
                .where(CuratedItem.url == norm_url)
            )
            item = (await session.execute(stmt)).scalar_one_or_none()
            if not item or not item.category:
                return None
            return _to_record(item, item.category)

    async def _get_or_create_category(self, session: AsyncSession, raw_name: str) -> Category:
        display_name = _normalize_category_name(raw_name)
        name_key = display_name.lower()

        existing = (
            await session.execute(select(Category).where(Category.name_key == name_key))
        ).scalar_one_or_none()
        if existing:
            return existing

        max_seq = (await session.execute(select(func.max(Category.seq_num)))).scalar() or 0
        category = Category(seq_num=int(max_seq) + 1, name=display_name, name_key=name_key)
        session.add(category)
        await session.flush()
        return category

    async def save_analysis(
        self,
        url: str,
        analysis: CuratedItemAnalysis,
        platform: str = "web",
    ) -> Tuple[StoredCuratedItem, bool]:
        """Persist curated analysis with per-category sequential numbering.

        Returns:
            (record, created) — `created` is False if the normalized URL already existed.
        """
        norm_url = URLNormalizer.normalize_url(url)

        async with self._session_factory() as session:
            # Check duplicate URL first
            existing_stmt = (
                select(CuratedItem)
                .options(selectinload(CuratedItem.category))
                .where(CuratedItem.url == norm_url)
            )
            existing_item = (await session.execute(existing_stmt)).scalar_one_or_none()
            if existing_item and existing_item.category:
                return _to_record(existing_item, existing_item.category), False

            try:
                category = await self._get_or_create_category(session, analysis.suggested_theme)
                max_cat_seq = (
                    await session.execute(
                        select(func.max(CuratedItem.cat_seq)).where(
                            CuratedItem.category_id == category.id
                        )
                    )
                ).scalar() or 0

                item = CuratedItem(
                    category_id=category.id,
                    cat_seq=int(max_cat_seq) + 1,
                    url=norm_url,
                    platform=(platform or "web")[:64],
                    title=(analysis.title or norm_url).strip()[:300],
                    short_summary=(analysis.short_summary or "").strip(),
                    simple_explanation=(analysis.simple_explanation or "").strip(),
                    key_benefits_json=json.dumps(analysis.key_benefits or [], ensure_ascii=False),
                    drawbacks_json=json.dumps(analysis.drawbacks_or_risks or [], ensure_ascii=False),
                    attention_score=max(1, min(5, int(analysis.attention_score or 3))),
                    score_reason=(analysis.score_reason or "").strip(),
                    critical_notes=(analysis.critical_notes or "").strip(),
                    important_terms_json=json.dumps(analysis.important_terms or [], ensure_ascii=False),
                    confidence=max(0.0, min(1.0, float(analysis.confidence or 0.0))),
                )
                session.add(item)
                await session.commit()
                await session.refresh(item)
                return _to_record(item, category), True
            except IntegrityError:
                await session.rollback()
                # Gracefully return existing item on concurrent duplicate URL insert
                retry_item = (await session.execute(existing_stmt)).scalar_one_or_none()
                if retry_item and retry_item.category:
                    return _to_record(retry_item, retry_item.category), False
                raise

    async def list_all_grouped(self) -> List[Tuple[CategorySummary, List[StoredCuratedItem]]]:
        """Return all categories ordered by seq_num, each with items ordered by cat_seq."""
        async with self._session_factory() as session:
            stmt = (
                select(Category)
                .options(selectinload(Category.items))
                .order_by(Category.seq_num.asc())
            )
            categories = (await session.execute(stmt)).scalars().all()
            grouped: List[Tuple[CategorySummary, List[StoredCuratedItem]]] = []
            for cat in categories:
                sorted_items = sorted(cat.items, key=lambda i: i.cat_seq)
                summary = CategorySummary(
                    id=cat.id,
                    seq_num=cat.seq_num,
                    name=cat.name,
                    item_count=len(sorted_items),
                )
                records = [_to_record(it, cat) for it in sorted_items]
                grouped.append((summary, records))
            return grouped

    async def list_by_category(
        self, query: str
    ) -> Optional[Tuple[CategorySummary, List[StoredCuratedItem]]]:
        """Find a category by seq_num (e.g. '1') or case-insensitive name (exact or partial)."""
        cleaned = (query or "").strip()
        if not cleaned:
            return None

        async with self._session_factory() as session:
            cat: Optional[Category] = None

            if cleaned.isdigit():
                stmt = (
                    select(Category)
                    .options(selectinload(Category.items))
                    .where(Category.seq_num == int(cleaned))
                )
                cat = (await session.execute(stmt)).scalar_one_or_none()

            if cat is None:
                key = cleaned.lower()
                exact_stmt = (
                    select(Category)
                    .options(selectinload(Category.items))
                    .where(Category.name_key == key)
                )
                cat = (await session.execute(exact_stmt)).scalar_one_or_none()

            if cat is None:
                like_stmt = (
                    select(Category)
                    .options(selectinload(Category.items))
                    .where(func.lower(Category.name).like(f"%{cleaned.lower()}%"))
                    .order_by(Category.seq_num.asc())
                    .limit(1)
                )
                cat = (await session.execute(like_stmt)).scalar_one_or_none()

            if cat is None:
                return None

            sorted_items = sorted(cat.items, key=lambda i: i.cat_seq)
            summary = CategorySummary(
                id=cat.id,
                seq_num=cat.seq_num,
                name=cat.name,
                item_count=len(sorted_items),
            )
            return summary, [_to_record(it, cat) for it in sorted_items]

    async def get_by_index(self, raw_index: str) -> Optional[StoredCuratedItem]:
        """Lookup item by hierarchical code such as '1.2' or '[1.2]'."""
        parsed = parse_item_index(raw_index)
        if not parsed:
            return None
        cat_seq_num, item_cat_seq = parsed

        async with self._session_factory() as session:
            stmt = (
                select(CuratedItem)
                .join(Category, CuratedItem.category_id == Category.id)
                .options(selectinload(CuratedItem.category))
                .where(Category.seq_num == cat_seq_num, CuratedItem.cat_seq == item_cat_seq)
            )
            item = (await session.execute(stmt)).scalar_one_or_none()
            if not item or not item.category:
                return None
            return _to_record(item, item.category)

    async def delete_by_index(self, raw_index: str) -> Optional[StoredCuratedItem]:
        """Delete an item by hierarchical code (e.g. '1.2') without renumbering others."""
        parsed = parse_item_index(raw_index)
        if not parsed:
            return None
        cat_seq_num, item_cat_seq = parsed

        async with self._session_factory() as session:
            stmt = (
                select(CuratedItem)
                .join(Category, CuratedItem.category_id == Category.id)
                .options(selectinload(CuratedItem.category))
                .where(Category.seq_num == cat_seq_num, CuratedItem.cat_seq == item_cat_seq)
            )
            item = (await session.execute(stmt)).scalar_one_or_none()
            if not item or not item.category:
                return None
            snapshot = _to_record(item, item.category)
            await session.delete(item)
            await session.commit()
            return snapshot

    async def move_item(
        self, raw_index: str, target_theme: str
    ) -> Optional[Tuple[StoredCuratedItem, StoredCuratedItem]]:
        """Move an item to target theme (creating category if needed) with new auto-number.

        Returns:
            (old_record, new_record) or None if source item does not exist.
        """
        parsed = parse_item_index(raw_index)
        if not parsed:
            return None
        cat_seq_num, item_cat_seq = parsed

        async with self._session_factory() as session:
            stmt = (
                select(CuratedItem)
                .join(Category, CuratedItem.category_id == Category.id)
                .options(selectinload(CuratedItem.category))
                .where(Category.seq_num == cat_seq_num, CuratedItem.cat_seq == item_cat_seq)
            )
            item = (await session.execute(stmt)).scalar_one_or_none()
            if not item or not item.category:
                return None

            old_record = _to_record(item, item.category)
            target_cat = await self._get_or_create_category(session, target_theme)
            if target_cat.id == item.category_id:
                return old_record, old_record

            max_cat_seq = (
                await session.execute(
                    select(func.max(CuratedItem.cat_seq)).where(
                        CuratedItem.category_id == target_cat.id
                    )
                )
            ).scalar() or 0

            item.category_id = target_cat.id
            item.cat_seq = int(max_cat_seq) + 1
            await session.commit()
            await session.refresh(item)
            return old_record, _to_record(item, target_cat)

    async def recap_by_days(self, days: int = 7) -> Tuple[int, List[RecapCategoryEntry]]:
        """Count curated items saved within the last `days` days, grouped by category."""
        safe_days = max(1, min(3650, int(days)))
        cutoff = datetime.now(timezone.utc) - timedelta(days=safe_days)

        async with self._session_factory() as session:
            stmt = (
                select(CuratedItem)
                .join(Category, CuratedItem.category_id == Category.id)
                .options(selectinload(CuratedItem.category))
                .order_by(Category.seq_num.asc(), CuratedItem.cat_seq.asc())
            )
            items = (await session.execute(stmt)).scalars().all()

            counts: Dict[int, RecapCategoryEntry] = {}
            total = 0
            for item in items:
                if not item.category or not item.created_at:
                    continue
                created = item.created_at
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created < cutoff:
                    continue
                total += 1
                cat = item.category
                prev = counts.get(cat.seq_num)
                counts[cat.seq_num] = RecapCategoryEntry(
                    seq_num=cat.seq_num,
                    name=cat.name,
                    count=(prev.count + 1) if prev else 1,
                )

            entries = [counts[k] for k in sorted(counts.keys())]
            return total, entries

    async def search(self, keyword: str, limit: int = 15) -> List[StoredCuratedItem]:
        """Case-insensitive search across title, summary, notes, URL, and category name."""
        term = (keyword or "").strip().lower()
        if not term:
            return []

        pattern = f"%{term}%"
        async with self._session_factory() as session:
            stmt = (
                select(CuratedItem)
                .join(Category, CuratedItem.category_id == Category.id)
                .options(selectinload(CuratedItem.category))
                .where(
                    or_(
                        func.lower(CuratedItem.title).like(pattern),
                        func.lower(CuratedItem.short_summary).like(pattern),
                        func.lower(CuratedItem.simple_explanation).like(pattern),
                        func.lower(CuratedItem.critical_notes).like(pattern),
                        func.lower(CuratedItem.url).like(pattern),
                        func.lower(Category.name).like(pattern),
                    )
                )
                .order_by(Category.seq_num.asc(), CuratedItem.cat_seq.asc())
                .limit(max(1, min(50, limit)))
            )
            items = (await session.execute(stmt)).scalars().all()
            return [_to_record(it, it.category) for it in items if it.category]
