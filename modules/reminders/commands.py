from core.router import CommandContext, router
from modules.reminders.repository import ReminderRepository, TaskRepository, VALID_MODES
from modules.reminders.service import ReminderService

repository = ReminderRepository()
task_repository = TaskRepository()
reminder_service = ReminderService(repository=repository, task_repository=task_repository)


def _target_jid(ctx: CommandContext) -> str:
    return ctx.sender if ctx.is_group else (ctx.jid or ctx.sender)


@router.register(
    name="mode",
    description="Cek atau ubah mode jadwal aktif (liburan / kuliah)",
    usage="/mode [liburan|kuliah]",
    module="reminders",
)
async def cmd_mode(ctx: CommandContext) -> str:
    arg = (ctx.text or "").strip().lower()
    if not arg:
        current = await repository.get_active_mode()
        return (
            f"🎛️ Mode jadwal aktif saat ini: *`{current}`*\n"
            "_Ubah dengan `/mode liburan` atau `/mode kuliah`._"
        )
    if arg not in VALID_MODES:
        return "⚠️ Mode tidak dikenal. Gunakan `/mode liburan` atau `/mode kuliah`."
    updated = await repository.set_active_mode(arg)
    return (
        f"✅ Mode jadwal diubah menjadi *`{updated}`*.\n"
        f"_Scheduler hanya memicu pengingat profil `all` dan `{updated}`._"
    )


@router.register(
    name="ingetin",
    description="Membuat pengingat jadwal otomatis (bahasa alami WIB)",
    usage="/ingetin <kalimat jadwal>",
    module="reminders",
    aliases=["ingatkan", "remind"],
)
async def cmd_ingetin(ctx: CommandContext) -> str:
    raw = (ctx.text or "").strip()
    if not raw:
        return "⚠️ Contoh penggunaan: `/ingetin besok jam 07:30 ada kuliah`."

    handled, reply = await reminder_service.create_from_text(raw, target_jid=_target_jid(ctx))
    if handled:
        return reply
    return (
        "⚠️ Aku belum bisa mengenali jadwal dari pesan itu.\n"
        "Coba tulis lebih spesifik, contoh: `/ingetin besok jam 08:00 kumpul tugas`."
    )


@router.register(
    name="jadwal",
    description="Menampilkan daftar pengingat aktif sesuai mode saat ini",
    usage="/jadwal",
    module="reminders",
    aliases=["reminders"],
)
async def cmd_jadwal(ctx: CommandContext) -> str:
    active_mode = await repository.get_active_mode()
    items = await repository.list_pending(target_jid=_target_jid(ctx), active_mode=active_mode)
    return ReminderService.format_pending_list(items, active_mode=active_mode)


@router.register(
    name="batal",
    description="Membatalkan pengingat berdasarkan ID",
    usage="/batal <id>",
    module="reminders",
)
async def cmd_batal(ctx: CommandContext) -> str:
    arg = (ctx.text or "").strip().lstrip("#")
    if not arg.isdigit():
        return "⚠️ Contoh penggunaan: `/batal 1` (cek ID di `/jadwal`)."

    cancelled = await repository.cancel(int(arg), target_jid=_target_jid(ctx))
    if not cancelled:
        return f"📄 Pengingat `#{arg}` tidak ditemukan. Cek daftar aktif dengan `/jadwal`."
    return f"🗑️ Pengingat `#{cancelled.id}` (*{cancelled.title}*) berhasil dibatalkan."


@router.register(
    name="tugas",
    description="Lihat daftar tugas todo atau tambah tugas baru dengan deadline",
    usage="/tugas [judul + deadline]",
    module="reminders",
    aliases=["task", "tasks"],
)
async def cmd_tugas(ctx: CommandContext) -> str:
    raw = (ctx.text or "").strip()
    target = _target_jid(ctx)
    if not raw:
        items = await task_repository.list_todo(target_jid=target)
        return ReminderService.format_tasks_list(items)
    return await reminder_service.create_task_from_text(raw, target_jid=target)


@router.register(
    name="selesai",
    description="Menandai tugas sebagai selesai (done) berdasarkan ID",
    usage="/selesai <id>",
    module="reminders",
    aliases=["done"],
)
async def cmd_selesai(ctx: CommandContext) -> str:
    arg = (ctx.text or "").strip().lstrip("#")
    if not arg.isdigit():
        return "⚠️ Contoh penggunaan: `/selesai 1` (cek ID di `/tugas`)."

    updated = await task_repository.mark_done(int(arg), target_jid=_target_jid(ctx))
    if not updated:
        return f"📄 Tugas `#{arg}` tidak ditemukan. Cek daftar aktif dengan `/tugas`."
    return f"✅ Tugas `#{updated.id}` (*{updated.title}*) ditandai *selesai*!"


@router.register(
    name="replan",
    description="Susun ulang jadwal harian dinamis tanpa merusak template berulang",
    usage="/replan <kondisi hari ini>",
    module="reminders",
)
async def cmd_replan(ctx: CommandContext) -> str:
    condition = (ctx.text or "").strip() or "Jadwal normal hari ini"
    return await reminder_service.replan_today(condition_text=condition, target_jid=_target_jid(ctx))
