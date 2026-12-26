from datetime import datetime, timezone
from typing import List
from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from adapters.storage.base_model import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Category(Base):
    """Curated topic category with stable sequential numbering (1, 2, 3...)."""

    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    seq_num: Mapped[int] = mapped_column(Integer, unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Lowercased canonical key to guarantee case-insensitive uniqueness in SQLite
    name_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, nullable=False)

    items: Mapped[List["CuratedItem"]] = relationship(
        "CuratedItem",
        back_populates="category",
        order_by="CuratedItem.cat_seq",
        cascade="all, delete-orphan",
    )


class CuratedItem(Base):
    """Saved link analysis item numbered sequentially inside its category."""

    __tablename__ = "items"
    __table_args__ = (
        UniqueConstraint("category_id", "cat_seq", name="uq_items_category_seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cat_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    url: Mapped[str] = mapped_column(Text, unique=True, nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(64), default="web", nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    short_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    simple_explanation: Mapped[str] = mapped_column(Text, default="", nullable=False)
    key_benefits_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    drawbacks_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    attention_score: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    score_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    critical_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    important_terms_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.8, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, nullable=False)

    category: Mapped[Category] = relationship("Category", back_populates="items")
