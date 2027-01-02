"""Shared configuration, URL hygiene, and font utilities for We Worthit / @AffordZone."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"
ASSETS_IMAGES_DIR = ASSETS_DIR / "images"
ASSETS_AUDIO_DIR = ASSETS_DIR / "audio"
STATE_DIR = BASE_DIR / "state"
OUTPUT_DIR = BASE_DIR / "output"
REELS_DIR = OUTPUT_DIR / "reels"

DEFAULT_DEALS_JSON = OUTPUT_DIR / "deals.json"
PENDING_QUEUE_JSON = OUTPUT_DIR / "pending_queue.json"
APPROVED_QUEUE_JSON = OUTPUT_DIR / "approved_queue.json"
POSTED_STATE_FILE = STATE_DIR / "posted_telegram.json"

if load_dotenv is not None:
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file)

# Public Supabase config already published in index.html (RLS-protected read-only access)
SUPABASE_URL = os.getenv("SUPABASE_URL", "https://herobwdsogzskvsnztni.supabase.co").strip().rstrip("/")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "sb_publishable_M8nEouS6btzsc1qElfx4kg_XDTXm-jQ").strip()
# Optional write key (Termux .env only; never commit or print!)
SUPABASE_KEY = (os.getenv("SUPABASE_KEY") or SUPABASE_ANON_KEY).strip()
SUPABASE_TABLE = os.getenv("SUPABASE_TABLE", "deals").strip()

# Affiliate & branding defaults
AMAZON_TAG = os.getenv("AMAZON_TAG", "worthit07e-21").strip()
SITE_URL = os.getenv("SITE_URL", "https://mannmenister-4u.github.io/we-worthit/").strip()
BRAND_NAME = os.getenv("BRAND_NAME", "We Worthit").strip()

# Telegram defaults (TELEGRAM_CHANNEL = public handle; TELEGRAM_CHAT_ID = API target)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_BOT_HANDLE = os.getenv("TELEGRAM_BOT_HANDLE", "@AffordZone_bot").strip()
TELEGRAM_CHANNEL = os.getenv("TELEGRAM_CHANNEL", "@AffordZone").strip()
TELEGRAM_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or TELEGRAM_CHANNEL).strip()

# EarnKaro defaults (optional referral URL is NEVER injected into deal CTA buttons)
EARNKARO_REFERRAL_URL = os.getenv("EARNKARO_REFERRAL_URL", "").strip()
EARNKARO_API_KEY = os.getenv("EARNKARO_API_KEY", "").strip()
_raw_ek_domains = os.getenv("EARNKARO_DOMAINS", "earnkaro.com,ekaro.in,fktr.in")
EARNKARO_DOMAINS = tuple(
    d.strip().lower().lstrip(".")
    for d in _raw_ek_domains.split(",")
    if d.strip()
)

# Public Telegram channels for scrape_deals.py (no login required)
_raw_channels = os.getenv(
    "SCRAPE_CHANNELS",
    "realearnkaro,amazonindiaassociates,flipkartloots,dealzonloot",
)
SCRAPE_CHANNELS = [c.strip().lstrip("@") for c in _raw_channels.split(",") if c.strip()]
TELEGRAM_PREVIEW_HOSTS = ("https://t.me", "https://telegram.me", "https://telegram.dog")
TELEGRAM_MIRROR_BASE = os.getenv("TELEGRAM_MIRROR_BASE", "").strip().rstrip("/")
SCRAPE_PROXY_URL = os.getenv("SCRAPE_PROXY_URL", "").strip()

# Known third-party affiliate/shortener domains that must NOT be reposted blindly as ours
FOREIGN_AFFILIATE_DOMAINS = (
    "ekaro.in",
    "earnkaro.com",
    "fktr.in",
    "fkrt.it",
    "fkrt.co",
    "bit.ly",
    "bitli.in",
    "bitl.in",
    "amzn-to.co",
    "amzaff.in",
    "tinyurl.com",
    "cutt.ly",
    "shorturl.at",
    "wishlink.com",
    "spoo.me",
    "linkredirect.in",
    "earningshub.co",
    "clnk.in",
    "cuelinks.com",
    "earnpe.in",
    "paisawapas.com",
    "cashkaro.com",
    "hypd.store",
    "myntr.it",
)
AMAZON_SHORT_DOMAINS = ("amzn.in", "amzn.to", "amzn-to.co", "amzaff.in")

# Blocked product title substrings (case-insensitive)
_raw_blocked = os.getenv("BLOCKED_TITLE_PATTERNS", "test product,sample product,dummy,do not post")
BLOCKED_TITLE_PATTERNS = [p.strip().lower() for p in _raw_blocked.split(",") if p.strip()]

_ASIN_RE = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE)


def ensure_dirs() -> None:
    """Ensure local pipeline directories exist."""
    for d in (ASSETS_IMAGES_DIR, ASSETS_AUDIO_DIR, STATE_DIR, OUTPUT_DIR, REELS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def slugify(text: str, max_len: int = 48) -> str:
    """Create a filesystem-safe lowercase slug."""
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "deal").strip().lower()).strip("-")
    if not s:
        s = "deal"
    return s[:max_len].strip("-") or "deal"


def format_inr(amount: float | int | None) -> str:
    """Format a number in Indian rupee notation (e.g., 1299 -> ₹1,299, 105000 -> ₹1,05,000)."""
    if amount is None:
        return ""
    try:
        n = int(round(float(amount)))
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    s = str(n)
    if len(s) <= 3:
        return f"₹{s}"
    last3 = s[-3:]
    rest = s[:-3]
    groups = []
    while len(rest) > 2:
        groups.insert(0, rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.insert(0, rest)
    return f"₹{','.join(groups)},{last3}"


def calc_discount_pct(price: float | int | None, mrp: float | int | None) -> int:
    """Calculate integer percentage discount when both price and MRP are valid."""
    try:
        p = float(price or 0)
        m = float(mrp or 0)
    except (TypeError, ValueError):
        return 0
    if p <= 0 or m <= p:
        return 0
    return int(round(((m - p) / m) * 100))


def is_blocked_deal(title: str, blocked_patterns: Optional[list[str]] = None) -> tuple[bool, str]:
    """Check whether a deal title matches a blocked pattern."""
    patterns = BLOCKED_TITLE_PATTERNS if blocked_patterns is None else blocked_patterns
    t = (title or "").strip().lower()
    if not t:
        return True, "empty title"
    for pat in patterns:
        if pat and pat in t:
            return True, f"matched blocked pattern '{pat}'"
    return False, ""


def build_amazon_search_url(title: str, tag: str = AMAZON_TAG) -> str:
    """Build a strictly amazon.in search URL with the configured affiliate tag."""
    q = quote_plus((title or "trending gadgets").strip())
    return f"https://www.amazon.in/s?k={q}&tag={tag}"


def _with_amazon_in_tag(url: str, tag: str = AMAZON_TAG) -> str:
    """Normalize an amazon.in URL to https://www.amazon.in/... with tag strictly applied."""
    parsed = urlparse(url)
    # Canonicalize product links to /dp/<ASIN>?tag=...
    m = _ASIN_RE.search(parsed.path or "")
    if m:
        asin = m.group(1).upper()
        return f"https://www.amazon.in/dp/{asin}?{urlencode({'tag': tag})}"

    query_pairs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False) if k.lower() != "tag"]
    query_pairs.append(("tag", tag))
    host = parsed.netloc.lower()
    if not host.endswith("amazon.in"):
        host = "www.amazon.in"
    elif host == "amazon.in":
        host = "www.amazon.in"
    return urlunparse(("https", host, parsed.path or "/", "", urlencode(query_pairs), ""))


def _resolve_redirect(url: str, timeout: float = 6.0) -> Optional[str]:
    """Best-effort redirect expansion for short links like amzn.in."""
    try:
        import requests

        resp = requests.head(
            url,
            allow_redirects=True,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; WeWorthitPipeline/1.0)"},
        )
        if resp.status_code < 400 and resp.url:
            return resp.url
        resp = requests.get(
            url,
            allow_redirects=True,
            timeout=timeout,
            stream=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; WeWorthitPipeline/1.0)"},
        )
        resp.close()
        if resp.status_code < 400 and resp.url:
            return resp.url
    except Exception:
        return None
    return None


def enforce_amazon_in_url(
    raw_url: Optional[str],
    title: str,
    tag: str = AMAZON_TAG,
    resolve_shortlinks: bool = False,
) -> tuple[str, str]:
    """Return (strict_amazon_in_tagged_url, link_mode).

    link_mode is one of:
      - 'direct_dp'    : canonicalized amazon.in/dp/ASIN?tag=...
      - 'amazon_in'    : existing amazon.in URL with tag enforced
      - 'resolved'     : expanded from amzn.in shortlink to tagged amazon.in
      - 'search_fallback': generated amazon.in/s?k=...&tag=... (used when raw URL is
                           empty, non-amazon.in like amazon.com, or unresolved shortlink)
    """
    raw = (raw_url or "").strip()
    if not raw or raw in {"-", "#"} or not raw.lower().startswith(("http://", "https://")):
        return build_amazon_search_url(title, tag), "search_fallback"

    parsed = urlparse(raw)
    host = parsed.netloc.lower()

    if host == "amazon.in" or host.endswith(".amazon.in"):
        out = _with_amazon_in_tag(raw, tag)
        mode = "direct_dp" if "/dp/" in out else "amazon_in"
        return out, mode

    if any(host == d or host.endswith(f".{d}") for d in AMAZON_SHORT_DOMAINS) and resolve_shortlinks:
        resolved = _resolve_redirect(raw)
        if resolved:
            rhost = urlparse(resolved).netloc.lower()
            if rhost == "amazon.in" or rhost.endswith(".amazon.in"):
                return _with_amazon_in_tag(resolved, tag), "resolved"

    # Strictly keep all Amazon URLs on amazon.in with the affiliate tag
    return build_amazon_search_url(title, tag), "search_fallback"


def clean_optional_url(raw_url: Optional[str]) -> str:
    """Return a valid http(s) URL or empty string."""
    raw = (raw_url or "").strip()
    if not raw or raw in {"-", "#"}:
        return ""
    if raw.lower().startswith(("http://", "https://")):
        return raw
    return ""


def is_earnkaro_url(url: Optional[str], allowed_domains: tuple[str, ...] = EARNKARO_DOMAINS) -> bool:
    """Return True if url is an http(s) URL hosted on an allowlisted EarnKaro domain."""
    raw = clean_optional_url(url)
    if not raw:
        return False
    host = urlparse(raw).netloc.lower().split(":", 1)[0]
    if not host or "amazon." in host or "amzn." in host:
        return False
    return any(host == d or host.endswith(f".{d}") for d in allowed_domains)


def clean_earnkaro_url(raw_url: Optional[str], allowed_domains: tuple[str, ...] = EARNKARO_DOMAINS) -> str:
    """Validate and return an allowlisted EarnKaro Profit Link URL, or empty string."""
    raw = clean_optional_url(raw_url)
    if not raw:
        return ""
    return raw if is_earnkaro_url(raw, allowed_domains=allowed_domains) else ""


def is_foreign_affiliate_url(url: Optional[str]) -> bool:
    """Return True if url uses a known third-party affiliate/shortener domain or foreign tag."""
    raw = clean_optional_url(url)
    if not raw:
        return False
    parsed = urlparse(raw)
    host = parsed.netloc.lower().split(":", 1)[0]
    if any(host == d or host.endswith(f".{d}") for d in FOREIGN_AFFILIATE_DOMAINS):
        return True
    q = {k.lower(): v for k, v in parse_qsl(parsed.query, keep_blank_values=False)}
    if "tag" in q and q["tag"].strip().lower() != AMAZON_TAG.lower():
        return True
    if any(k in q for k in ("affid", "affextparam1", "affextparam2", "linkcode", "ascsubtag")):
        return True
    return False


_FOREIGN_QUERY_KEYS = frozenset(
    {
        "tag",
        "linkcode",
        "linkid",
        "ascsubtag",
        "creative",
        "creativeasin",
        "ref",
        "ref_",
        "affid",
        "affextparam1",
        "affextparam2",
        "cmpid",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "psc",
        "th",
    }
)


def strip_affiliate_tracking(url: Optional[str]) -> str:
    """Remove foreign affiliate/UTM query params from a direct store URL."""
    raw = clean_optional_url(url)
    if not raw:
        return ""
    parsed = urlparse(raw)
    clean_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _FOREIGN_QUERY_KEYS
    ]
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", urlencode(clean_pairs), ""))


def build_supabase_headers(api_key: str, prefer: Optional[str] = None) -> dict[str, str]:
    """Build PostgREST headers supporting both sb_publishable_ keys and legacy JWT keys."""
    headers = {
        "apikey": api_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if api_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {api_key}"
    if prefer:
        headers["Prefer"] = prefer
    return headers


def convert_to_earnkaro(url: str) -> Optional[str]:
    """Optional plug-in hook for converting non-Amazon URLs via EarnKaro API.

    Returns an allowlisted EarnKaro Profit Link string when EARNKARO_API_KEY is
    configured and conversion succeeds; otherwise returns None cleanly.
    """
    if not EARNKARO_API_KEY:
        return None
    # Plug in your official EarnKaro partner API endpoint or local converter here.
    return None


UTM_SOURCE = os.getenv("UTM_SOURCE", "telegram").strip()
UTM_MEDIUM = os.getenv("UTM_MEDIUM", "affordzone").strip()


def append_utm_params(
    url: Optional[str],
    utm_source: str = UTM_SOURCE,
    utm_medium: str = UTM_MEDIUM,
    extra_params: Optional[dict[str, str]] = None,
) -> str:
    """Append UTM (and optional extra) query params without dropping existing params like tag=."""
    raw = clean_optional_url(url)
    if not raw:
        return ""
    parsed = urlparse(raw)
    pairs = list(parse_qsl(parsed.query, keep_blank_values=False))
    existing_keys = {k.lower() for k, _ in pairs}

    if extra_params:
        for k, v in extra_params.items():
            if v is not None and str(v).strip() != "" and k.lower() not in existing_keys:
                pairs.append((k, str(v).strip()))
                existing_keys.add(k.lower())

    if utm_source and "utm_source" not in existing_keys:
        pairs.append(("utm_source", utm_source))
    if utm_medium and "utm_medium" not in existing_keys:
        pairs.append(("utm_medium", utm_medium))

    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(pairs), parsed.fragment))


def find_font(weight: str = "regular", display: bool = False) -> str:
    """Find the best installed Inter font file, with DejaVu/Liberation fallbacks."""
    weight_map = {
        "regular": "Regular",
        "medium": "Medium",
        "semibold": "SemiBold",
        "bold": "Bold",
        "extrabold": "ExtraBold",
        "black": "Black",
    }
    w = weight_map.get(weight.lower(), "Regular")
    candidates: list[str] = []

    if display:
        candidates.append(f"/usr/share/fonts/opentype/inter/InterDisplay-{w}.otf")
    candidates.extend(
        [
            f"/usr/share/fonts/opentype/inter/Inter-{w}.otf",
            "/usr/share/fonts/opentype/inter/Inter-Regular.otf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if w in {"SemiBold", "Bold", "ExtraBold", "Black"}
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
            if w in {"SemiBold", "Bold", "ExtraBold", "Black"}
            else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )

    for path in candidates:
        if Path(path).exists():
            return path
    return candidates[-1]
