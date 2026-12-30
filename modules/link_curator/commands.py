from core.config import settings
from core.router import CommandContext, router
from adapters.channel.whatsapp_baileys import WhatsAppBaileysAdapter
from modules.link_curator.repository import LinkCuratorRepository, parse_item_index
from renderers.whatsapp_reply import WhatsAppReplyRenderer

wa_adapter = WhatsAppBaileysAdapter()
repository = LinkCuratorRepository()


@router.register(
    name="bantuan",
    description="Menampilkan panduan perintah yang tersedia",
    usage="/bantuan",
    module="core",
    aliases=["help", "?", "bantu"],
)
async def cmd_bantuan(ctx: CommandContext) -> str:
    commands = router.get_all_commands()
    lines = ["🤖 *DAFTAR PERINTAH LINK CURATOR*\n"]
    for _name, meta in sorted(commands.items()):
        lines.append(f"• `{meta.usage}` : {meta.description}")
    lines.append("\n_Catatan: Kirim langsung tautan/link web apa saja untuk otomatis dirangkum dan disimpan bernomor._")
    return "\n".join(lines)


@router.register(
    name="status",
    description="Memeriksa status gateway WhatsApp, LLM, dan sistem",
    usage="/status",
    module="core",
)
async def cmd_status(ctx: CommandContext) -> str:
    wa_status = await wa_adapter.get_status()
    status_label = wa_status.get("status", "unknown")

    if status_label == "connected":
        conn_text = "🟢 Terhubung (*Connected*)"
    elif status_label == "reconnecting":
        conn_text = "🟡 Menghubungkan ulang (*Reconnecting*)"
    elif status_label == "logged_out":
        conn_text = "🔴 Sesi habis (*Logged out*) - Butuh tautkan ulang"
    else:
        conn_text = f"⚪ Offline ({wa_status.get('error', 'Gateway tidak aktif')})"

    grouped = await repository.list_all_grouped()
    total_cats = len(grouped)
    total_items = sum(cat.item_count for cat, _items in grouped)

    lines = [
        "📊 *STATUS SISTEM LINK CURATOR*",
        f"• WhatsApp Gateway: {conn_text}",
        f"• Metode Auth: `{settings.whatsapp.auth_method.upper()}`",
        f"• Model LLM: `{settings.llm.model}` (Provider: {settings.llm.provider})",
        f"• Database: `{total_cats} kategori, {total_items} item`",
        f"• Whitelist: `{len(settings.whitelist.phone_numbers)} nomor terdaftar`",
        f"• Environment: `{settings.app.env}`",
    ]
    return "\n".join(lines)


@router.register(
    name="list",
    description="Menampilkan daftar kategori & item bernomor (atau filter 1 kategori)",
    usage="/list [kategori]",
    module="link_curator",
    aliases=["daftar"],
)
async def cmd_list(ctx: CommandContext) -> str:
    query = (ctx.text or "").strip()
    if query:
        result = await repository.list_by_category(query)
        if not result:
            return f"📂 Kategori `{query}` tidak ditemukan. Ketik `/list` untuk melihat semua kategori."
        category, items = result
        return WhatsAppReplyRenderer.format_single_category(category, items)

    grouped = await repository.list_all_grouped()
    return WhatsAppReplyRenderer.format_category_tree(grouped)


@router.register(
    name="tema",
    description="Melihat seluruh item dalam satu kategori",
    usage="/tema <nama_atau_nomor>",
    module="link_curator",
)
async def cmd_tema(ctx: CommandContext) -> str:
    query = (ctx.text or "").strip()
    if not query:
        return "⚠️ Contoh penggunaan: `/tema AI` atau `/tema 1`."
    result = await repository.list_by_category(query)
    if not result:
        return f"📂 Kategori `{query}` tidak ditemukan. Ketik `/list` untuk melihat semua kategori."
    category, items = result
    return WhatsAppReplyRenderer.format_single_category(category, items)


@router.register(
    name="item",
    description="Melihat detail lengkap item berdasarkan nomor (contoh: 1.2)",
    usage="/item <cat.num>",
    module="link_curator",
)
async def cmd_item(ctx: CommandContext) -> str:
    index_arg = (ctx.text or "").strip()
    if not index_arg:
        return "⚠️ Contoh penggunaan: `/item 1.2`."
    record = await repository.get_by_index(index_arg)
    if not record:
        return f"📄 Item `{index_arg}` tidak ditemukan. Ketik `/list` untuk memeriksa nomor yang tersedia."
    return WhatsAppReplyRenderer.format_item_detail(record)


@router.register(
    name="search",
    description="Mencari catatan/link berdasarkan kata kunci",
    usage="/search <kata_kunci>",
    module="link_curator",
    aliases=["cari"],
)
async def cmd_search(ctx: CommandContext) -> str:
    keyword = (ctx.text or "").strip()
    if not keyword:
        return "⚠️ Contoh penggunaan: `/search llm` atau `/cari nmap`."
    results = await repository.search(keyword)
    return WhatsAppReplyRenderer.format_search_results(keyword, results)


@router.register(
    name="rekap",
    description="Melihat rekap jumlah link tersimpan per kategori",
    usage="/rekap [hari]",
    module="link_curator",
)
async def cmd_rekap(ctx: CommandContext) -> str:
    raw = (ctx.text or "").strip()
    days = 7
    if raw:
        if not raw.isdigit() or int(raw) < 1:
            return "⚠️ Contoh penggunaan: `/rekap` (7 hari) atau `/rekap 30`."
        days = int(raw)
    total, entries = await repository.recap_by_days(days)
    return WhatsAppReplyRenderer.format_recap(days, total, entries)


@router.register(
    name="pindah",
    description="Memindahkan item ke tema lain dengan nomor baru otomatis",
    usage="/pindah <nomor> <tema_tujuan>",
    module="link_curator",
)
async def cmd_pindah(ctx: CommandContext) -> str:
    raw = (ctx.text or "").strip()
    parts = raw.split(None, 1)
    if len(parts) < 2 or not parse_item_index(parts[0]) or not parts[1].strip():
        return "⚠️ Contoh penggunaan: `/pindah 1.2 AI Engineering`."
    old_index, target_theme = parts[0], parts[1].strip()
    result = await repository.move_item(old_index, target_theme)
    if not result:
        return f"📄 Item `{old_index}` tidak ditemukan. Ketik `/list` untuk memeriksa nomor yang tersedia."
    old_record, new_record = result
    return WhatsAppReplyRenderer.format_moved(old_record, new_record)


@router.register(
    name="hapus",
    description="Menghapus item berdasarkan nomor indeks",
    usage="/hapus <nomor>",
    module="link_curator",
)
async def cmd_hapus(ctx: CommandContext) -> str:
    raw = (ctx.text or "").strip()
    if not raw or not parse_item_index(raw):
        return "⚠️ Contoh penggunaan: `/hapus 1.2`."
    deleted = await repository.delete_by_index(raw)
    if not deleted:
        return f"📄 Item `{raw}` tidak ditemukan. Ketik `/list` untuk memeriksa nomor yang tersedia."
    return WhatsAppReplyRenderer.format_deleted(deleted)


@router.register("nilai", "Memberi rating & evaluasi pada item", "/nilai <nomor> <1-5> [catatan]", "link_curator")
async def cmd_nilai(ctx: CommandContext) -> str:
    return "⭐ Fitur `/nilai` umpan balik sedang dipersiapkan di Fase berikutnya."


@router.register("ya", "Menyetujui usulan pengelompokan tema", "/ya", "link_curator")
async def cmd_ya(ctx: CommandContext) -> str:
    return "✅ Fitur konfirmasi antrean `/ya` sedang dipersiapkan di Fase berikutnya."


@router.register("tidak", "Menolak usulan pengelompokan tema", "/tidak", "link_curator")
async def cmd_tidak(ctx: CommandContext) -> str:
    return "❌ Fitur konfirmasi antrean `/tidak` sedang dipersiapkan di Fase berikutnya."


@router.register("impor", "Impor riwayat chat WhatsApp export (.txt)", "/impor", "link_curator")
async def cmd_impor(ctx: CommandContext) -> str:
    return "📥 Fitur `/impor` backlog chat export sedang dipersiapkan di Fase berikutnya."
