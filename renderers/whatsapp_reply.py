from typing import List, Optional, Tuple
from core.config import settings
from modules.link_curator.repository import CategorySummary, RecapCategoryEntry, StoredCuratedItem
from modules.link_curator.schemas import CuratedItemAnalysis


class WhatsAppReplyRenderer:
    """Formats structured curated analysis and index queries for WhatsApp."""

    @staticmethod
    def format_analysis(
        analysis: CuratedItemAnalysis,
        item_number: Optional[str] = None,
        category_name: Optional[str] = None,
        is_duplicate: bool = False,
        source_url: Optional[str] = None,
    ) -> str:
        badge = settings.formatting.term_badge
        bold = settings.formatting.bold_terms

        def style_term(term: str) -> str:
            clean = term.strip()
            return f"{badge}*{clean}*" if bold else f"{badge}{clean}"

        terms_line = ""
        if analysis.important_terms:
            styled_terms = [style_term(t) for t in analysis.important_terms]
            terms_line = f"🔹 *Istilah Kunci:* {', '.join(styled_terms)}\n\n"

        stars = "⭐" * analysis.attention_score + "☆" * (5 - analysis.attention_score)

        # Header with hierarchical numbering: [1.2] AI → LLM
        cat_label = (category_name or analysis.suggested_theme or "").strip()
        if item_number and cat_label:
            header = f"📌 *[{item_number}] {cat_label} → {analysis.title}*"
        elif item_number:
            header = f"📌 *[{item_number}] {analysis.title}*"
        else:
            header = f"📌 *{analysis.title}*"

        duplicate_banner = ""
        if is_duplicate:
            duplicate_banner = "♻️ _Link ini sudah tersimpan sebelumnya. Menampilkan catatan yang ada:_\n\n"

        benefits_str = ""
        if analysis.key_benefits:
            bullets = [f"  • {b.strip()}" for b in analysis.key_benefits if b.strip()]
            benefits_str = "\n".join(bullets)

        drawbacks_str = ""
        if analysis.drawbacks_or_risks:
            bullets = [f"  • {d.strip()}" for d in analysis.drawbacks_or_risks if d.strip()]
            drawbacks_str = "\n".join(bullets)

        message = (
            f"{duplicate_banner}{header}\n\n"
            f"💡 *Apa ini:*\n{analysis.simple_explanation}\n\n"
        )

        if analysis.short_summary and analysis.short_summary.strip() != analysis.simple_explanation.strip():
            message += f"📝 *Ringkasan:*\n{analysis.short_summary}\n\n"

        if benefits_str:
            message += f"🚀 *Manfaat:*\n{benefits_str}\n\n"

        if drawbacks_str:
            message += f"⚠️ *Kekurangan / Minus:*\n{drawbacks_str}\n\n"

        message += (
            f"📊 *Skor:* {stars} ({analysis.attention_score}/5)\n"
            f"🔍 *Hype Check & Evaluasi Kritis:* {analysis.score_reason}. {analysis.critical_notes}\n\n"
            f"🏷️ *Kategori:* {cat_label} (Keyakinan: {int(analysis.confidence * 100)}%)\n\n"
            f"{terms_line}"
        )

        if source_url:
            message += f"🔗 *URL:* {source_url}\n"

        if item_number:
            message += f"_Ketik `/item {item_number}` kapan saja untuk membuka ulang._"

        return message.strip()

    @staticmethod
    def format_category_tree(
        grouped: List[Tuple[CategorySummary, List[StoredCuratedItem]]]
    ) -> str:
        """Render numbered category tree: 1.) AI -> 1.) REA, 2.) LLM."""
        if not grouped:
            return (
                "📚 *Belum ada link tersimpan.*\n"
                "Kirim langsung tautan web/artikel untuk mulai mengisi Second Brain-mu!"
            )

        lines = ["📚 *DAFTAR SECOND BRAIN*\n"]
        for category, items in grouped:
            lines.append(f"{category.seq_num}.) *{category.name}*")
            if not items:
                lines.append("   _(kosong)_")
            else:
                for item in items:
                    lines.append(f"   {item.cat_seq}.) {item.title}")
        lines.append("\n_Tip: `/list <kategori>`, `/item 1.2`, atau `/search <kata kunci>`_")
        return "\n".join(lines)

    @staticmethod
    def format_single_category(
        category: CategorySummary, items: List[StoredCuratedItem]
    ) -> str:
        lines = [f"📂 *{category.seq_num}.) {category.name}* ({len(items)} item)\n"]
        if not items:
            lines.append("_(Belum ada item di kategori ini)_")
            return "\n".join(lines)

        for item in items:
            stars = "⭐" * max(1, min(5, item.attention_score))
            lines.append(f"   {item.cat_seq}.) *{item.title}* `[{item.code}]` {stars}")
            if item.short_summary:
                snippet = item.short_summary.strip()
                if len(snippet) > 120:
                    snippet = snippet[:117] + "..."
                lines.append(f"       _{snippet}_")
        lines.append("\n_Ketik `/item <nomor>` (contoh: `/item 1.1`) untuk detail lengkap._")
        return "\n".join(lines)

    @staticmethod
    def format_search_results(keyword: str, results: List[StoredCuratedItem]) -> str:
        if not results:
            return f"🔍 Tidak ada catatan yang cocok dengan `{keyword}`."

        lines = [f"🔍 *Hasil pencarian untuk:* `{keyword}` ({len(results)} ditemukan)\n"]
        for item in results:
            summary_src = (item.short_summary or item.simple_explanation or "").strip()
            snippet = summary_src[:120] + "..." if len(summary_src) > 120 else summary_src
            lines.append(f"• *[{item.code}]* {item.category_name} → *{item.title}*")
            if snippet:
                lines.append(f"  _{snippet}_")
        lines.append("\n_Ketik `/item <nomor>` untuk membuka detail lengkap._")
        return "\n".join(lines)

    @staticmethod
    def format_item_detail(record: StoredCuratedItem) -> str:
        return WhatsAppReplyRenderer.format_analysis(
            analysis=record.to_analysis(),
            item_number=record.code,
            category_name=record.category_name,
            is_duplicate=False,
            source_url=record.url,
        )

    @staticmethod
    def format_deleted(record: StoredCuratedItem) -> str:
        url_short = record.url if len(record.url) <= 80 else record.url[:77] + "..."
        return (
            f"🗑️ *Item [{record.code}] dihapus*\n"
            f"• Kategori: {record.category_name}\n"
            f"• Judul: *{record.title}*\n"
            f"• URL: `{url_short}`"
        )

    @staticmethod
    def format_moved(
        old_record: StoredCuratedItem, new_record: StoredCuratedItem
    ) -> str:
        if old_record.category_id == new_record.category_id:
            return (
                f"ℹ️ Item *[{old_record.code}] {old_record.title}* "
                f"sudah berada di tema *{new_record.category_name}*."
            )
        return (
            f"🔄 *Item dipindahkan*\n"
            f"• Judul: *{new_record.title}*\n"
            f"• Nomor: `[{old_record.code}]` → `[{new_record.code}]`\n"
            f"• Tema: {old_record.category_name} → *{new_record.category_name}*"
        )

    @staticmethod
    def format_recap(
        days: int, total: int, entries: List[RecapCategoryEntry]
    ) -> str:
        if total == 0 or not entries:
            return (
                f"📊 *REKAP {days} HARI TERAKHIR*\n\n"
                f"Belum ada link yang disimpan dalam {days} hari terakhir."
            )

        lines = [
            f"📊 *REKAP {days} HARI TERAKHIR*",
            f"Total tersimpan: *{total} link*\n",
        ]
        for entry in entries:
            lines.append(f"• {entry.seq_num}.) *{entry.name}* — {entry.count} link")
        lines.append("\n_Tip: `/list` untuk lihat semua atau `/rekap 30` untuk rentang lain._")
        return "\n".join(lines)

    @staticmethod
    def format_fetch_failed(url: str, platform: str, reason: Optional[str] = None) -> str:
        return (
            f"Maaf, aku belum berhasil membaca otomatis isi dari tautan ({platform}):\n"
            f"`{url}`\n\n"
            "Bisa bantu kirimkan rangkuman singkat, *caption*, atau tangkapan layarnya? "
            "Biar tetap bisa aku analisis dan simpan ke kurasi catatanmu! 📝"
        )
