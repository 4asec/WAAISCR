import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple
from adapters.llm.base import LLMProvider
from adapters.llm.gemini import GeminiProvider
from core.config import PROJECT_ROOT
from core.logger import get_logger
from modules.reminders.repository import ReminderRepository

logger = get_logger("knowledge_service")

DEFAULT_KNOWLEDGE_ROOT = PROJECT_ROOT / "data" / "knowledge"
MAX_CONTEXT_CHARS = 1200
MAX_CHUNKS = 2

_STOPWORDS = {
    "yang", "dan", "atau", "di", "ke", "dari", "untuk", "pada", "dengan", "ini", "itu",
    "apa", "bagaimana", "siapa", "kapan", "mana", "adalah", "tentang", "aja", "dong",
    "coba", "jelasin", "jelaskan", "tanya", "materi", "matkul", "kuliah", "saya", "aku",
    "kamu", "bisa", "ada", "di", "yg", "nya", "sih", "ya", "the", "and", "for", "with",
}

_SEMESTER_REGEX = re.compile(r"\b(sem[1-8]|semester\s*([1-8]))\b", re.IGNORECASE)


@dataclass(frozen=True)
class KnowledgeChunk:
    semester: str
    subject_slug: str
    heading: str
    text: str
    score: int


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-z0-9_]+", (text or "").lower())
    return [w for w in words if len(w) >= 2 and w not in _STOPWORDS]


def _split_markdown_sections(md_text: str) -> List[Tuple[str, str]]:
    """Split a markdown file by '##' headings into (heading, content) pairs."""
    lines = md_text.splitlines()
    sections: List[Tuple[str, str]] = []
    cur_heading = "Ringkasan"
    cur_lines: List[str] = []

    for line in lines:
        if line.startswith("## "):
            body = "\n".join(cur_lines).strip()
            if body:
                sections.append((cur_heading, body))
            cur_heading = line[3:].strip()
            cur_lines = []
        else:
            cur_lines.append(line)

    tail = "\n".join(cur_lines).strip()
    if tail:
        sections.append((cur_heading, tail))
    return sections


def _subject_aliases(slug: str) -> List[str]:
    clean = slug.lower()
    aliases = {clean, clean.replace("_", " ")}
    if clean == "bahasa_inggris_1":
        aliases.update({"bahasa inggris", "inggris", "bing", "english"})
    elif clean == "matdas":
        aliases.update({"matematika dasar", "matematika diskrit", "matdisk"})
    elif clean == "daspro":
        aliases.update({"dasar pemrograman"})
    elif clean == "kti":
        aliases.update({"konsep teknologi informasi"})
    elif clean == "ctps":
        aliases.update({"hydrogrid", "pkm-gft", "critical thinking"})
    elif clean == "k3l":
        aliases.update({"triagek3", "keselamatan kerja"})
    return sorted(aliases, key=len, reverse=True)


class KnowledgeService:
    """Lightweight token-saving RAG over per-semester local Markdown files."""

    def __init__(
        self,
        knowledge_root: Optional[Path] = None,
        settings_repo: Optional[ReminderRepository] = None,
        llm: Optional[LLMProvider] = None,
    ) -> None:
        self.knowledge_root = knowledge_root or DEFAULT_KNOWLEDGE_ROOT
        self.settings_repo = settings_repo or ReminderRepository()
        self.llm = llm or GeminiProvider()

    def list_semesters(self) -> List[str]:
        if not self.knowledge_root.exists():
            return []
        return sorted(
            p.name for p in self.knowledge_root.iterdir() if p.is_dir() and not p.name.startswith(".")
        )

    def list_subjects(self, semester: str) -> List[str]:
        sem_dir = self.knowledge_root / semester.strip().lower()
        if not sem_dir.exists() or not sem_dir.is_dir():
            return []
        return sorted(p.stem for p in sem_dir.glob("*.md") if p.is_file())

    def _detect_explicit_semester(self, query: str) -> Optional[str]:
        m = _SEMESTER_REGEX.search(query or "")
        if not m:
            return None
        if m.group(2):
            return f"sem{m.group(2)}"
        return m.group(1).lower()

    def detect_subject_in_text(self, text: str, semester: str) -> Optional[str]:
        """Return matching subject slug if user text explicitly mentions one."""
        low = (text or "").lower()
        for slug in self.list_subjects(semester):
            for alias in _subject_aliases(slug):
                if re.search(rf"\b{re.escape(alias)}\b", low):
                    return slug
        return None

    def retrieve_relevant_chunks(
        self,
        query: str,
        active_semester: str,
        max_chunks: int = MAX_CHUNKS,
        max_chars: int = MAX_CONTEXT_CHARS,
    ) -> List[KnowledgeChunk]:
        """Score '##' sections via lightweight keywords and return <= 2 compact excerpts."""
        explicit_sem = self._detect_explicit_semester(query)
        target_sem = explicit_sem or active_semester.strip().lower()

        sem_dir = self.knowledge_root / target_sem
        if not sem_dir.exists():
            return []

        query_tokens = set(_tokenize(query))
        low_query = (query or "").lower()
        scored: List[KnowledgeChunk] = []

        for md_path in sorted(sem_dir.glob("*.md")):
            slug = md_path.stem
            aliases = _subject_aliases(slug)
            subject_boost = 0
            for alias in aliases:
                if re.search(rf"\b{re.escape(alias)}\b", low_query):
                    subject_boost = 6
                    break

            try:
                content = md_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            for heading, body in _split_markdown_sections(content):
                heading_tokens = set(_tokenize(heading))
                body_tokens = _tokenize(body)
                body_token_set = set(body_tokens)

                score = subject_boost
                score += len(query_tokens & heading_tokens) * 3
                score += len(query_tokens & body_token_set) * 2
                # Slight bonus for 'Konsep Kunci' when subject matches
                if subject_boost > 0 and "konsep kunci" in heading.lower():
                    score += 2

                if score > 0:
                    scored.append(
                        KnowledgeChunk(
                            semester=target_sem,
                            subject_slug=slug,
                            heading=heading,
                            text=body.strip(),
                            score=score,
                        )
                    )

        scored.sort(key=lambda c: c.score, reverse=True)
        selected: List[KnowledgeChunk] = []
        used_chars = 0

        for chunk in scored:
            if len(selected) >= max_chunks:
                break
            remaining = max_chars - used_chars
            if remaining <= 80:
                break
            header_line = f"[{chunk.semester}/{chunk.subject_slug}.md — {chunk.heading}]\n"
            available_body = max(0, remaining - len(header_line))
            body_text = chunk.text[:available_body]
            if len(chunk.text) > available_body and available_body > 3:
                body_text = body_text[: available_body - 3].rstrip() + "..."
            selected.append(
                KnowledgeChunk(
                    semester=chunk.semester,
                    subject_slug=chunk.subject_slug,
                    heading=chunk.heading,
                    text=body_text,
                    score=chunk.score,
                )
            )
            used_chars += len(header_line) + len(body_text)

        return selected

    def build_compact_context(self, chunks: List[KnowledgeChunk]) -> str:
        if not chunks:
            return ""
        parts = [
            f"[{c.semester}/{c.subject_slug}.md — {c.heading}]\n{c.text}"
            for c in chunks
        ]
        return "\n\n".join(parts)[:MAX_CONTEXT_CHARS]

    async def answer_question(self, question: str) -> str:
        active_sem = await self.settings_repo.get_active_semester()
        chunks = self.retrieve_relevant_chunks(question, active_semester=active_sem)

        if not chunks:
            subjects = self.list_subjects(active_sem)
            hint = ", ".join(subjects) if subjects else "(kosong)"
            return (
                f"📚 Belum ketemu potongan yang cocok di arsip `{active_sem}`.\n"
                f"Matkul tersedia: `{hint}`.\n"
                "_Tip: sebutkan nama matkul, misal `/tanya fisika hukum ohm` atau `/tanya sem1 daspro array`._"
            )

        context = self.build_compact_context(chunks)
        sources = ", ".join(dict.fromkeys(f"{c.semester}/{c.subject_slug}.md" for c in chunks))
        system_prompt = (
            "Kamu adalah tutor kuliah pribadi dalam Bahasa Indonesia yang ringkas, lugas, dan akurat. "
            "Jawab pertanyaan mahasiswa berdasarkan KONTEKS ARSIP yang diberikan. "
            "Jangan mengarang fakta di luar konteks; jika ada hal yang tidak tertulis, sebutkan singkat."
        )
        prompt = (
            f"KONTEKS ARSIP LOKAL:\n{context}\n\n"
            f"PERTANYAAN:\n{question}\n\n"
            "Jawab ringkas dan mudah dipahami."
        )
        try:
            answer = await self.llm.generate_text(prompt, system_instruction=system_prompt)
            return f"📖 *Sumber:* `{sources}`\n\n{answer.strip()}"
        except Exception as e:
            logger.error(f"Knowledge LLM error: {type(e).__name__}: {e}")
            return f"⚠️ Gagal menjawab dengan AI ({type(e).__name__}). Berikut kutipan relevan:\n\n{context}"
