import asyncio
import html
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from bs4 import BeautifulSoup
import httpx
import instaloader
from fetchers.base import BaseFetcher, FetchResult
from fetchers.normalizer import URLNormalizer
from core.config import PROJECT_ROOT
from core.logger import get_logger

logger = get_logger("social_media_fetcher")

# Regex patterns for shortcodes and IDs (supports /p/, /reel/, /reels/, /tv/)
INSTA_SHORTCODE_REGEX = re.compile(r'/(?:p|reels?|tv)/([A-Za-z0-9_-]+)', re.IGNORECASE)
TWITTER_STATUS_REGEX = re.compile(r'/status/(\d+)', re.IGNORECASE)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,id;q=0.8",
}


def parse_instagram_embed_html(page_html: str) -> Tuple[str, str]:
    """Extract (caption, author) from Instagram /embed/captioned/ HTML without login."""
    if not page_html:
        return "", ""

    soup = BeautifulSoup(page_html, "html.parser")
    author = ""
    caption = ""

    # 1. Try explicit username header in embed card
    user_el = soup.select_one(".UsernameText, a.Username")
    if user_el:
        author = user_el.get_text(" ", strip=True)

    # 2. Try .Caption container (remove username prefix and "View all comments" noise)
    cap_el = soup.select_one(".Caption")
    if cap_el:
        cap_clone = BeautifulSoup(str(cap_el), "html.parser")
        for noise in cap_clone.select(".CaptionComments, .CaptionUsername"):
            if not author and "CaptionUsername" in (noise.get("class") or []):
                author = noise.get_text(" ", strip=True)
            noise.decompose()
        caption = cap_clone.get_text(" ", strip=True)

    # 3. Try escaped JSON payload caption inside inline scripts
    if len(caption) < 10:
        cap_match = re.search(r'\\?"caption\\?":\s*\{\s*\\?"text\\?":\s*\\?"(.*?)\\?"', page_html)
        if cap_match:
            raw_cap = cap_match.group(1)
            try:
                decoded = raw_cap.encode("utf-8").decode("unicode_escape", errors="ignore")
            except Exception:
                decoded = raw_cap
            decoded = html.unescape(decoded).strip()
            if len(decoded) > len(caption):
                caption = decoded

    # 4. Fallback to embed og:description / meta description if present
    if len(caption) < 10:
        meta = soup.find("meta", attrs={"property": "og:description"}) or soup.find(
            "meta", attrs={"name": "description"}
        )
        if meta and meta.get("content"):
            content = html.unescape(str(meta["content"])).strip()
            if len(content) > len(caption):
                caption = content

    # Ignore generic login wall boilerplate
    low = caption.lower()
    if any(marker in low for marker in ("log in to see photos", "create an account or log in", "sign up for instagram")):
        caption = ""

    return caption.strip(), author.strip()


_WA_PREVIEW_BOILERPLATE = (
    "log in to see photos",
    "create an account or log in",
    "sign up for instagram",
    "page not found",
    "sorry, this page isn't available",
)


def build_wa_preview_result(
    url: str,
    norm_url: str,
    url_hash: str,
    platform: str,
    wa_preview: Optional[Dict[str, Any]],
) -> Optional[FetchResult]:
    """Build a low-confidence FetchResult from WhatsApp link preview metadata."""
    if not isinstance(wa_preview, dict):
        return None
    title = str(wa_preview.get("title") or "").strip()
    desc = str(wa_preview.get("description") or "").strip()
    canonical = str(wa_preview.get("canonicalUrl") or "").strip()

    raw_text = f"{title} {desc}".strip()
    if len(raw_text) < 15:
        return None

    low_raw = raw_text.lower()
    if any(marker in low_raw for marker in _WA_PREVIEW_BOILERPLATE):
        return None

    combined_parts = []
    if title:
        combined_parts.append(f"Judul Preview: {title}")
    if desc:
        combined_parts.append(f"Deskripsi Preview: {desc}")
    if canonical:
        combined_parts.append(f"Canonical URL: {canonical}")

    combined_text = "\n".join(combined_parts).strip()

    return FetchResult(
        url=url,
        normalized_url=norm_url,
        url_hash=url_hash,
        platform=platform,
        title=title or f"{platform.title()} Preview",
        text_content=combined_text,
        status="success",
        metadata={"source": "wa_preview", "low_confidence": True, "wa_preview": wa_preview},
    )


class SocialMediaFetcher(BaseFetcher):
    """Specialized fetcher for Social Media platforms: Instagram, TikTok, Twitter/X, YouTube."""

    def __init__(self, timeout: float = 15.0, cookies_path: Optional[Path] = None) -> None:
        self.timeout = timeout
        self.cookies_path = cookies_path or (PROJECT_ROOT / "cookies.txt")
        self._insta = instaloader.Instaloader(
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            save_metadata=False,
            quiet=True
        )

    def can_handle(self, url: str, platform: str) -> bool:
        return platform in ("instagram", "tiktok", "x", "youtube")

    def _instaloader_sync(self, shortcode: str) -> Tuple[str, str, int]:
        post = instaloader.Post.from_shortcode(self._insta.context, shortcode)
        caption = (post.caption or "").strip()
        author = post.owner_username or "Instagram User"
        likes = int(getattr(post, "likes", 0) or 0)
        return caption, author, likes

    def _run_ytdlp_sync(self, cmd: list, timeout_s: float) -> subprocess.CompletedProcess:
        return subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )

    async def _fetch_instagram_ytdlp(self, norm_url: str) -> Optional[Tuple[str, str, str, Dict[str, Any]]]:
        """Try extracting Instagram metadata using yt-dlp --dump-json --skip-download.

        Uses subprocess.run inside asyncio.to_thread so it works reliably on Windows
        even when Uvicorn runs on SelectorEventLoop (where create_subprocess_exec
        raises NotImplementedError with an empty message).
        """
        has_cookies = bool(self.cookies_path and self.cookies_path.exists())
        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            "--ignore-no-formats-error",
            "--ignore-errors",
        ]
        if has_cookies:
            cmd.extend(["--cookies", str(self.cookies_path)])
        cmd.append(norm_url)

        logger.info(f"Attempting Instagram extraction via yt-dlp (cookies={has_cookies}) for {norm_url}")
        try:
            proc = await asyncio.to_thread(self._run_ytdlp_sync, cmd, min(self.timeout, 20.0))
            raw_out = (proc.stdout or b"").decode("utf-8-sig", errors="ignore").strip()
            raw_lines = [ln.strip() for ln in raw_out.splitlines() if ln.strip().startswith("{")]

            if not raw_lines:
                err_lines = (proc.stderr or b"").decode("utf-8", errors="ignore").strip().splitlines()
                reason = err_lines[-1][:220] if err_lines else f"exit_code={proc.returncode}, empty stdout"
                logger.warning(f"yt-dlp Instagram failed for {norm_url}: {reason}")
                return None

            # Pick the first JSON entry with usable description/title (handles multi-slide carousels)
            chosen = None
            for ln in raw_lines:
                try:
                    parsed = json.loads(ln)
                    if (parsed.get("description") or "").strip() or (parsed.get("title") or "").strip():
                        chosen = parsed
                        break
                except ValueError:
                    continue

            if not chosen:
                logger.warning(f"yt-dlp Instagram returned JSON without title/description for {norm_url}")
                return None

            description = (chosen.get("description") or "").strip()
            title = (chosen.get("title") or "").strip()
            author = (chosen.get("uploader") or chosen.get("channel") or "Instagram User").strip()
            content = description or title
            logger.info(f"yt-dlp succeeded for {norm_url} ({len(content)} chars)")
            return title, author, content, {"source": "yt_dlp", "extractor": chosen.get("extractor_key", "")}
        except subprocess.TimeoutExpired:
            logger.warning(f"yt-dlp Instagram timed out for {norm_url}")
            return None
        except Exception as e:
            logger.warning(f"yt-dlp Instagram exception for {norm_url}: {type(e).__name__}: {repr(e)}")
            return None

    async def _fetch_instagram(
        self,
        url: str,
        norm_url: str,
        url_hash: str,
        wa_preview: Optional[Dict[str, Any]] = None,
    ) -> Optional[FetchResult]:
        """Multi-layer Instagram extractor: embed -> yt-dlp -> instaloader -> wa_preview."""
        m = INSTA_SHORTCODE_REGEX.search(norm_url)
        shortcode = m.group(1) if m else ""

        # Layer 1: Embed Page Scraper (/embed/captioned/) — no login required
        if shortcode:
            try:
                embed_url = f"https://www.instagram.com/p/{shortcode}/embed/captioned/"
                logger.info(f"Fetching Instagram '{shortcode}' via embed/captioned/...")
                async with httpx.AsyncClient(timeout=min(self.timeout, 12.0), follow_redirects=True) as client:
                    res = await client.get(embed_url, headers=BROWSER_HEADERS)
                    if res.status_code == 200:
                        caption, author = parse_instagram_embed_html(res.text)
                        if len(caption) >= 10:
                            display_author = author or "Instagram User"
                            logger.info(f"embed/captioned/ succeeded for '{shortcode}' ({len(caption)} chars)")
                            return FetchResult(
                                url=url,
                                normalized_url=norm_url,
                                url_hash=url_hash,
                                platform="instagram",
                                title=f"Instagram (@{display_author}): {caption[:60]}...",
                                author=display_author,
                                text_content=caption,
                                status="success",
                                metadata={"source": "embed_captioned", "shortcode": shortcode},
                            )
                        logger.warning(f"embed/captioned/ returned no usable caption for '{shortcode}' (html_len={len(res.text)})")
                    else:
                        logger.warning(f"embed/captioned/ returned HTTP {res.status_code} for '{shortcode}'")
            except Exception as e:
                logger.warning(f"Instagram embed scraper failed for '{shortcode}': {e}")

        # Layer 2: yt-dlp Extractor (with optional cookies.txt)
        ytdlp_res = await self._fetch_instagram_ytdlp(norm_url)
        if ytdlp_res:
            title, author, content, meta = ytdlp_res
            return FetchResult(
                url=url,
                normalized_url=norm_url,
                url_hash=url_hash,
                platform="instagram",
                title=title or f"Instagram (@{author})",
                author=author,
                text_content=content,
                status="success",
                metadata=meta,
            )

        # Layer 3: Instaloader (short timeout)
        if shortcode:
            try:
                logger.info(f"Fetching Instagram post '{shortcode}' via Instaloader...")
                caption, author, likes = await asyncio.wait_for(
                    asyncio.to_thread(self._instaloader_sync, shortcode),
                    timeout=8.0,
                )
                if caption:
                    title = f"Instagram (@{author}): {caption[:60]}..."
                    return FetchResult(
                        url=url,
                        normalized_url=norm_url,
                        url_hash=url_hash,
                        platform="instagram",
                        title=title,
                        author=author,
                        text_content=caption,
                        status="success",
                        metadata={"source": "instaloader", "shortcode": shortcode, "likes": likes},
                    )
            except Exception as e:
                logger.warning(f"Instaloader failed for shortcode '{shortcode}': {e}")

        # Layer 4: WhatsApp Link Preview Fallback (low confidence)
        preview_result = build_wa_preview_result(url, norm_url, url_hash, "instagram", wa_preview)
        if preview_result:
            logger.info(f"Using WhatsApp link preview fallback for Instagram URL: {norm_url}")
            return preview_result

        return None

    async def _fetch_tiktok(self, url: str, norm_url: str, url_hash: str) -> Optional[FetchResult]:
        """Fetch TikTok video info using official oEmbed API and yt-dlp."""
        try:
            # 1. Official TikTok oEmbed API
            oembed_url = f"https://www.tiktok.com/oembed?url={norm_url}"
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(oembed_url)
                if resp.status_code == 200:
                    data = resp.json()
                    title = data.get("title") or "TikTok Video"
                    author = data.get("author_name") or "TikTok Creator"
                    content = f"TikTok Creator: {author}\nVideo Title / Caption: {title}"
                    return FetchResult(
                        url=url,
                        normalized_url=norm_url,
                        url_hash=url_hash,
                        platform="tiktok",
                        title=f"TikTok - {author}: {title[:50]}",
                        author=author,
                        text_content=content,
                        status="success",
                        metadata=data
                    )
        except Exception as e:
            logger.warning(f"TikTok oEmbed failed: {e}")
        return None

    async def _fetch_twitter(self, url: str, norm_url: str, url_hash: str) -> Optional[FetchResult]:
        """Fetch Twitter / X post content via public oEmbed or FxTwitter API."""
        try:
            # 1. FxTwitter API
            m = TWITTER_STATUS_REGEX.search(norm_url)
            if m:
                status_id = m.group(1)
                fxtwitter_url = f"https://api.fxtwitter.com/status/{status_id}"
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    resp = await client.get(fxtwitter_url)
                    if resp.status_code == 200:
                        tweet_data = resp.json().get("tweet", {})
                        text = tweet_data.get("text", "")
                        author = tweet_data.get("author", {}).get("name", "X User")
                        screen_name = tweet_data.get("author", {}).get("screen_name", "")
                        if text:
                            return FetchResult(
                                url=url,
                                normalized_url=norm_url,
                                url_hash=url_hash,
                                platform="x",
                                title=f"Tweet oleh @{screen_name}: {text[:50]}...",
                                author=f"{author} (@{screen_name})",
                                text_content=f"Tweet oleh {author} (@{screen_name}):\n\n{text}",
                                status="success",
                                metadata=tweet_data
                            )
        except Exception as e:
            logger.debug(f"FxTwitter API failed: {e}")

        # 2. Official Twitter oEmbed fallback
        try:
            oembed_url = f"https://publish.twitter.com/oembed?url={norm_url}"
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(oembed_url)
                if resp.status_code == 200:
                    data = resp.json()
                    html_content = data.get("html", "")
                    clean_text = re.sub(r'<[^>]+>', ' ', html_content).strip()
                    author = data.get("author_name", "X User")
                    return FetchResult(
                        url=url,
                        normalized_url=norm_url,
                        url_hash=url_hash,
                        platform="x",
                        title=f"Tweet dari {author}",
                        author=author,
                        text_content=clean_text,
                        status="success",
                        metadata=data
                    )
        except Exception as e:
            logger.warning(f"Twitter oEmbed failed: {e}")

        return None

    async def _fetch_youtube(self, url: str, norm_url: str, url_hash: str) -> Optional[FetchResult]:
        """Fetch YouTube / Shorts video title & description via oEmbed & yt-dlp."""
        try:
            oembed_url = f"https://www.youtube.com/oembed?url={norm_url}&format=json"
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(oembed_url)
                if resp.status_code == 200:
                    data = resp.json()
                    title = data.get("title", "YouTube Video")
                    author = data.get("author_name", "YouTube Channel")
                    return FetchResult(
                        url=url,
                        normalized_url=norm_url,
                        url_hash=url_hash,
                        platform="youtube",
                        title=title,
                        author=author,
                        text_content=f"Video Title: {title}\nChannel: {author}\nURL: {norm_url}",
                        status="success",
                        metadata=data
                    )
        except Exception as e:
            logger.warning(f"YouTube oEmbed failed: {e}")
        return None

    async def fetch(
        self,
        url: str,
        platform: str,
        wa_preview: Optional[Dict[str, Any]] = None,
    ) -> FetchResult:
        norm_url = URLNormalizer.normalize_url(url)
        url_hash = URLNormalizer.hash_url(norm_url)

        if platform == "instagram":
            result = await self._fetch_instagram(url, norm_url, url_hash, wa_preview=wa_preview)
            if result and result.is_usable:
                return result

        elif platform == "tiktok":
            result = await self._fetch_tiktok(url, norm_url, url_hash)
            if result and result.is_usable:
                return result

        elif platform == "x":
            result = await self._fetch_twitter(url, norm_url, url_hash)
            if result and result.is_usable:
                return result

        elif platform == "youtube":
            result = await self._fetch_youtube(url, norm_url, url_hash)
            if result and result.is_usable:
                return result

        return FetchResult(
            url=url,
            normalized_url=norm_url,
            url_hash=url_hash,
            platform=platform,
            status="need_fallback",
            error_message=f"Social media fetcher could not extract content from {platform}"
        )
