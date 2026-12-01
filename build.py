#!/usr/bin/env python3
"""Сборщик статической ленты канала @sap_ai_news.

Источник постов — публичная веб-версия https://t.me/s/sap_ai_news
(пагинация ?before=). Метаданные зеркала Telegraph подмешиваются, если есть.

Примеры:
  python3 build.py --sync
  python3 build.py
  python3 build.py --sync --base-url https://example.com
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import sys
import time
import xml.sax.saxutils
from datetime import datetime, timezone, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

try:
    from zoneinfo import ZoneInfo
    MOSCOW = ZoneInfo("Europe/Moscow")
except Exception:  # pragma: no cover
    MOSCOW = timezone(timedelta(hours=3))

DIR = Path(__file__).resolve().parent
CONFIG_PATH = DIR / "config.json"
CACHE_PATH = DIR / "cache" / "posts.json"
STYLE_SRC = DIR / "style.css"
VERIFY_DIR = DIR / "verify"
TELEGRAPH_META = DIR.parent / "telegraph" / "mirrored.json"
DOCS = DIR / "docs"

CHANNEL_DEFAULT = "sap_ai_news"
UA = (
    "Mozilla/5.0 (compatible; SAPAINewsSite/1.0; "
    "+https://t.me/sap_ai_news)"
)
MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря",
}

EMOJI_RE = re.compile(
    r'<i\b[^>]*\bclass=["\'][^"\']*\bemoji\b[^"\']*["\'][^>]*>\s*'
    r'(?:<b>)?([^<]+)(?:</b>)?\s*</i>',
    re.I,
)
HASHTAG_RE = re.compile(
    r'<a\b[^>]*\bhref=["\'][^"\']*\?q=(?:%23|#)[^"\']*["\'][^>]*>(.*?)</a>',
    re.I | re.S,
)
ONCLICK_RE = re.compile(r'\s+onclick="[^"]*"', re.I)
STYLE_ATTR_RE = re.compile(r'\s+style="[^"]*"', re.I)
MSG_RE = re.compile(
    r'<div class="tgme_widget_message\b([^"]*)"\s+'
    r'data-post="([^"]+)/(\d+)"[^>]*>(.*?)'
    r'(?=<div class="tgme_widget_message_wrap\b|</section>)',
    re.S,
)
TEXT_RE = re.compile(
    r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
    re.S,
)
TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"')
MORE_BEFORE_RE = re.compile(
    r'<a href="[^"]*" class="tme_messages_more js-messages_more" data-before="(\d+)"'
)
ALLOWED_ATTR = {
    "a": {"href", "rel", "target", "title"},
    "img": {"src", "alt"},
}
ALLOWED_TAGS = {
    "a", "b", "strong", "i", "em", "u", "s", "br", "p",
    "ul", "ol", "li", "blockquote", "code", "pre", "span",
}
VOID = {"br", "img"}


def load_config() -> dict[str, Any]:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return cfg


def esc(s: str) -> str:
    return html_lib.escape(s, quote=True)


def xml_esc(s: str) -> str:
    return xml.sax.saxutils.escape(s, {'"': "&quot;"})


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    value = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def format_ru_date(dt: datetime) -> str:
    local = dt.astimezone(MOSCOW)
    return f"{local.day} {MONTHS_RU[local.month]} {local.year}"


def format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def site_base(cfg: dict[str, Any]) -> tuple[str, str]:
    raw = (cfg.get("base_url") or "").rstrip("/")
    if not raw:
        return "", ""
    path = urlparse(raw).path.rstrip("/")
    return raw, path


def abs_url(cfg: dict[str, Any], path: str) -> str:
    base, _ = site_base(cfg)
    path = path.lstrip("/")
    if not base:
        return "/" + path if path else "/"
    return f"{base}/{path}" if path else base + "/"


def href(cfg: dict[str, Any], path: str) -> str:
    _, prefix = site_base(cfg)
    path = path.lstrip("/")
    if not path:
        return prefix + "/" if prefix else "/"
    return f"{prefix}/{path}"


def fetch(url: str, timeout: int = 30) -> str:
    req = Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/json"})
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            return data.decode("utf-8", errors="replace")
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Не удалось загрузить {url}: {last_err}")


def strip_tags(html: str) -> str:
    text = EMOJI_RE.sub(r"\1", html)
    text = HASHTAG_RE.sub(lambda m: re.sub(r"<[^>]+>", "", m.group(1)), text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def cut_description(text: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[: limit + 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:—-") + "…"


def clean_inner_html(raw: str) -> str:
    html = EMOJI_RE.sub(r"\1", raw)
    html = HASHTAG_RE.sub(
        lambda m: re.sub(r"<[^>]+>", "", m.group(1)),
        html,
    )
    html = ONCLICK_RE.sub("", html)
    html = STYLE_ATTR_RE.sub("", html)
    html = re.sub(r"</?div[^>]*>", "", html, flags=re.I)
    # Drop leftover empty <i></i> after emoji replacement.
    html = re.sub(r"<i\b[^>]*>\s*</i>", "", html, flags=re.I)
    html = sanitize(html)
    return html.strip()


def sanitize(html: str) -> str:
    """Оставляет безопасное подмножество тегов Telegram-превью."""
    out: list[str] = []
    tag_re = re.compile(r"(?s)<(/)?([a-zA-Z0-9]+)([^>]*)>|([^<]+)")
    skip = False
    for m in tag_re.finditer(html):
        if m.group(4) is not None:
            if not skip:
                out.append(html_lib.escape(html_lib.unescape(m.group(4)), quote=False))
            continue
        closing, name, attrs = m.group(1), m.group(2).lower(), m.group(3) or ""
        if name in {"script", "style"}:
            skip = not closing
            continue
        if name not in ALLOWED_TAGS:
            continue
        if closing:
            if name not in VOID:
                out.append(f"</{name}>")
            continue
        if name == "br" or name in VOID:
            out.append(f"<{name}>")
            continue
        kept: list[str] = []
        allowed = ALLOWED_ATTR.get(name, set())
        for am in re.finditer(
            r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*("([^"]*)"|\'([^\']*)\'|(\S+))',
            attrs,
        ):
            aname = am.group(1).lower()
            aval = am.group(3) if am.group(3) is not None else (
                am.group(4) if am.group(4) is not None else am.group(5)
            )
            if aname not in allowed:
                continue
            if aname in {"href", "src"}:
                aval = aval.strip()
                if aval.lower().startswith("javascript:") or aval.lower().startswith("data:"):
                    continue
                if aval.startswith("//"):
                    aval = "https:" + aval
                elif aval.startswith("?q="):
                    continue
            kept.append(f'{aname}="{esc(aval)}"')
        if name == "a":
            rel = "noopener noreferrer"
            kept = [k for k in kept if not k.startswith("rel=")]
            kept.append(f'rel="{rel}"')
        attr = (" " + " ".join(kept)) if kept else ""
        out.append(f"<{name}{attr}>")
    return "".join(out)


def to_paragraphs(inner: str) -> str:
    parts = re.split(r"(?:<br\s*/?>\s*){2,}", inner, flags=re.I)
    blocks: list[str] = []
    for part in parts:
        part = re.sub(r"^(?:<br\s*/?>\s*)+", "", part, flags=re.I)
        part = re.sub(r"(?:<br\s*/?>\s*)+$", "", part, flags=re.I)
        part = part.strip()
        if part:
            blocks.append(f"<p>{part}</p>")
    return "\n".join(blocks)


def extract_title(inner: str, fallback: str) -> tuple[str, str]:
    """Возвращает (заголовок, HTML без заголовка)."""
    m = re.match(r"\s*<b>(.*?)</b>(?:\s*<br\s*/?>)*", inner, re.S | re.I)
    if m:
        title = strip_tags(m.group(1))
        rest = inner[m.end():]
        if title:
            return title, rest
    text = strip_tags(inner)
    first = text.split("\n", 1)[0].strip()
    if len(first) > 140:
        first = cut_description(first, 120).rstrip("…")
    return first or fallback, inner


def extract_hashtags(text: str) -> list[str]:
    tags = re.findall(r"(?<!\w)#([0-9A-Za-z_А-Яа-яЁё]+)", text)
    seen: list[str] = []
    for t in tags:
        if t not in seen:
            seen.append(t)
    return seen


def extract_sources(body_html: str, body_text: str) -> list[dict[str, str]]:
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    # Предпочитаем строку с 🔗 — это блок первоисточников в постах канала.
    chunk = body_html
    if "🔗" in body_html:
        # берём абзац или хвост, начиная с 🔗
        idx = body_html.find("🔗")
        # от начала абзаца, если возможно
        pstart = body_html.rfind("<p>", 0, idx)
        pend = body_html.find("</p>", idx)
        if pstart != -1 and pend != -1:
            chunk = body_html[pstart:pend]
        else:
            chunk = body_html[idx:]
    for m in re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', chunk, re.S | re.I):
        url, label = m.group(1).strip(), strip_tags(m.group(2)).strip()
        if not url.startswith(("http://", "https://")):
            continue
        host = urlparse(url).netloc.lower()
        if host.endswith("t.me") or host.endswith("telegram.me") or host.endswith("telegram.org"):
            continue
        if url in seen:
            continue
        seen.add(url)
        sources.append({"url": url, "title": label or url})
    return sources


def parse_page(html: str) -> tuple[list[dict[str, Any]], str | None]:
    posts: list[dict[str, Any]] = []
    for m in MSG_RE.finditer(html):
        classes, channel, mid, block = m.group(1), m.group(2), int(m.group(3)), m.group(4)
        if "service_message" in classes:
            continue
        tm = TEXT_RE.search(block)
        if not tm:
            continue
        inner = clean_inner_html(tm.group(1))
        if not strip_tags(inner):
            continue
        title, rest = extract_title(inner, f"Пост {mid}")
        body = to_paragraphs(rest if rest.strip() else inner)
        text = strip_tags(body) or strip_tags(inner)
        dt = None
        tm_el = TIME_RE.search(block)
        if tm_el:
            dt = parse_dt(tm_el.group(1))
        post = {
            "id": mid,
            "channel": channel,
            "title": title,
            "body_html": body,
            "text": text,
            "description": cut_description(text),
            "date": format_iso(dt) if dt else "",
            "date_ru": format_ru_date(dt) if dt else "",
            "telegram_url": f"https://t.me/{channel}/{mid}",
            "hashtags": extract_hashtags(text),
            "sources": extract_sources(body, text),
            "telegraph_url": "",
        }
        posts.append(post)
    more = MORE_BEFORE_RE.search(html)
    before = more.group(1) if more else None
    return posts, before


def fetch_telegram_posts(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    channel = cfg.get("channel") or CHANNEL_DEFAULT
    start = cfg.get("telegram_preview") or f"https://t.me/s/{channel}"
    collected: dict[int, dict[str, Any]] = {}
    url = start
    seen_urls: set[str] = set()
    pages = 0
    while url and url not in seen_urls and pages < 30:
        seen_urls.add(url)
        pages += 1
        html = fetch(url)
        posts, before = parse_page(html)
        for p in posts:
            collected[p["id"]] = p
        if before:
            url = f"https://t.me/s/{channel}?before={before}"
            time.sleep(0.35)
        else:
            url = None
    return [collected[k] for k in sorted(collected)]


def load_telegraph_map() -> dict[int, dict[str, Any]]:
    if not TELEGRAPH_META.exists():
        return {}
    try:
        data = json.loads(TELEGRAPH_META.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    out: dict[int, dict[str, Any]] = {}
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "id" in item:
                out[int(item["id"])] = item
    return out


def merge_telegraph(posts: list[dict[str, Any]]) -> None:
    meta = load_telegraph_map()
    for p in posts:
        item = meta.get(p["id"])
        if item and item.get("url"):
            p["telegraph_url"] = item["url"]


def load_cache() -> list[dict[str, Any]]:
    if not CACHE_PATH.exists():
        return []
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else data.get("posts", [])


def save_cache(posts: list[dict[str, Any]]) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(
        json.dumps(posts, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def sync_posts(cfg: dict[str, Any], do_sync: bool) -> list[dict[str, Any]]:
    cached = {p["id"]: p for p in load_cache()}
    if do_sync:
        fetched = fetch_telegram_posts(cfg)
        if not fetched:
            raise SystemExit("t.me/s не вернул ни одного поста")
        for p in fetched:
            cached[p["id"]] = p
        posts = [cached[k] for k in sorted(cached)]
        merge_telegraph(posts)
        save_cache(posts)
        return posts
    if not cached:
        # Первая сборка без --sync: всё равно читаем канал.
        return sync_posts(cfg, True)
    posts = [cached[k] for k in sorted(cached)]
    merge_telegraph(posts)
    return posts


# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#006FF0"/>
      <stop offset="100%" stop-color="#093CA1"/>
    </linearGradient>
  </defs>
  <rect width="64" height="64" rx="14" fill="url(#g)"/>
  <circle cx="18" cy="32" r="4" fill="#00B9F2"/>
  <text x="36" y="40" text-anchor="middle" font-family="Arial,Helvetica,sans-serif"
        font-weight="700" font-size="22" fill="#ffffff">AI</text>
</svg>
"""


def write_og_image(path: Path) -> None:
    try:
        from PIL import Image, ImageDraw, ImageFont
        import numpy as np
    except ImportError:
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            return
        np = None
    w, h = 1200, 630
    if np is not None:
        ys = np.linspace(0, 1, h)[:, None]
        xs = np.linspace(0, 1, w)[None, :]
        u = xs * 0.65 + ys * 0.35
        r = (0x00 + (0x09 - 0x00) * u).astype(np.uint8)
        g = (0x6F + (0x3C - 0x6F) * u).astype(np.uint8)
        b = (0xF0 + (0xA1 - 0xF0) * u).astype(np.uint8)
        img = Image.fromarray(np.dstack([r, g, b]), "RGB")
        draw = ImageDraw.Draw(img)
    else:
        img = Image.new("RGB", (w, h), "#093CA1")
        draw = ImageDraw.Draw(img)

    def font(size: int) -> ImageFont.ImageFont:
        for name in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        ):
            if Path(name).exists():
                return ImageFont.truetype(name, size)
        return ImageFont.load_default()

    f_logo = font(120)
    f_sub = font(36)
    logo = "SAP·AI"
    # measure
    bbox = draw.textbbox((0, 0), logo, font=f_logo)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (w - tw) // 2
    y = 210
    # Draw SAP, cyan mid-dot, AI separately to color the dot.
    # Find the mid dot.
    if "·" in logo:
        left, right = logo.split("·", 1)
        draw.text((x, y), left, font=f_logo, fill="#FFFFFF")
        lw = draw.textbbox((0, 0), left, font=f_logo)[2]
        draw.text((x + lw, y), "·", font=f_logo, fill="#00B9F2")
        dw = draw.textbbox((0, 0), "·", font=f_logo)[2]
        draw.text((x + lw + dw, y), right, font=f_logo, fill="#FFFFFF")
    else:
        draw.text((x, y), logo, font=f_logo, fill="#FFFFFF")
    sub = "Новости SAP и искусственного интеллекта"
    sb = draw.textbbox((0, 0), sub, font=f_sub)
    sx = (w - (sb[2] - sb[0])) // 2
    draw.text((sx, y + th + 36), sub, font=f_sub, fill="#E6F3FF")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)


def write_favicon_png(svg_unused: str, path: Path, size: int) -> None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return
    img = Image.new("RGB", (size, size), "#006FF0")
    draw = ImageDraw.Draw(img)
    # gradient-ish fill
    for y in range(size):
        u = y / max(size - 1, 1)
        r = int(0x00 + (0x09 - 0x00) * u)
        g = int(0x6F + (0x3C - 0x6F) * u)
        b = int(0xF0 + (0xA1 - 0xF0) * u)
        draw.line([(0, y), (size, y)], fill=(r, g, b))
    # rounded overlay approximated by keeping square (browser uses svg mostly)
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    fsize = int(size * 0.42)
    if Path(font_path).exists():
        font = ImageFont.truetype(font_path, fsize)
    else:
        font = ImageFont.load_default()
    text = "AI"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    # cyan dot to the left
    r = max(3, size // 12)
    cx = int(size * 0.28)
    cy = size // 2
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill="#00B9F2")
    draw.text(((size - tw) * 0.62, (size - th) / 2 - bbox[1]), text, font=font, fill="#FFFFFF")
    img.save(path, "PNG")


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

def logo_html(cfg: dict[str, Any]) -> str:
    home = href(cfg, "")
    return (
        f'<a class="logo" href="{esc(home)}">'
        f'SAP<span class="dot">·</span>AI</a>'
    )


def head_html(
    cfg: dict[str, Any],
    *,
    title: str,
    description: str,
    canonical: str,
    og_type: str = "website",
    published: str | None = None,
    json_ld: dict[str, Any] | list | None = None,
    extra: str = "",
) -> str:
    _, prefix = site_base(cfg)
    css = href(cfg, "style.css")
    # cache-bust lightly by mtime if file exists later; keep stable for now
    favicon = href(cfg, "favicon.svg")
    icon32 = href(cfg, "favicon-32.png")
    apple = href(cfg, "apple-touch-icon.png")
    og = abs_url(cfg, "og.png")
    rss = href(cfg, "rss.xml")
    locale = cfg.get("locale") or "ru_RU"
    site_name = cfg["site_name"]
    parts = [
        "<!DOCTYPE html>",
        f'<html lang="{esc(cfg.get("language") or "ru")}">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{esc(title)}</title>",
        f'<meta name="description" content="{esc(description)}">',
        f'<link rel="canonical" href="{esc(canonical)}">',
        f'<link rel="alternate" type="application/rss+xml" title="{esc(site_name)}" href="{esc(rss)}">',
        f'<link rel="icon" href="{esc(favicon)}" type="image/svg+xml">',
        f'<link rel="icon" href="{esc(icon32)}" type="image/png" sizes="32x32">',
        f'<link rel="apple-touch-icon" href="{esc(apple)}">',
        f'<meta property="og:site_name" content="{esc(cfg.get("short_name") or "SAP AI")}">',
        f'<meta property="og:type" content="{esc(og_type)}">',
        f'<meta property="og:title" content="{esc(title)}">',
        f'<meta property="og:description" content="{esc(description)}">',
        f'<meta property="og:url" content="{esc(canonical)}">',
        f'<meta property="og:image" content="{esc(og)}">',
        f'<meta property="og:locale" content="{esc(locale)}">',
        f'<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{esc(title)}">',
        f'<meta name="twitter:description" content="{esc(description)}">',
        f'<meta name="twitter:image" content="{esc(og)}">',
        '<meta name="robots" content="index, follow">',
        '<meta name="theme-color" content="#006FF0">',
    ]
    if published:
        parts.append(f'<meta property="article:published_time" content="{esc(published)}">')
    gver = (cfg.get("google_site_verification") or "").strip()
    yver = (cfg.get("yandex_verification") or "").strip()
    if gver:
        parts.append(f'<meta name="google-site-verification" content="{esc(gver)}">')
    if yver:
        parts.append(f'<meta name="yandex-verification" content="{esc(yver)}">')
    if json_ld:
        payload = json.dumps(json_ld, ensure_ascii=False, separators=(",", ":"))
        parts.append(f'<script type="application/ld+json">{payload}</script>')
    parts.append(f'<link rel="stylesheet" href="{esc(css)}">')
    if extra:
        parts.append(extra)
    parts.append("</head>")
    return "\n".join(parts)


def header_html(cfg: dict[str, Any], *, home: bool, hero: str = "") -> str:
    tg = cfg.get("telegram_url") or "https://t.me/sap_ai_news"
    bits = [
        '<a class="skip" href="#content">К содержанию</a>',
        '<header class="header">',
        '<div class="header-inner">',
        logo_html(cfg),
        f'<a class="btn" href="{esc(tg)}">Подписаться в Telegram</a>',
        "</div>",
    ]
    if hero:
        bits.append(hero)
    bits.append("</header>")
    return "\n".join(bits)


def footer_html(cfg: dict[str, Any]) -> str:
    tg = cfg.get("telegram_url") or "https://t.me/sap_ai_news"
    rss = href(cfg, "rss.xml")
    home = href(cfg, "")
    return f"""<footer class="footer">
  <div class="footer-inner">
    <div>
      <a href="{esc(home)}">SAP<span style="color:#00B9F2">·</span>AI</a>
      — зеркало канала
      <a href="{esc(tg)}">t.me/sap_ai_news</a>
    </div>
    <div>
      <a href="{esc(rss)}">RSS</a>
    </div>
  </div>
</footer>
"""


def page_shell(cfg: dict[str, Any], head: str, header: str, main: str) -> str:
    return f"""{head}
<body>
{header}
<main id="content" class="wrap">
{main}
</main>
{footer_html(cfg)}
</body>
</html>
"""


def organization_ld(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "@type": "Organization",
        "name": cfg.get("author") or "SAP AI",
        "url": abs_url(cfg, ""),
        "sameAs": [cfg.get("telegram_url") or "https://t.me/sap_ai_news"],
        "logo": abs_url(cfg, "apple-touch-icon.png"),
    }


def render_index(cfg: dict[str, Any], posts: list[dict[str, Any]]) -> str:
    site_name = cfg["site_name"]
    description = cfg["description"]
    canonical = abs_url(cfg, "")
    newest = posts[-1] if posts else None
    date_mod = newest["date"] if newest and newest.get("date") else None
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "WebSite",
            "name": site_name,
            "url": canonical,
            "inLanguage": "ru",
            "description": description,
            "publisher": organization_ld(cfg),
        },
        {
            "@context": "https://schema.org",
            "@type": "NewsMediaOrganization",
            "name": cfg.get("author") or "SAP AI",
            "url": canonical,
            "sameAs": [cfg.get("telegram_url") or "https://t.me/sap_ai_news"],
        },
    ]
    head = head_html(
        cfg,
        title=site_name,
        description=description,
        canonical=canonical,
        json_ld=ld,
    )
    hero = f"""<div class="hero header-inner" style="display:block">
  <h1>{esc(site_name)}</h1>
  <p>{esc(description)}</p>
</div>"""
    header = header_html(cfg, home=True, hero=hero)
    cards = []
    for p in reversed(posts):
        url = href(cfg, f"posts/{p['id']}.html")
        date = esc(p.get("date_ru") or "")
        title = esc(p["title"])
        teaser = esc(p.get("description") or cut_description(p.get("text") or ""))
        cards.append(
            f"""<article class="card">
  <p class="meta"><time datetime="{esc(p.get('date') or '')}">{date}</time></p>
  <h2><a href="{esc(url)}">{title}</a></h2>
  <p class="teaser">{teaser}</p>
  <a class="more" href="{esc(url)}">Читать далее</a>
</article>"""
        )
    main = '<section class="feed">\n' + "\n".join(cards) + "\n</section>"
    return page_shell(cfg, head, header, main)


def newsarticle_ld(cfg: dict[str, Any], post: dict[str, Any]) -> dict[str, Any]:
    canonical = abs_url(cfg, f"posts/{post['id']}.html")
    org = {
        "@type": "Organization",
        "name": cfg.get("author") or "SAP AI",
        "url": abs_url(cfg, ""),
    }
    item: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": post["title"],
        "description": post.get("description") or "",
        "inLanguage": "ru",
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical},
        "url": canonical,
        "author": org,
        "publisher": org,
        "image": abs_url(cfg, "og.png"),
        "isAccessibleForFree": True,
    }
    if post.get("date"):
        item["datePublished"] = post["date"]
        item["dateModified"] = post["date"]
    if post.get("telegram_url"):
        item["sameAs"] = [post["telegram_url"]]
        if post.get("telegraph_url"):
            item["sameAs"].append(post["telegraph_url"])
    return item


def render_post(cfg: dict[str, Any], post: dict[str, Any]) -> str:
    title_full = f"{post['title']} — SAP AI"
    canonical = abs_url(cfg, f"posts/{post['id']}.html")
    description = post.get("description") or cut_description(post.get("text") or "")
    head = head_html(
        cfg,
        title=title_full,
        description=description,
        canonical=canonical,
        og_type="article",
        published=post.get("date") or None,
        json_ld=newsarticle_ld(cfg, post),
    )
    header = header_html(cfg, home=False)
    home = href(cfg, "")
    tags = ""
    if post.get("hashtags"):
        bits = " ".join(f'<span class="tag">#{esc(t)}</span>' for t in post["hashtags"])
        tags = f'<div class="tags">{bits}</div>'
    link_items = []
    for src in post.get("sources") or []:
        link_items.append(
            f'<li><a href="{esc(src["url"])}" rel="noopener noreferrer">{esc(src["title"])}</a></li>'
        )
    link_items.append(
        f'<li>Пост в Telegram: <a href="{esc(post["telegram_url"])}" rel="noopener noreferrer">{esc(post["telegram_url"])}</a></li>'
    )
    if post.get("telegraph_url"):
        link_items.append(
            f'<li>Архив: <a href="{esc(post["telegraph_url"])}" rel="noopener noreferrer">{esc(post["telegraph_url"])}</a></li>'
        )
    links = (
        '<section class="links">\n'
        "<h2>Источники и ссылки</h2>\n<ul>\n"
        + "\n".join(link_items)
        + "\n</ul>\n</section>"
    )
    main = f"""<nav class="post-nav"><a href="{esc(home)}">← Все новости SAP AI</a></nav>
<article class="post">
  <p class="post-meta"><time datetime="{esc(post.get('date') or '')}">{esc(post.get('date_ru') or '')}</time></p>
  <h1>{esc(post['title'])}</h1>
  <div class="body">
{post['body_html']}
  </div>
  {tags}
  {links}
</article>
"""
    return page_shell(cfg, head, header, main)


def render_sitemap(cfg: dict[str, Any], posts: list[dict[str, Any]]) -> str:
    urls = [
        (abs_url(cfg, ""), posts[-1]["date"] if posts else "", "daily", "1.0"),
    ]
    for p in reversed(posts):
        urls.append((abs_url(cfg, f"posts/{p['id']}.html"), p.get("date") or "", "weekly", "0.8"))
    items = []
    for loc, lastmod, freq, prio in urls:
        lm = ""
        if lastmod:
            # date only is enough
            day = lastmod[:10]
            lm = f"    <lastmod>{esc(day)}</lastmod>\n"
        items.append(
            "  <url>\n"
            f"    <loc>{xml_esc(loc)}</loc>\n"
            f"{lm}"
            f"    <changefreq>{freq}</changefreq>\n"
            f"    <priority>{prio}</priority>\n"
            "  </url>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(items)
        + "\n</urlset>\n"
    )


def render_robots(cfg: dict[str, Any]) -> str:
    sm = abs_url(cfg, "sitemap.xml")
    return (
        "User-agent: *\n"
        "Allow: /\n"
        "\n"
        f"Sitemap: {sm}\n"
    )


def render_rss(cfg: dict[str, Any], posts: list[dict[str, Any]]) -> str:
    site_name = cfg["site_name"]
    description = cfg["description"]
    home = abs_url(cfg, "")
    items = []
    for p in reversed(posts):
        link = abs_url(cfg, f"posts/{p['id']}.html")
        pub = ""
        if p.get("date"):
            dt = parse_dt(p["date"])
            if dt:
                pub = f"<pubDate>{esc(format_datetime(dt.astimezone(timezone.utc)))}</pubDate>\n"
        desc = p.get("description") or ""
        items.append(
            "    <item>\n"
            f"      <title>{xml_esc(p['title'])}</title>\n"
            f"      <link>{xml_esc(link)}</link>\n"
            f"      <guid isPermaLink=\"true\">{xml_esc(link)}</guid>\n"
            f"      {pub}"
            f"      <description>{xml_esc(desc)}</description>\n"
            f"      <source url=\"{xml_esc(p['telegram_url'])}\">@sap_ai_news</source>\n"
            "    </item>"
        )
    now = format_datetime(datetime.now(timezone.utc))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "  <channel>\n"
        f"    <title>{xml_esc(site_name)}</title>\n"
        f"    <link>{xml_esc(home)}</link>\n"
        f"    <description>{xml_esc(description)}</description>\n"
        "    <language>ru</language>\n"
        f"    <lastBuildDate>{esc(now)}</lastBuildDate>\n"
        + "\n".join(items)
        + "\n  </channel>\n</rss>\n"
    )


def render_404(cfg: dict[str, Any]) -> str:
    home = href(cfg, "")
    title = "Страница не найдена — SAP AI"
    head = head_html(
        cfg,
        title=title,
        description=cfg["description"],
        canonical=abs_url(cfg, "404.html"),
    )
    # noindex for 404
    head = head.replace(
        '<meta name="robots" content="index, follow">',
        '<meta name="robots" content="noindex, follow">',
    )
    header = header_html(cfg, home=False)
    main = f"""<article class="post">
  <h1>Страница не найдена</h1>
  <p>Такой страницы нет. Вернитесь к <a href="{esc(home)}">ленте новостей SAP AI</a>
  или в <a href="{esc(cfg.get('telegram_url') or 'https://t.me/sap_ai_news')}">канал @sap_ai_news</a>.</p>
</article>"""
    return page_shell(cfg, head, header, main)


def copy_verify(out: Path) -> list[str]:
    copied: list[str] = []
    if not VERIFY_DIR.exists():
        return copied
    for src in VERIFY_DIR.iterdir():
        if src.is_file() and not src.name.startswith("."):
            dest = out / src.name
            dest.write_bytes(src.read_bytes())
            copied.append(src.name)
    return copied


def write_docs(cfg: dict[str, Any], posts: list[dict[str, Any]], out: Path) -> None:
    if out.exists():
        # Удаляем только ранее сгенерированные html-посты, остальное перезапишем.
        posts_dir = out / "posts"
        if posts_dir.exists():
            for old in posts_dir.glob("*.html"):
                old.unlink()
    (out / "posts").mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(render_index(cfg, posts), encoding="utf-8")
    for p in posts:
        (out / "posts" / f"{p['id']}.html").write_text(
            render_post(cfg, p), encoding="utf-8"
        )
    (out / "sitemap.xml").write_text(render_sitemap(cfg, posts), encoding="utf-8")
    (out / "robots.txt").write_text(render_robots(cfg), encoding="utf-8")
    (out / "rss.xml").write_text(render_rss(cfg, posts), encoding="utf-8")
    (out / "404.html").write_text(render_404(cfg), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    if STYLE_SRC.exists():
        (out / "style.css").write_text(STYLE_SRC.read_text(encoding="utf-8"), encoding="utf-8")
    (out / "favicon.svg").write_text(FAVICON_SVG, encoding="utf-8")
    write_og_image(out / "og.png")
    write_favicon_png(FAVICON_SVG, out / "favicon-32.png", 32)
    write_favicon_png(FAVICON_SVG, out / "apple-touch-icon.png", 180)
    copy_verify(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сборка сайта-ленты @sap_ai_news")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Перечитать t.me/s/sap_ai_news и пересобрать сайт",
    )
    parser.add_argument("--base-url", default=None, help="Переопределить канонический URL сайта")
    parser.add_argument("--out", default=None, help="Каталог вывода (по умолчанию docs/)")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.base_url:
        cfg["base_url"] = args.base_url.rstrip("/")
    out = Path(args.out).resolve() if args.out else DOCS

    posts = sync_posts(cfg, args.sync)
    content_posts = [p for p in posts if p.get("text")]
    write_docs(cfg, content_posts, out)

    newest = content_posts[-1] if content_posts else None
    print(f"Собрано постов: {len(content_posts)}")
    if newest:
        print(f"Последний: #{newest['id']} — {newest['title']}")
    print(f"Каталог: {out}")
    base, _ = site_base(cfg)
    if base:
        print(f"Канонический URL: {base}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
