from pydantic import BaseModel, Field


class ReminderIntent(BaseModel):
    """Structured LLM extraction for natural-language reminder requests."""

    is_reminder: bool = Field(
        description="True jika pesan meminta pengingat/jadwal di masa depan, False jika bukan"
    )
    title: str = Field(
        default="",
        description="Isi/judul pengingat yang ringkas dan jelas (contoh: 'Kuliah Basis Data')",
    )
    remind_at_iso: str = Field(
        default="",
        description="Waktu target dalam format ISO-8601 WIB lokal tanpa offset (contoh: '2026-12-28T07:30:00')",
    )
    recurrence: str = Field(
        default="none",
        description="Pola pengulangan: 'none', 'daily', atau 'weekly'",
    )
    profile: str = Field(
        default="all",
        description="Profil jadwal: 'kuliah' (khusus hari kuliah), 'liburan' (khusus liburan), atau 'all' (selalu aktif)",
    )


class TaskIntent(BaseModel):
    """Structured LLM extraction for natural-language task/deadline entries."""

    title: str = Field(description="Judul tugas yang ringkas dan jelas")
    deadline_iso: str = Field(
        default="",
        description="Deadline ISO-8601 lokal WIB (YYYY-MM-DDTHH:MM:SS) atau string kosong jika tidak disebutkan",
    )
    priority: str = Field(
        default="medium",
        description="Prioritas tugas: 'low', 'medium', atau 'high'",
    )
