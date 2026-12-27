from core.router import CommandContext, router
from modules.knowledge.service import KnowledgeService
from modules.reminders.repository import ReminderRepository

settings_repo = ReminderRepository()
knowledge_service = KnowledgeService(settings_repo=settings_repo)


@router.register(
    name="semester",
    description="Cek atau ganti semester aktif basis pengetahuan lokal",
    usage="/semester [sem1|sem2]",
    module="knowledge",
)
async def cmd_semester(ctx: CommandContext) -> str:
    arg = (ctx.text or "").strip().lower()
    if not arg:
        current = await settings_repo.get_active_semester()
        available = knowledge_service.list_semesters()
        avail_str = ", ".join(available) if available else "sem1"
        return (
            f"🎓 Semester aktif: *`{current}`*\n"
            f"Folder tersedia: `{avail_str}`\n"
            "_Ubah dengan `/semester sem1` atau `/semester sem2`._"
        )

    try:
        updated = await settings_repo.set_active_semester(arg)
    except ValueError as e:
        return f"⚠️ {e}"

    subjects = knowledge_service.list_subjects(updated)
    count_info = f"{len(subjects)} file matkul" if subjects else "belum ada file .md"
    return f"✅ Semester aktif diubah ke *`{updated}`* ({count_info})."


@router.register(
    name="matkul",
    description="Menampilkan daftar file catatan .md di semester aktif",
    usage="/matkul",
    module="knowledge",
)
async def cmd_matkul(ctx: CommandContext) -> str:
    active_sem = await settings_repo.get_active_semester()
    subjects = knowledge_service.list_subjects(active_sem)
    if not subjects:
        return (
            f"📂 Belum ada catatan `.md` di `data/knowledge/{active_sem}/`.\n"
            "_Tambahkan file `.md` ke folder tersebut atau pindah semester lewat `/semester sem1`._"
        )
    lines = [f"📚 *ARSIP MATKUL — `{active_sem}`* ({len(subjects)} file)\n"]
    for idx, slug in enumerate(subjects, start=1):
        lines.append(f"  {idx}.) `{slug}.md`")
    lines.append("\n_Tanya materi dengan `/tanya <pertanyaan>`, contoh: `/tanya daspro break`._")
    return "\n".join(lines)


@router.register(
    name="tanya",
    description="Tanya materi kuliah dari arsip lokal .md (hemat token)",
    usage="/tanya <pertanyaan>",
    module="knowledge",
)
async def cmd_tanya(ctx: CommandContext) -> str:
    question = (ctx.text or "").strip()
    if not question:
        return "⚠️ Contoh penggunaan: `/tanya fisika hukum ohm` atau `/tanya sem1 k3l apd`."
    return await knowledge_service.answer_question(question)
