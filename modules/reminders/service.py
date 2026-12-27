import re
from datetime import datetime
from typing import Awaitable, Callable, List, Optional, Tuple
from adapters.llm.base import LLMProvider
from adapters.llm.gemini import GeminiProvider
from core.logger import get_logger
from modules.reminders.models import WIB_TZ, now_wib_naive
from modules.reminders.repository import (
    ReminderRecord,
    ReminderRepository,
    TaskRecord,
    TaskRepository,
)
from modules.reminders.schemas import ReminderIntent, TaskIntent

logger = get_logger("reminder_service")

REMINDER_KEYWORDS_REGEX = re.compile(
    r"\b(ingetin|ingatkan|reminder|jadwal|alarm|bangunin|pengingat)\b",
    re.IGNORECASE,
)

REMINDER_SYSTEM_INSTRUCTION = """
Kamu adalah parser jadwal & pengingat pribadi (zona waktu Asia/Jakarta / WIB).
Tugasmu membaca pesan bahasa Indonesia santai lalu mengekstrak intent pengingat dalam JSON terstruktur.
Aturan:
1. Jika pesan meminta diingatkan/dijadwalkan di waktu tertentu (contoh: "ingetin besok jam 07:30 ada kuliah", "2 jam lagi cek server", "tiap senin jam 9 rapat"), set `is_reminder = true`.
2. Konversikan seluruh waktu relatif berdasarkan waktu saat ini (WIB) yang diberikan.
3. Keluarkan `remind_at_iso` dalam format ISO-8601 lokal WIB: YYYY-MM-DDTHH:MM:SS (tanpa huruf Z atau offset).
4. Isi `recurrence` dengan salah satu: "none", "daily", atau "weekly".
5. Isi `profile` dengan: "kuliah" jika spesifik kelas/kampus/kuliah, "liburan" jika khusus hari libur, atau "all" untuk pengingat umum.
6. Jika pesan bukan permintaan pengingat, set `is_reminder = false`.
""".strip()

TASK_SYSTEM_INSTRUCTION = """
Kamu adalah parser daftar tugas & deadline mahasiswa (zona waktu Asia/Jakarta / WIB).
Ekstrak judul tugas yang rapi, deadline ISO-8601 lokal WIB (YYYY-MM-DDTHH:MM:SS, kosong jika tidak disebut),
dan priority ('low', 'medium', atau 'high').
""".strip()

REPLAN_SYSTEM_INSTRUCTION = """
Kamu adalah asisten perencana harian pribadi (Jarvis Mode) dalam Bahasa Indonesia.
Susun ulang time-blocking hari ini secara realistis berdasarkan kondisi terbaru pengguna, daftar jadwal aktif, dan daftar tugas yang belum selesai.
Sertakan blok istirahat/makan/ibadah yang masuk akal, urutkan dari jam saat ini ke malam, dan hindari jadwal yang terlalu padat/tidak realistis.
Format ringkas, mudah dibaca di WhatsApp (bullet jam seperti `• 12:30–13:30 — ...`).
""".strip()

DAY_NAMES_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def has_reminder_keyword(text: str) -> bool:
    return bool(text and REMINDER_KEYWORDS_REGEX.search(text))


def format_wib_human(dt: datetime) -> str:
    day_name = DAY_NAMES_ID[dt.weekday()]
    return f"{day_name}, {dt.strftime('%d-%m-%Y %H:%M')} WIB"


def parse_iso_wib(iso_str: str) -> Optional[datetime]:
    raw = (iso_str or "").strip()
    if not raw:
        return None
    try:
        cleaned = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            return dt.astimezone(WIB_TZ).replace(tzinfo=None)
        return dt
    except ValueError:
        return None


class ReminderService:
    """Service layer for parsing, storing, listing, replanning, and firing reminders & tasks."""

    def __init__(
        self,
        llm: Optional[LLMProvider] = None,
        repository: Optional[ReminderRepository] = None,
        task_repository: Optional[TaskRepository] = None,
    ) -> None:
        self.llm = llm or GeminiProvider()
        self.repository = repository or ReminderRepository()
        self.task_repository = task_repository or TaskRepository()

    async def parse_reminder_intent(
        self,
        text: str,
        now_wib: Optional[datetime] = None,
    ) -> ReminderIntent:
        current = now_wib or now_wib_naive()
        day_name = DAY_NAMES_ID[current.weekday()]
        prompt = (
            f"Waktu saat ini (WIB / Asia/Jakarta): {day_name}, {current.strftime('%Y-%m-%d %H:%M:%S')} WIB\n"
            f"Pesan pengguna:\n{text}\n\n"
            "Ekstrak intent pengingat sesuai JSON schema."
        )
        return await self.llm.generate_structured(
            prompt=prompt,
            schema=ReminderIntent,
            system_instruction=REMINDER_SYSTEM_INSTRUCTION,
        )

    async def parse_task_intent(
        self,
        text: str,
        now_wib: Optional[datetime] = None,
    ) -> TaskIntent:
        current = now_wib or now_wib_naive()
        day_name = DAY_NAMES_ID[current.weekday()]
        prompt = (
            f"Waktu saat ini (WIB / Asia/Jakarta): {day_name}, {current.strftime('%Y-%m-%d %H:%M:%S')} WIB\n"
            f"Input tugas:\n{text}\n\n"
            "Ekstrak judul, deadline (opsional), dan priority sesuai JSON schema."
        )
        return await self.llm.generate_structured(
            prompt=prompt,
            schema=TaskIntent,
            system_instruction=TASK_SYSTEM_INSTRUCTION,
        )

    async def create_from_text(
        self,
        text: str,
        target_jid: str,
        now_wib: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        current = now_wib or now_wib_naive()
        try:
            intent = await self.parse_reminder_intent(text, now_wib=current)
        except Exception as e:
            logger.error(f"Failed parsing reminder intent: {type(e).__name__}: {e}")
            return False, ""

        if not intent.is_reminder:
            return False, ""

        target_dt = parse_iso_wib(intent.remind_at_iso)
        if not target_dt:
            return (
                True,
                "⚠️ Aku menangkap permintaan pengingat, tapi waktunya belum jelas. "
                "Coba tulis seperti: `/ingetin besok jam 07:30 ada kuliah`.",
            )

        record = await self.repository.create(
            target_jid=target_jid,
            title=(intent.title or text).strip(),
            remind_at=target_dt,
            recurrence=intent.recurrence,
            profile=intent.profile,
        )

        rec_label = {
            "none": "Sekali",
            "daily": "Harian (daily)",
            "weekly": "Mingguan (weekly)",
        }.get(record.recurrence, "Sekali")

        reply = (
            "⏰ *PENGINGAT TERSIMPAN*\n\n"
            f"• *ID:* `#{record.id}`\n"
            f"• *Judul:* {record.title}\n"
            f"• *Jadwal:* {format_wib_human(record.remind_at)}\n"
            f"• *Profil:* `{record.profile}` | *Ulang:* {rec_label}\n\n"
            f"_Ketik `/jadwal` untuk lihat semua, atau `/batal {record.id}` untuk membatalkan._"
        )
        return True, reply

    async def create_task_from_text(
        self,
        text: str,
        target_jid: str,
        now_wib: Optional[datetime] = None,
    ) -> str:
        current = now_wib or now_wib_naive()
        try:
            intent = await self.parse_task_intent(text, now_wib=current)
            title = (intent.title or text).strip()
            deadline = parse_iso_wib(intent.deadline_iso)
            priority = intent.priority
        except Exception as e:
            logger.warning(f"Task LLM parse fallback ({type(e).__name__}): {e}")
            title = text.strip()
            deadline = None
            priority = "medium"

        record = await self.task_repository.create(
            target_jid=target_jid,
            title=title,
            deadline=deadline,
            priority=priority,
        )
        dl_text = format_wib_human(record.deadline) if record.deadline else "Tidak ditentukan"
        return (
            "📝 *TUGAS TERSIMPAN*\n\n"
            f"• *ID:* `#{record.id}`\n"
            f"• *Judul:* {record.title}\n"
            f"• *Deadline:* {dl_text}\n"
            f"• *Prioritas:* `{record.priority}`\n\n"
            f"_Ketik `/tugas` untuk daftar tugas, atau `/selesai {record.id}` jika sudah beres._"
        )

    @staticmethod
    def format_pending_list(items: List[ReminderRecord], active_mode: Optional[str] = None) -> str:
        mode_line = f" (mode: `{active_mode}`)" if active_mode else ""
        if not items:
            return (
                f"📅 *Belum ada jadwal pengingat aktif{mode_line}.*\n"
                "Coba kirim: `ingetin besok jam 07:30 ada kuliah` atau `/ingetin ...`"
            )

        lines = [f"📅 *JADWAL PENGINGAT AKTIF*{mode_line} ({len(items)})\n"]
        for r in items:
            tags = []
            if r.profile != "all":
                tags.append(r.profile)
            if r.recurrence != "none":
                tags.append(r.recurrence)
            tag_str = f" _[{', '.join(tags)}]_" if tags else ""
            lines.append(f"• `#{r.id}` *{r.title}*{tag_str}")
            lines.append(f"  🕒 {format_wib_human(r.remind_at)}")
        lines.append("\n_Ketik `/batal <id>` untuk membatalkan pengingat._")
        return "\n".join(lines)

    @staticmethod
    def format_tasks_list(tasks: List[TaskRecord]) -> str:
        if not tasks:
            return (
                "✅ *Tidak ada tugas aktif (`todo`).*\n"
                "Tambah tugas baru dengan: `/tugas <judul + deadline>`."
            )

        lines = [f"📋 *DAFTAR TUGAS AKTIF* ({len(tasks)})\n"]
        prio_icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}
        for t in tasks:
            icon = prio_icon.get(t.priority, "🟡")
            dl = format_wib_human(t.deadline) if t.deadline else "Tanpa deadline"
            lines.append(f"• `#{t.id}` {icon} *{t.title}*")
            lines.append(f"  ⏳ {dl}")
        lines.append("\n_Ketik `/selesai <id>` untuk menandai tugas selesai._")
        return "\n".join(lines)

    async def replan_today(
        self,
        condition_text: str,
        target_jid: str,
        now_wib: Optional[datetime] = None,
    ) -> str:
        """Build a dynamic daily time-blocked plan without altering recurring templates."""
        current = now_wib or now_wib_naive()
        active_mode = await self.repository.get_active_mode()
        today_reminders = await self.repository.list_for_day(
            day_wib=current,
            active_mode=active_mode,
            target_jid=target_jid,
        )
        todo_tasks = await self.task_repository.list_todo(target_jid=target_jid)

        rem_lines = [
            f"- {r.remind_at.strftime('%H:%M')} WIB: {r.title} (profile={r.profile})"
            for r in today_reminders
        ] or ["- (Tidak ada jadwal pengingat tersimpan hari ini)"]

        task_lines = [
            f"- [{t.priority}] {t.title} (deadline: {format_wib_human(t.deadline) if t.deadline else 'fleksibel'})"
            for t in todo_tasks
        ] or ["- (Tidak ada tugas todo)"]

        prompt = (
            f"Waktu sekarang: {format_wib_human(current)}\n"
            f"Mode aktif: {active_mode}\n"
            f"Kondisi hari ini dari pengguna: {condition_text}\n\n"
            "Jadwal aktif hari ini:\n" + "\n".join(rem_lines) + "\n\n"
            "Tugas belum selesai (todo):\n" + "\n".join(task_lines) + "\n\n"
            "Susun ulang rencana harian yang realistis mulai dari jam sekarang beserta jam istirahat."
        )
        plan = await self.llm.generate_text(prompt, system_instruction=REPLAN_SYSTEM_INSTRUCTION)
        return (
            f"🧭 *RENCANA HARIAN DINAMIS* (mode: `{active_mode}`)\n"
            f"_Kondisi: {condition_text}_\n\n"
            f"{plan.strip()}\n\n"
            "_Catatan: Template jadwal berulang di database tidak diubah._"
        )

    async def process_due_reminders(
        self,
        send_message_fn: Callable[[str, str], Awaitable[bool]],
        now_wib: Optional[datetime] = None,
    ) -> int:
        """Send pending reminders whose remind_at <= now_wib and match active_mode."""
        current = now_wib or now_wib_naive()
        active_mode = await self.repository.get_active_mode()
        due_items = await self.repository.get_due(now_wib=current, active_mode=active_mode)
        sent_count = 0

        for item in due_items:
            rec_note = "" if item.recurrence == "none" else f"\n🔁 _Pengingat berulang ({item.recurrence})_"
            msg = (
                "⏰ *PENGINGAT*\n\n"
                f"*{item.title}*\n"
                f"🕒 {format_wib_human(item.remind_at)}"
                f"{rec_note}"
            )
            try:
                ok = await send_message_fn(item.target_jid, msg)
                if ok is not False:
                    await self.repository.mark_sent_or_advance(item.id, now_wib=current)
                    sent_count += 1
                    logger.info(f"Proactive reminder #{item.id} sent (mode={active_mode}, profile={item.profile})")
                else:
                    logger.warning(f"Failed delivering reminder #{item.id}; will retry next tick.")
            except Exception as e:
                logger.warning(f"Error delivering reminder #{item.id}: {type(e).__name__}: {e}")

        return sent_count
