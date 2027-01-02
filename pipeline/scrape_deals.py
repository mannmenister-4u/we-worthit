#!/usr/bin/env python3
"""Public Telegram web-preview deal scraper for We Worthit / @AffordZone.

Fetches public `https://t.me/s/<channel>` previews (no Telegram API login/session),
normalizes deals for BOTH Amazon Associates (`tag=worthit07e-21`) and EarnKaro
(Flipkart, Meesho, non-Amazon), deduplicates against Supabase `public.deals`, and
inserts fresh candidates with `status='pending'` when `--save` is passed.

Safety: `--dry-run` is ENABLED BY DEFAULT. Nothing is written to Supabase or disk
unless you explicitly pass `--save`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlparse

import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None  # type: ignore[assignment]

from config import (
    AMAZON_SHORT_DOMAINS,
    AMAZON_TAG,
    PENDING_QUEUE_JSON,
    SCRAPE_CHANNELS,
    SCRAPE_PROXY_URL,
    SUPABASE_ANON_KEY,
    SUPABASE_KEY,
    SUPABASE_TABLE,
    SUPABASE_URL,
    TELEGRAM_MIRROR_BASE,
    TELEGRAM_PREVIEW_HOSTS,
    _resolve_redirect,
    append_utm_params,
    build_amazon_search_url,
    build_supabase_headers,
    calc_discount_pct,
    clean_earnkaro_url,
    clean_optional_url,
    convert_to_earnkaro,
    enforce_amazon_in_url,
    ensure_dirs,
    format_inr,
    is_blocked_deal,
    is_foreign_affiliate_url,
    slugify,
    strip_affiliate_tracking,
)

USER_AGENT = "Mozilla/5.0 (compatible; WeWorthitPipeline/1.0)"
_PHOTO_URL_RE = re.compile(r"""url\(['"]?(https?://[^'")]+)['"]?\)""", re.IGNORECASE)
_URL_RE = re.compile(r"""https?://[^\s<>'")\]]+""", re.IGNORECASE)
_PRICE_RE = re.compile(
    r"(?:₹|rs\.?)\s*(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]{1,7})\s*inr\b|(?:loot\s*price|deal\s*price|price|mrp|@)\s*:?\s*(\d[\d,]{1,7})\b",
    re.IGNORECASE,
)
_NOISE_LINE_RE = re.compile(
    r"^(?:deal\s*alert|price\s*and\s*stock|prices?\s*(?:and|&)\s*availability|effective\s*prices?|while\s*stocks?\s*last|"
    r"ends\s*today|store\s*:|link\s*:|book\s*now|use\s*code|steps\s*to\s*claim|open\s*link|low\s*to\s*high|"
    r"top\s*picks|join\s*@|follow\s*@|telegram|https?://|\(men\)|\(women\)|#)",
    re.IGNORECASE,
)
_PREFIX_SPAM_RE = re.compile(
    r"^(?:(?:grab|loot|deal|offer|hot\s*deal|flash\s*sale|big\s*deal|super\s*loot|limited\s*time)\s*[:\-–•|]*\s*|"
    r"[a-z0-9 &]+loot\s*[:\-–•|]+\s*)+",
    re.IGNORECASE,
)
_SKIP_TITLE_RE = re.compile(
    r"^(?:car\s*care|smartphones|washing\s*machines|large\s*appliances|electronics|fashion|beauty|"
    r"home\s*&\s*kitchen|premium\s*picks|luxe\s*signature|auto\s*year\s*end\s*fest|oneplus\s*deals)$",
    re.IGNORECASE,
)


def _strip_emojis(text: str) -> str:
    """Remove emojis and decorative symbols while preserving ₹ and basic punctuation."""
    out = []
    for ch in text:
        code = ord(ch)
        if ch == "₹" or code < 0x2000 or (0x2010 <= code <= 0x2027) or code in {0x20B9}:
            out.append(ch)
        else:
            out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _clean_title(raw: str) -> str:
    """Return a clean human-readable product title without emojis or spam prefixes."""
    s = _strip_emojis(raw)
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\b(?:amzn-to\.co|amzaff\.in|bitli\.in|bitl\.in|ekaro\.in|fkrt\.it|fkrt\.co)/\S+", "", s, flags=re.I)
    s = re.sub(r"@\s*(?:₹|rs\.?)?\s*\d[\d,]*(?:\s*inr)?\b", "", s, flags=re.I)
    s = re.sub(r"\s*\|\s*(?:mrp\s*:?\s*)?(?:₹|rs\.?)\s*\d[\d,]*.*$", "", s, flags=re.I)
    s = _PREFIX_SPAM_RE.sub("", s)
    s = s.strip(" -–—•|:,.")
    s = re.sub(r"\.{2,}$", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:140].strip()


def _norm_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())


def _norm_url_key(url: str) -> str:
    clean = strip_affiliate_tracking(url)
    if not clean:
        return ""
    p = urlparse(clean)
    return f"{p.netloc.lower().lstrip('www.')}{(p.path or '').rstrip('/')}"


def _extract_prices(text: str) -> tuple[int, int]:
    """Extract (price, mrp) cleanly from text. Never guesses or invents missing values."""
    # Join split currency symbols (e.g. "₹\n5,999")
    joined = re.sub(r"(₹|rs\.?)\s*\n\s*", r"\1 ", text, flags=re.IGNORECASE)
    found: list[int] = []
    for m in _PRICE_RE.finditer(joined):
        raw_num = m.group(1) or m.group(2) or m.group(3)
        if not raw_num:
            continue
        try:
            val = int(round(float(raw_num.replace(",", ""))))
        except ValueError:
            continue
        if 10 <= val <= 500000 and val not in found:
            found.append(val)

    if not found:
        return 0, 0
    if len(found) == 1:
        return found[0], 0
    # When two prices exist (e.g. "₹5,999 | ₹2,599" or "MRP ₹599 ... ₹299"), smaller = deal price
    low, high = min(found[0], found[1]), max(found[0], found[1])
    if high > low:
        return low, high
    return low, 0


def _detect_store(text: str, url: str, channel: str) -> str:
    """Detect Amazon / Flipkart / Meesho strictly from URL host, explicit Store line, or channel."""
    host = urlparse(url).netloc.lower() if url else ""
    if "amazon." in host or any(host == d or host.endswith(f".{d}") for d in AMAZON_SHORT_DOMAINS):
        return "Amazon"
    if "flipkart." in host or host in {"fkrt.it", "fkrt.co", "fktr.in"}:
        return "Flipkart"
    if "meesho." in host:
        return "Meesho"

    t_low = (text or "").lower()
    m = re.search(r"store\s*:\s*([a-z0-9 &]+)", t_low)
    if m:
        st = m.group(1).strip()
        if "amazon" in st:
            return "Amazon"
        if "flipkart" in st:
            return "Flipkart"
        if "meesho" in st:
            return "Meesho"
    if "amazon" in channel.lower() or "amzaff.in" in t_low or "amzn" in t_low:
        return "Amazon"
    if "flipkart" in t_low or "flipkart" in channel.lower():
        return "Flipkart"
    if "meesho" in t_low:
        return "Meesho"
    return "Partner Store"


def _build_store_search_url(store: str, title: str) -> str:
    from urllib.parse import quote_plus

    q = quote_plus((title or "trending deals").strip())
    sl = store.lower()
    if "flipkart" in sl:
        return f"https://www.flipkart.com/search?q={q}"
    if "meesho" in sl:
        return f"https://www.meesho.com/search?q={q}"
    return build_amazon_search_url(title, AMAZON_TAG)


def _apply_affiliate_rules(
    raw_url: str,
    title: str,
    store: str,
    resolve_shortlinks: bool = True,
) -> dict[str, Any]:
    """Enforce Amazon tag=worthit07e-21 and flag foreign EarnKaro/shortener links."""
    original_url = clean_optional_url(raw_url)
    is_foreign = is_foreign_affiliate_url(original_url)
    expanded_url = ""
    if resolve_shortlinks and original_url:
        host = urlparse(original_url).netloc.lower()
        if is_foreign or any(host == d or host.endswith(f".{d}") for d in AMAZON_SHORT_DOMAINS):
            expanded = _resolve_redirect(original_url, timeout=4.5)
            if expanded:
                expanded_url = expanded

    candidate = expanded_url or original_url
    final_store = _detect_store("", candidate, "") if expanded_url else store
    if final_store == "Partner Store":
        final_store = store

    amazon_url, amazon_link_mode = enforce_amazon_in_url(
        candidate if final_store == "Amazon" else "",
        title=title,
        tag=AMAZON_TAG,
        resolve_shortlinks=False,
    )
    earnkaro_url = ""
    flipkart_url = ""
    other_store_url = ""
    needs_earnkaro_convert = False

    if final_store == "Amazon":
        primary_url = amazon_url
        source_network = "amazon_direct" if amazon_link_mode in {"direct_dp", "resolved", "amazon_in"} else "search_fallback"
        if amazon_link_mode == "direct_dp" and expanded_url:
            amazon_link_mode = "resolved"
            source_network = "amazon_direct"
    else:
        def _is_shortener_host(u: str) -> bool:
            if not u:
                return False
            from config import FOREIGN_AFFILIATE_DOMAINS
            h = urlparse(u).netloc.lower().split(":", 1)[0]
            return any(h == d or h.endswith(f".{d}") for d in FOREIGN_AFFILIATE_DOMAINS)

        def _unwrap_merchant_url(u: str) -> str:
            """If u is a tracking redirect carrying ?dl=<merchant_url>, extract the clean merchant URL."""
            from urllib.parse import parse_qs, unquote
            if not u:
                return ""
            qs = parse_qs(urlparse(u).query)
            for key in ("dl", "url", "dest", "redirect", "target"):
                vals = qs.get(key)
                if vals:
                    cand = unquote(vals[0]).strip()
                    if cand.startswith(("http://", "https://")) and not _is_shortener_host(cand):
                        return strip_affiliate_tracking(cand)
            return ""

        clean_direct = ""
        if expanded_url and not _is_shortener_host(expanded_url):
            clean_direct = strip_affiliate_tracking(expanded_url)
        elif expanded_url:
            clean_direct = _unwrap_merchant_url(expanded_url)
        if not clean_direct and original_url and not _is_shortener_host(original_url):
            clean_direct = strip_affiliate_tracking(original_url)
        elif not clean_direct and original_url:
            clean_direct = _unwrap_merchant_url(original_url)

        # Optional EarnKaro API hook (returns None cleanly when unconfigured)
        converted = convert_to_earnkaro(clean_direct or original_url)
        valid_ek = clean_earnkaro_url(converted) if converted else ""

        if valid_ek:
            earnkaro_url = valid_ek
            primary_url = valid_ek
            source_network = "earnkaro_profit"
            needs_earnkaro_convert = False
        elif is_foreign:
            # Never blindly repost someone else's affiliate code as ours
            needs_earnkaro_convert = True
            primary_url = clean_direct or ""
            source_network = "flipkart_link" if final_store == "Flipkart" and clean_direct else "needs_convert"
            if not primary_url and final_store in {"Flipkart", "Meesho"}:
                primary_url = _build_store_search_url(final_store, title)
        else:
            primary_url = clean_direct or _build_store_search_url(final_store, title)
            source_network = "flipkart_link" if final_store == "Flipkart" and clean_direct else "search_fallback"
            needs_earnkaro_convert = True if final_store in {"Flipkart", "Meesho"} else False

        if final_store == "Flipkart":
            flipkart_url = clean_direct
        else:
            other_store_url = clean_direct

    return {
        "primary_store": final_store,
        "primary_url": primary_url,
        "amazon_url": amazon_url,
        "amazon_link_mode": amazon_link_mode,
        "flipkart_url": flipkart_url,
        "other_store_url": other_store_url,
        "earnkaro_url": earnkaro_url,
        "raw_url": original_url,
        "source_network": source_network,
        "needs_earnkaro_convert": needs_earnkaro_convert,
    }


def _extract_items_from_post(
    raw_text: str,
    links: list[str],
    image_url: Optional[str],
    channel: str,
    post_id: str,
) -> list[dict[str, Any]]:
    """Parse either a single-deal post or a multi-deal list post into raw deal candidates."""
    cleaned_links = [
        l for l in links
        if l.startswith(("http://", "https://")) and "t.me/" not in l.lower()
    ]
    if not cleaned_links:
        cleaned_links = _URL_RE.findall(raw_text)
        cleaned_links = [l.rstrip(".,)") for l in cleaned_links if "t.me/" not in l.lower()]
    if not cleaned_links:
        return []

    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]

    # Detect multi-deal list posts (multiple external links separated by titles/prices)
    items: list[dict[str, Any]] = []
    if len(cleaned_links) >= 2:
        chunk_lines: list[str] = []
        seen_link_idx = 0
        for ln in lines:
            if _NOISE_LINE_RE.search(ln):
                # If a line contains an external URL, flush current chunk
                url_hits = [u.rstrip(".,)") for u in _URL_RE.findall(ln) if "t.me/" not in u.lower()]
                if not url_hits:
                    continue
            has_short_url = bool(
                re.search(r"(?:https?://\S+|(?:amzaff\.in|amzn-to\.co|bitli\.in|bitl\.in|ekaro\.in|fkrt\.it)/\S+)", ln, re.I)
            )
            if has_short_url and seen_link_idx < len(cleaned_links):
                block_text = "\n".join(chunk_lines)
                price, mrp = _extract_prices(block_text)
                title_line = _pick_title_line(chunk_lines)
                if title_line and price > 0:
                    items.append(
                        {
                            "title": title_line,
                            "price": price,
                            "mrp": mrp,
                            "url": cleaned_links[seen_link_idx],
                            "image_url": image_url if seen_link_idx == 0 else None,
                            "source_channel": f"@{channel}",
                            "source_post": post_id,
                            "context": block_text,
                        }
                    )
                seen_link_idx += 1
                chunk_lines = []
            else:
                chunk_lines.append(ln)
        if items:
            return items

    # Single-deal post fallback
    price, mrp = _extract_prices(raw_text)
    title_line = _pick_title_line(lines)
    if not title_line or price <= 0:
        return []
    return [
        {
            "title": title_line,
            "price": price,
            "mrp": mrp,
            "url": cleaned_links[0],
            "image_url": image_url,
            "source_channel": f"@{channel}",
            "source_post": post_id,
            "context": raw_text,
        }
    ]


def _pick_title_line(lines: list[str]) -> str:
    """Select the first meaningful product title line from post lines."""
    for ln in lines:
        if _NOISE_LINE_RE.search(ln):
            continue
        cleaned = _clean_title(ln)
        if len(cleaned) < 6:
            continue
        if _SKIP_TITLE_RE.match(cleaned):
            continue
        if re.match(r"^(?:₹|rs\.?|\d[\d,\s|]*$)", cleaned, re.I):
            continue
        return cleaned
    return ""


SOURCE_CHOICES = ("auto", "t.me", "direct", "telegram.me", "telegram.dog", "mirror", "proxy")


def _normalize_mirror_url(mirror_base: str, channel: str) -> str:
    base = (mirror_base or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/s"):
        return f"{base}/{channel}"
    return f"{base}/s/{channel}"


def _build_preview_candidates(
    channel: str,
    source: str = "auto",
    mirror_base: str = TELEGRAM_MIRROR_BASE,
    proxy_url: str = SCRAPE_PROXY_URL,
) -> list[tuple[str, str, Optional[dict[str, str]]]]:
    """Return ordered (label, request_url, proxies) candidates without disabling SSL verification."""
    ch = channel.strip().lstrip("@")
    src = (source or "auto").strip().lower()
    mirror_url = _normalize_mirror_url(mirror_base, ch)
    direct_url = f"https://t.me/s/{ch}"

    def _proxy_candidate(target_url: str) -> tuple[str, str, Optional[dict[str, str]]]:
        p = (proxy_url or "").strip()
        if "{url}" in p:
            formatted = p.format(url=quote(target_url, safe=""))
            host = urlparse(formatted).netloc or "proxy"
            return f"proxy:{host}", formatted, None
        host = urlparse(p).netloc or "proxy"
        return f"proxy:{host}", target_url, {"http": p, "https": p}

    if src in {"t.me", "direct"}:
        return [("t.me", direct_url, None)]
    if src == "telegram.me":
        return [("telegram.me", f"https://telegram.me/s/{ch}", None)]
    if src == "telegram.dog":
        return [("telegram.dog", f"https://telegram.dog/s/{ch}", None)]
    if src == "mirror":
        if not mirror_url:
            raise ValueError("TELEGRAM_MIRROR_BASE is not set (use .env or --mirror-base).")
        host = urlparse(mirror_url).netloc or "mirror"
        return [(f"mirror:{host}", mirror_url, None)]
    if src == "proxy":
        if not (proxy_url or "").strip():
            raise ValueError("SCRAPE_PROXY_URL is not set (use .env or --proxy-url).")
        return [_proxy_candidate(direct_url)]

    # Default: auto fallback across official alternate hosts, then configured mirror, then proxy
    candidates: list[tuple[str, str, Optional[dict[str, str]]]] = [
        (urlparse(base).netloc, f"{base.rstrip('/')}/s/{ch}", None) for base in TELEGRAM_PREVIEW_HOSTS
    ]
    if mirror_url:
        host = urlparse(mirror_url).netloc or "mirror"
        candidates.append((f"mirror:{host}", mirror_url, None))
    if (proxy_url or "").strip():
        candidates.append(_proxy_candidate(direct_url))
    return candidates


def _fetch_preview_html(
    channel: str,
    source: str = "auto",
    mirror_base: str = TELEGRAM_MIRROR_BASE,
    proxy_url: str = SCRAPE_PROXY_URL,
    timeout: float = 15.0,
) -> tuple[str, str]:
    """Fetch public Telegram preview HTML using ordered fallbacks with strict SSL (verify=True).

    Returns (html_text, preview_host_label).
    """
    candidates = _build_preview_candidates(
        channel=channel,
        source=source,
        mirror_base=mirror_base,
        proxy_url=proxy_url,
    )
    errors: list[str] = []

    for label, target_url, proxies in candidates:
        try:
            resp = requests.get(
                target_url,
                timeout=timeout,
                headers={"User-Agent": USER_AGENT},
                proxies=proxies,
                verify=True,
            )
            resp.raise_for_status()
            return resp.text, label
        except requests.exceptions.SSLError as exc:
            errors.append(f"{label} (SSL error: {exc})")
        except requests.exceptions.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else "?"
            errors.append(f"{label} (HTTP {code})")
            # Retry on ISP blocks / rate limits / server errors; surface 404 directly
            if code not in {403, 429, 451} and not (isinstance(code, int) and code >= 500):
                raise
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            errors.append(f"{label} ({type(exc).__name__}: {exc})")

    raise RuntimeError(
        f"All preview hosts failed for @{channel.strip().lstrip('@')}: " + " | ".join(errors)
    )


def fetch_channel_deals(
    channel: str,
    limit: int = 10,
    timeout: float = 15.0,
    source: str = "auto",
    mirror_base: str = TELEGRAM_MIRROR_BASE,
    proxy_url: str = SCRAPE_PROXY_URL,
) -> list[dict[str, Any]]:
    """Fetch and parse raw deal candidates from a public Telegram web preview."""
    if BeautifulSoup is None:
        raise RuntimeError(
            "beautifulsoup4 is required for scrape_deals.py. Install it with: pip install beautifulsoup4"
        )
    ch = channel.strip().lstrip("@")
    html_text, preview_host = _fetch_preview_html(
        channel=ch,
        source=source,
        mirror_base=mirror_base,
        proxy_url=proxy_url,
        timeout=timeout,
    )

    soup = BeautifulSoup(html_text, "html.parser")
    og_img_el = soup.select_one('meta[property="og:image"]')
    og_image = clean_optional_url(og_img_el.get("content")) if og_img_el else ""
    if og_image and "telegram.org/img" in og_image:
        og_image = ""

    wraps = soup.select(".tgme_widget_message_wrap")
    if not wraps:
        return []

    raw_items: list[dict[str, Any]] = []
    # Walk newest posts first
    for wrap in reversed(wraps):
        msg = wrap.select_one(".tgme_widget_message")
        post_id = str(msg.get("data-post") or "") if msg else ""
        text_el = wrap.select_one(".tgme_widget_message_text")
        if not text_el:
            continue
        raw_text = text_el.get_text("\n", strip=True)
        links = [a.get("href", "").strip() for a in text_el.select("a[href]")]

        # Extract post photo (never invent fake URLs)
        image_url: Optional[str] = None
        photo_el = wrap.select_one(".tgme_widget_message_photo_wrap")
        if photo_el and photo_el.get("style"):
            m = _PHOTO_URL_RE.search(photo_el["style"])
            if m:
                image_url = m.group(1)
        if not image_url and og_image:
            image_url = og_image

        extracted = _extract_items_from_post(raw_text, links, image_url, ch, post_id)
        for item in extracted:
            item["preview_host"] = preview_host
            raw_items.append(item)
            if len(raw_items) >= limit:
                return raw_items
    return raw_items


def fetch_existing_supabase_index(
    supabase_url: str = SUPABASE_URL,
    api_key: str = SUPABASE_KEY,
    table: str = SUPABASE_TABLE,
    timeout: float = 15.0,
) -> tuple[set[str], set[str]]:
    """Fetch existing normalized URLs and titles from ALL statuses in Supabase for dedup."""
    if not supabase_url or not api_key:
        return set(), set()
    headers = build_supabase_headers(api_key)
    endpoint = f"{supabase_url}/rest/v1/{table}?select=title,amazon_url,flipkart_url,other_store_url,status&limit=500"
    resp = requests.get(endpoint, headers=headers, timeout=timeout)
    resp.raise_for_status()
    rows = resp.json() if isinstance(resp.json(), list) else []

    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for row in rows:
        t = _norm_title_key(str(row.get("title") or ""))
        if t:
            seen_titles.add(t)
        for col in ("amazon_url", "flipkart_url", "other_store_url"):
            u = _norm_url_key(str(row.get(col) or ""))
            if u:
                seen_urls.add(u)
    return seen_urls, seen_titles


def scrape_channels(
    channels: Optional[list[str]] = None,
    per_channel: int = 8,
    resolve_shortlinks: bool = True,
    dedup_supabase: bool = True,
    source: str = "auto",
    mirror_base: str = TELEGRAM_MIRROR_BASE,
    proxy_url: str = SCRAPE_PROXY_URL,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Scrape configured public Telegram channels and return (fresh_deals, skipped)."""
    targets = channels if channels else SCRAPE_CHANNELS
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    skipped: list[dict[str, str]] = []

    if dedup_supabase:
        try:
            seen_urls, seen_titles = fetch_existing_supabase_index()
        except Exception as exc:
            skipped.append({"title": "(supabase-dedup)", "reason": f"dedup fetch warning: {exc}"})

    fresh: list[dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for ch in targets:
        try:
            raw_items = fetch_channel_deals(
                ch,
                limit=per_channel,
                source=source,
                mirror_base=mirror_base,
                proxy_url=proxy_url,
            )
            if not raw_items:
                skipped.append({"title": f"@{ch}", "reason": "no public web preview deals found"})
                continue
        except Exception as exc:
            skipped.append({"title": f"@{ch}", "reason": f"scrape failed: {exc}"})
            continue

        for item in raw_items:
            title = item["title"]
            blocked, reason = is_blocked_deal(title)
            if blocked:
                skipped.append({"title": title, "reason": reason})
                continue

            t_key = _norm_title_key(title)
            if t_key in seen_titles:
                skipped.append({"title": title, "reason": "duplicate title"})
                continue

            detected_store = _detect_store(item["context"], item["url"], ch)
            aff = _apply_affiliate_rules(
                item["url"],
                title=title,
                store=detected_store,
                resolve_shortlinks=resolve_shortlinks,
            )

            u_key = _norm_url_key(aff["primary_url"])
            raw_key = _norm_url_key(aff["raw_url"])
            if (u_key and u_key in seen_urls and "/s" not in aff["primary_url"]) or (raw_key and raw_key in seen_urls):
                skipped.append({"title": title, "reason": "duplicate URL"})
                continue

            price = int(item["price"])
            mrp = int(item["mrp"]) if item["mrp"] > price else 0
            disc = calc_discount_pct(price, mrp)
            store = aff["primary_store"]

            deal: dict[str, Any] = {
                "id": f"scraped-{slugify(title, 36)}-{price}",
                "slug": slugify(title),
                "title": title,
                "category": "General",
                "primary_store": store,
                "source_network": aff["source_network"],
                "price": price,
                "mrp": mrp,
                "savings": max(0, mrp - price) if mrp > price else 0,
                "discount_pct": disc,
                "amazon_price": price if store == "Amazon" else 0,
                "amazon_url": aff["amazon_url"],
                "amazon_link_mode": aff["amazon_link_mode"],
                "raw_amazon_url": aff["raw_url"] if store == "Amazon" else "",
                "flipkart_price": price if store == "Flipkart" else 0,
                "flipkart_url": aff["flipkart_url"],
                "other_store_name": store if store not in {"Amazon", "Flipkart"} else "",
                "other_store_price": price if store not in {"Amazon", "Flipkart"} else 0,
                "other_store_url": aff["other_store_url"],
                "earnkaro_url": aff["earnkaro_url"],
                "primary_url": aff["primary_url"],
                "primary_url_utm": append_utm_params(aff["primary_url"]),
                "raw_url": aff["raw_url"],
                "needs_earnkaro_convert": aff["needs_earnkaro_convert"],
                "image_url": item["image_url"] or "",
                "source_channel": item["source_channel"],
                "source_post": item["source_post"],
                "preview_host": item.get("preview_host", ""),
                "status": "pending",
                "created_at": now_iso,
            }
            fresh.append(deal)
            if t_key:
                seen_titles.add(t_key)
            if u_key and "/s" not in aff["primary_url"]:
                seen_urls.add(u_key)
            if raw_key:
                seen_urls.add(raw_key)

    return fresh, skipped


def insert_pending_to_supabase(
    deals: list[dict[str, Any]],
    supabase_url: str = SUPABASE_URL,
    api_key: str = SUPABASE_KEY,
    table: str = SUPABASE_TABLE,
    timeout: float = 15.0,
) -> tuple[int, list[str]]:
    """Insert scraped deals into Supabase with status='pending'. Schema-safe for earnkaro_url."""
    if not deals:
        return 0, []
    if not supabase_url or not api_key:
        return 0, ["Missing SUPABASE_URL or SUPABASE_KEY."]

    headers = build_supabase_headers(api_key, prefer="return=representation")
    endpoint = f"{supabase_url}/rest/v1/{table}"
    inserted = 0
    errors: list[str] = []
    include_earnkaro_col = True

    for deal in deals:
        row: dict[str, Any] = {
            "title": deal["title"],
            "status": "pending",
            "mrp": deal["mrp"] or None,
            "amazon_price": deal["amazon_price"],
            "amazon_url": deal["amazon_url"],
            "flipkart_price": deal["flipkart_price"],
            "flipkart_url": deal["flipkart_url"] or None,
            "other_store_name": deal["other_store_name"] or None,
            "other_store_price": deal["other_store_price"] or None,
            "other_store_url": deal["other_store_url"] or None,
            "image_url": deal["image_url"] or None,
        }
        if include_earnkaro_col and deal.get("earnkaro_url"):
            row["earnkaro_url"] = deal["earnkaro_url"]

        try:
            resp = requests.post(endpoint, headers=headers, json=row, timeout=timeout)
            # Gracefully retry without earnkaro_url if the column hasn't been added yet
            if resp.status_code == 400 and "earnkaro_url" in resp.text and "earnkaro_url" in row:
                include_earnkaro_col = False
                row.pop("earnkaro_url", None)
                resp = requests.post(endpoint, headers=headers, json=row, timeout=timeout)

            if resp.status_code in {200, 201}:
                inserted += 1
                try:
                    created = resp.json()
                    if isinstance(created, list) and created and created[0].get("id"):
                        deal["id"] = str(created[0]["id"])
                except Exception:
                    pass
            else:
                errors.append(f"{deal['title'][:36]}: HTTP {resp.status_code} ({resp.text[:140]})")
                if resp.status_code in {401, 403}:
                    errors.append("Tip: set SUPABASE_KEY (service_role) in Termux .env to allow pending inserts.")
                    break
        except Exception as exc:
            errors.append(f"{deal['title'][:36]}: {exc}")

    return inserted, errors


def save_pending_queue(deals: list[dict[str, Any]], path: Path = PENDING_QUEUE_JSON) -> Path:
    ensure_dirs()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "amazon_tag": AMAZON_TAG,
        "count": len(deals),
        "deals": deals,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _print_report(
    deals: list[dict[str, Any]],
    skipped: list[dict[str, str]],
    saved_path: Optional[Path],
    inserted: int,
    errors: list[str],
) -> None:
    mode = "SAVED (pending)" if saved_path else "DRY-RUN"
    print(f"=== We Worthit Live Channel Scraper ({mode}) ===")
    print(f"Fresh deals found: {len(deals)} | Skipped/warnings: {len(skipped)}")
    for i, d in enumerate(deals, 1):
        mrp_part = f" / MRP {format_inr(d['mrp'])} ({d['discount_pct']}% OFF)" if d["mrp"] > d["price"] else ""
        ek_flag = " [NEEDS EARNKARO CONVERT]" if d["needs_earnkaro_convert"] else ""
        print(f"{i}. [{d['primary_store']}] {d['title']} — {format_inr(d['price'])}{mrp_part}{ek_flag}")
        print(f"   Channel: {d['source_channel']} ({d.get('preview_host') or 't.me'}) | Network: {d['source_network']} | Image: {'YES' if d['image_url'] else 'none'}")
        print(f"   Primary URL: {d['primary_url']}")
        if d["primary_store"] == "Amazon":
            print(f"   Amazon.in ({d['amazon_link_mode']}): {d['amazon_url']}")
        if d["raw_url"] and d["raw_url"] != d["primary_url"]:
            print(f"   Original (not reposted): {d['raw_url']}")
    if skipped:
        print(f"\nSkipped ({len(skipped)}):")
        for s in skipped[:15]:
            print(f"  - {s['title']}: {s['reason']}")
        if len(skipped) > 15:
            print(f"  ... +{len(skipped) - 15} more")
    if saved_path:
        print(f"\nSaved pending queue to: {saved_path}")
        print(f"Inserted into Supabase (status='pending'): {inserted}/{len(deals)}")
        for err in errors:
            print(f"  [SUPABASE] {err}")
    else:
        print("\n[DRY-RUN] No Supabase inserts or files written. Re-run with --save to queue as pending.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape fresh deals from public Telegram web previews.")
    parser.add_argument("--channels", type=str, help="Comma-separated channel usernames (no @).")
    parser.add_argument("--per-channel", type=int, default=8, help="Max raw items to inspect per channel.")
    parser.add_argument(
        "--source",
        type=str,
        default="auto",
        choices=SOURCE_CHOICES,
        help="Telegram preview host strategy (default: auto fallback across t.me -> telegram.me -> telegram.dog -> mirror -> proxy).",
    )
    parser.add_argument(
        "--mirror-base",
        type=str,
        default=TELEGRAM_MIRROR_BASE,
        help="Optional mirror base URL (defaults to TELEGRAM_MIRROR_BASE in .env).",
    )
    parser.add_argument(
        "--proxy-url",
        type=str,
        default=SCRAPE_PROXY_URL,
        help="Optional HTTP/HTTPS/SOCKS proxy URL or {url} template (defaults to SCRAPE_PROXY_URL in .env).",
    )
    parser.add_argument("--no-resolve", action="store_true", help="Skip expanding shortlinks over HTTP.")
    parser.add_argument("--no-dedup", action="store_true", help="Skip Supabase duplicate check.")
    parser.add_argument("--output", type=Path, default=PENDING_QUEUE_JSON, help="Path to write pending queue JSON.")
    parser.add_argument("--save", action="store_true", help="Insert fresh deals as status='pending' and save queue JSON.")
    parser.add_argument("--dry-run", action="store_true", help="Preview only (default unless --save is passed).")
    args = parser.parse_args()

    channels = [c.strip().lstrip("@") for c in args.channels.split(",") if c.strip()] if args.channels else None
    try:
        deals, skipped = scrape_channels(
            channels=channels,
            per_channel=args.per_channel,
            resolve_shortlinks=not args.no_resolve,
            dedup_supabase=not args.no_dedup,
            source=args.source,
            mirror_base=args.mirror_base,
            proxy_url=args.proxy_url,
        )
    except Exception as exc:
        print(f"Scraper error: {exc}", file=sys.stderr)
        return 1

    saved_path: Optional[Path] = None
    inserted = 0
    errors: list[str] = []
    if args.save and not args.dry_run:
        inserted, errors = insert_pending_to_supabase(deals)
        saved_path = save_pending_queue(deals, path=args.output)

    _print_report(deals, skipped, saved_path, inserted, errors)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
