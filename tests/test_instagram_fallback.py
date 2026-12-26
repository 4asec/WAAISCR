import pytest
import httpx
from fetchers.normalizer import URLNormalizer
from fetchers.social_media import (
    INSTA_SHORTCODE_REGEX,
    SocialMediaFetcher,
    build_wa_preview_result,
    parse_instagram_embed_html,
)


def test_insta_shortcode_regex_supports_post_reel_reels():
    for path in (
        "https://www.instagram.com/p/DhBkzIOktV8/",
        "https://www.instagram.com/reel/AbCdEf123_/",
        "https://www.instagram.com/reels/XyZ-789/",
    ):
        m = INSTA_SHORTCODE_REGEX.search(path)
        assert m is not None, f"Failed to match shortcode in {path}"


def test_parse_instagram_embed_caption_container():
    sample_html = """
    <html>
      <body>
        <div class="Header"><a class="Username"><span class="UsernameText">4asec_lab</span></a></div>
        <div class="Caption">
          <a class="CaptionUsername">4asec_lab</a>
          Cara mengamankan API endpoint dari SSRF dan prompt injection di Python.
          <div class="CaptionComments">View all 12 comments</div>
        </div>
      </body>
    </html>
    """
    caption, author = parse_instagram_embed_html(sample_html)
    assert author == "4asec_lab"
    assert "SSRF" in caption
    assert "View all 12 comments" not in caption


def test_parse_instagram_embed_escaped_json_and_login_wall():
    json_html = r'<script>var x = {\"caption\":{\"text\":\"Belajar RAG lokal dengan SQLite FTS5 untuk Second Brain.\"}};</script>'
    caption, _author = parse_instagram_embed_html(json_html)
    assert "RAG lokal" in caption

    wall_html = '<html><head><meta property="og:description" content="Log in to see photos and videos from friends."></head></html>'
    wall_cap, _ = parse_instagram_embed_html(wall_html)
    assert wall_cap == ""


def test_build_wa_preview_result_low_confidence():
    url = "https://www.instagram.com/p/DhBkzIOktV8/"
    norm = URLNormalizer.normalize_url(url)
    h = URLNormalizer.hash_url(norm)
    res = build_wa_preview_result(
        url=url,
        norm_url=norm,
        url_hash=h,
        platform="instagram",
        wa_preview={
            "title": "Tips Keamanan Linux & Firewall",
            "description": "Ringkasan hardening UFW dan SSH key-only untuk server produksi.",
            "canonicalUrl": url,
        },
    )
    assert res is not None
    assert res.is_usable
    assert res.metadata.get("source") == "wa_preview"
    assert res.metadata.get("low_confidence") is True
    assert "UFW" in res.text_content


def test_build_wa_preview_rejects_short_or_boilerplate():
    url = "https://www.instagram.com/p/DhBkzIOktV8/"
    norm = URLNormalizer.normalize_url(url)
    h = URLNormalizer.hash_url(norm)
    assert build_wa_preview_result(url, norm, h, "instagram", {"title": "Short", "description": "Hi"}) is None
    assert build_wa_preview_result(
        url, norm, h, "instagram", {"title": "Instagram", "description": "Log in to see photos and videos."}
    ) is None


@pytest.mark.asyncio
async def test_instagram_fallback_order_calls_ytdlp_before_instaloader_and_uses_wa_preview(monkeypatch):
    order = []
    fetcher = SocialMediaFetcher(timeout=5.0)

    class _DummyResp:
        status_code = 403
        text = ""

    class _DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            order.append("embed")
            return _DummyResp()

    async def fake_ytdlp(norm_url):
        order.append("ytdlp")
        return None

    def fake_instaloader(shortcode):
        order.append("instaloader")
        raise RuntimeError("Fetching Post metadata failed.")

    monkeypatch.setattr(httpx, "AsyncClient", _DummyClient)
    monkeypatch.setattr(fetcher, "_fetch_instagram_ytdlp", fake_ytdlp)
    monkeypatch.setattr(fetcher, "_instaloader_sync", fake_instaloader)

    res = await fetcher.fetch(
        "https://www.instagram.com/p/DhBkzIOktV8/",
        "instagram",
        wa_preview={
            "title": "Prompt Security Tips",
            "description": "Short defensive guide from Instagram.",
            "canonicalUrl": "https://www.instagram.com/p/DhBkzIOktV8/",
        },
    )

    assert order == ["embed", "ytdlp", "instaloader"]
    assert res.is_usable
    assert res.metadata.get("source") == "wa_preview"
    assert res.metadata.get("low_confidence") is True
