from typing import Any, Dict, Optional, Tuple
from adapters.llm.base import LLMProvider
from adapters.llm.gemini import GeminiProvider
from core.logger import get_logger
from fetchers.chain import FetcherChain
from fetchers.normalizer import URLNormalizer
from modules.link_curator.prompts import SYSTEM_ANALYSIS_INSTRUCTION, build_curation_prompt
from modules.knowledge.service import KnowledgeService
from modules.link_curator.repository import LinkCuratorRepository
from modules.link_curator.schemas import CuratedItemAnalysis
from modules.reminders.service import ReminderService, has_reminder_keyword
from renderers.whatsapp_reply import WhatsAppReplyRenderer

logger = get_logger("link_curator_service")


class LinkCuratorService:
    """Core domain service for Link Curator / WhatsApp Second Brain."""

    def __init__(
        self,
        llm: Optional[LLMProvider] = None,
        chain: Optional[FetcherChain] = None,
        repository: Optional[LinkCuratorRepository] = None,
        reminder_service: Optional[ReminderService] = None,
        knowledge_service: Optional[KnowledgeService] = None,
    ) -> None:
        self.llm = llm or GeminiProvider()
        self.fetcher_chain = chain or FetcherChain()
        self.repository = repository or LinkCuratorRepository()
        self.reminder_service = reminder_service or ReminderService(llm=self.llm)
        self.knowledge_service = knowledge_service or KnowledgeService(
            settings_repo=self.reminder_service.repository,
            llm=self.llm,
        )

    async def process_incoming_text(
        self,
        text: str,
        wa_preview: Optional[Dict[str, Any]] = None,
        target_jid: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Process an incoming message.

        Returns:
            (has_curated_link: bool, reply_message: str)
        """
        urls = URLNormalizer.extract_urls(text)
        if not urls:
            # Natural-language reminder detection (Jarvis Mode)
            if target_jid and has_reminder_keyword(text):
                handled, rem_reply = await self.reminder_service.create_from_text(
                    text=text, target_jid=target_jid
                )
                if handled and rem_reply:
                    return False, rem_reply

            # Auto-route to per-semester local knowledge base if user mentions a subject name
            try:
                active_sem = await self.knowledge_service.settings_repo.get_active_semester()
                explicit_sem = self.knowledge_service._detect_explicit_semester(text)
                lookup_sem = explicit_sem or active_sem
                if self.knowledge_service.detect_subject_in_text(text, lookup_sem):
                    logger.info(f"Auto-routing message to knowledge base ({lookup_sem})")
                    kb_reply = await self.knowledge_service.answer_question(text)
                    return False, kb_reply
            except Exception as e:
                logger.warning(f"Knowledge auto-route skipped ({type(e).__name__}): {e}")

            logger.info("No URLs found in message; treating as free conversation/question.")
            try:
                system_prompt = (
                    "Kamu adalah asisten Link Curator pribadi yang ramah, santai, dan kritis dalam Bahasa Indonesia. "
                    "Jawab pertanyaan pengguna secara ringkas, to the point, dan informatif."
                )
                answer = await self.llm.generate_text(text, system_instruction=system_prompt)
                return False, answer
            except Exception as e:
                logger.error(f"Error handling free-form text with LLM: {e}")
                return (
                    False,
                    "Halo! Aku Link Curator. Kirimkan tautan web, artikel, atau ketik `/bantuan` untuk melihat daftar perintah yang tersedia.",
                )

        target_url = urls[0]
        norm_url = URLNormalizer.normalize_url(target_url)
        logger.info(f"Processing URL: {norm_url}")

        # Early duplicate check (saves network fetch & LLM quota)
        existing = await self.repository.get_by_url(norm_url)
        if existing is not None:
            logger.info(f"URL already saved as [{existing.code}] {existing.title}")
            reply = WhatsAppReplyRenderer.format_analysis(
                analysis=existing.to_analysis(),
                item_number=existing.code,
                category_name=existing.category_name,
                is_duplicate=True,
                source_url=existing.url,
            )
            return True, reply

        # Execute fetcher chain (with optional WA preview fallback)
        fetch_result = await self.fetcher_chain.execute(target_url, wa_preview=wa_preview)
        if not fetch_result.is_usable:
            logger.warning(f"Could not extract usable content from {target_url} ({fetch_result.error_message})")
            msg = WhatsAppReplyRenderer.format_fetch_failed(
                url=target_url,
                platform=fetch_result.platform,
                reason=fetch_result.error_message,
            )
            return False, msg

        # Analyze using LLM
        logger.info(f"Sending extracted content ({len(fetch_result.text_content)} chars) to LLM...")
        try:
            prompt = build_curation_prompt(
                url=fetch_result.normalized_url,
                platform=fetch_result.platform,
                text_content=fetch_result.text_content,
            )
            analysis: CuratedItemAnalysis = await self.llm.generate_structured(
                prompt=prompt,
                schema=CuratedItemAnalysis,
                system_instruction=SYSTEM_ANALYSIS_INSTRUCTION,
            )

            # Cap confidence when analysis relied on sparse WhatsApp link preview metadata
            if fetch_result.metadata.get("low_confidence"):
                analysis.confidence = min(analysis.confidence, 0.55)
                note = "Catatan: Dianalisis dari metadata preview WhatsApp (konten asli dibatasi platform)."
                if note not in analysis.critical_notes:
                    analysis.critical_notes = f"{analysis.critical_notes} {note}".strip()

            record, created = await self.repository.save_analysis(
                url=fetch_result.normalized_url,
                analysis=analysis,
                platform=fetch_result.platform,
            )

            reply = WhatsAppReplyRenderer.format_analysis(
                analysis=record.to_analysis(),
                item_number=record.code,
                category_name=record.category_name,
                is_duplicate=not created,
                source_url=record.url,
            )
            return True, reply

        except Exception as e:
            logger.exception(f"Error during LLM curation analysis: {e}")
            return False, f"⚠️ Gagal menganalisis konten: {str(e)}"
