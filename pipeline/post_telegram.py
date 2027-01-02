#!/usr/bin/env python3
"""Step 2: Format and publish We Worthit deals to @AffordZone via @AffordZone_bot.

Safety: --dry-run is ENABLED BY DEFAULT. No message is sent to Telegram unless
you explicitly pass --send AND configure TELEGRAM_BOT_TOKEN in .env / environment.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from config import (
    AMAZON_TAG,
    ASSETS_IMAGES_DIR,
    DEFAULT_DEALS_JSON,
    OUTPUT_DIR,
    POSTED_STATE_FILE,
    SITE_URL,
    TELEGRAM_BOT_HANDLE,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    append_utm_params,
    ensure_dirs,
    format_inr,
    is_earnkaro_url,
    slugify,
)
from fetch_deals import load_deals

DRY_RUN_OUT = OUTPUT_DIR / "telegram_dry_run.json"


def _find_local_image(deal: dict[str, Any]) -> Path | None:
    """Look for an optional local image matching deal id or slug in assets/images/."""
    for stem in (deal["id"], deal["slug"]):
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            candidate = ASSETS_IMAGES_DIR / f"{stem}{ext}"
            if candidate.exists():
                return candidate
    return None


def _build_hashtags(deal: dict[str, Any]) -> str:
    title = deal["title"].lower()
    store_l = str(deal.get("primary_store") or "").lower()
    network = str(deal.get("source_network") or "")
    tags = ["#WeWorthit", "#AffordZone", "#DealsIndia"]
    if store_l == "amazon":
        tags.append("#AmazonDeals")
    elif store_l == "flipkart":
        tags.append("#FlipkartDeals")
    if network == "earnkaro_profit" and "#EarnKaroFinds" not in tags:
        tags.append("#EarnKaroFinds")

    if any(k in title for k in ("tool", "screwdriver", "wrench", "drill", "kit")):
        tags.append("#Tools")
    elif any(k in title for k in ("washer", "cleaner", "home", "kitchen", "lunch", "bag")):
        tags.append("#HomeFinds")
    elif any(k in title for k in ("earbud", "headphone", "charger", "phone", "usb", "led")):
        tags.append("#TechDeals")

    return " ".join(tags)


def _assert_amazon_in_link(url: str) -> None:
    """Safety guard: ensure Amazon links are strictly on amazon.in with tag=worthit07e-21."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "amazon." in host or "amzn." in host:
        if not (host == "amazon.in" or host.endswith(".amazon.in")):
            raise ValueError(f"Blocked non-amazon.in link: {url}")
        if f"tag={AMAZON_TAG}" not in (parsed.query or ""):
            raise ValueError(f"Missing affiliate tag '{AMAZON_TAG}' in Amazon URL: {url}")


def _assert_earnkaro_link(url: str) -> None:
    """Safety guard: ensure EarnKaro Profit Links belong to EARNKARO_DOMAINS allowlist."""
    if not is_earnkaro_url(url):
        raise ValueError(f"Blocked non-allowlisted EarnKaro URL: {url}")


def build_telegram_payload(
    deal: dict[str, Any],
    chat_id: str = TELEGRAM_CHAT_ID,
    image_override: Path | None = None,
) -> dict[str, Any]:
    """Build a Telegram Bot API payload (HTML caption/text + inline buttons)."""
    _assert_amazon_in_link(deal["amazon_url"])

    title_esc = html.escape(deal["title"])
    store = deal["primary_store"]
    network = str(deal.get("source_network") or "")
    raw_ek_url = str(deal.get("earnkaro_url") or "").strip()
    is_non_amazon_ek = (store.lower() != "amazon") and network == "earnkaro_profit" and bool(raw_ek_url)
    if is_non_amazon_ek:
        _assert_earnkaro_link(raw_ek_url)

    # Append UTM params to all outbound links/buttons while keeping tag=worthit07e-21 intact
    amazon_out_url = append_utm_params(deal["amazon_url"])
    _assert_amazon_in_link(amazon_out_url)
    earnkaro_out_url = append_utm_params(raw_ek_url) if is_non_amazon_ek else ""
    if is_non_amazon_ek:
        _assert_earnkaro_link(earnkaro_out_url)
    flipkart_out_url = append_utm_params(deal.get("flipkart_url")) if deal.get("flipkart_url") else ""
    site_deep_link = append_utm_params(SITE_URL, extra_params={"deal": str(deal["id"])})

    price_str = format_inr(deal["price"])
    mrp_str = format_inr(deal["mrp"])
    disc = int(deal.get("discount_pct") or 0)
    savings_str = format_inr(deal.get("savings"))

    # Header hook
    if disc >= 40:
        header = f"🔥 <b>{disc}% OFF • {html.escape(store.upper())} DEAL</b>"
    elif disc > 0:
        header = f"✨ <b>{disc}% OFF • {html.escape(store)} Deal</b>"
    else:
        header = f"✅ <b>We Worthit Pick • {html.escape(store)}</b>"

    # Price block
    if price_str and mrp_str and disc > 0:
        price_line = f"💰 <b>{price_str}</b>  <s>{mrp_str}</s>  <i>(Save {savings_str})</i>"
    elif price_str:
        price_line = f"💰 Deal Price: <b>{price_str}</b>"
    else:
        price_line = "💰 Price: <b>Check live price on Amazon.in</b>"

    # Links section (never inject EARNKARO_REFERRAL_URL into deal CTAs)
    link_lines = []
    if is_non_amazon_ek:
        ek_label = f"Buy on {html.escape(store)} ({price_str})" if price_str else f"Grab Deal on {html.escape(store)}"
        link_lines.append(f"🛒 <a href=\"{html.escape(earnkaro_out_url)}\">{ek_label}</a>")
        link_lines.append(f"🔎 <a href=\"{html.escape(amazon_out_url)}\">Compare on Amazon.in</a>")
    elif store == "Flipkart" and flipkart_out_url and deal.get("flipkart_price", 0) > 0:
        fk_price = format_inr(deal["flipkart_price"])
        link_lines.append(
            f"🛒 <a href=\"{html.escape(flipkart_out_url)}\">Buy on Flipkart ({fk_price})</a>"
        )
        link_lines.append(
            f"🔎 <a href=\"{html.escape(amazon_out_url)}\">Compare on Amazon.in</a>"
        )
    else:
        amz_label = f"Buy on Amazon.in ({price_str})" if price_str else "Check Price on Amazon.in"
        link_lines.append(f"🛒 <a href=\"{html.escape(amazon_out_url)}\">{amz_label}</a>")
        if flipkart_out_url and deal.get("flipkart_price", 0) > 0:
            fk_price = format_inr(deal["flipkart_price"])
            link_lines.append(
                f"🔄 <a href=\"{html.escape(flipkart_out_url)}\">Also on Flipkart ({fk_price})</a>"
            )

    bot_clean = TELEGRAM_BOT_HANDLE.lstrip("@")
    text = (
        f"{header}\n\n"
        f"📦 <b>{title_esc}</b>\n"
        f"{price_line}\n\n"
        f"{chr(10).join(link_lines)}\n\n"
        f"🌐 View deal on <a href=\"{html.escape(site_deep_link)}\">We Worthit Site</a>\n"
        f"🤖 Find any product: @{html.escape(bot_clean)}\n\n"
        f"{html.escape(_build_hashtags(deal))}\n"
        f"<i>#Ad • Prices change frequently (tag: {html.escape(AMAZON_TAG)})</i>"
    )

    # Inline keyboard buttons
    buttons: list[list[dict[str, str]]] = []
    if is_non_amazon_ek:
        ek_btn = f"🛒 Buy on {store} ({price_str})" if price_str else f"🛒 Grab Deal on {store}"
        buttons.append([{"text": ek_btn, "url": earnkaro_out_url}])
        buttons.append([{"text": "🔎 Compare on Amazon.in", "url": amazon_out_url}])
    elif store == "Flipkart" and flipkart_out_url:
        buttons.append(
            [{"text": f"🛒 Check Flipkart ({format_inr(deal['flipkart_price'])})", "url": flipkart_out_url}]
        )
        buttons.append([{"text": "🔎 Compare on Amazon.in", "url": amazon_out_url}])
    else:
        btn_label = f"🛒 Buy on Amazon.in ({price_str})" if price_str else "🛒 Check Price on Amazon.in"
        buttons.append([{"text": btn_label, "url": amazon_out_url}])
        if flipkart_out_url and deal.get("flipkart_price", 0) > 0:
            buttons.append(
                [{"text": f"Check Flipkart ({format_inr(deal['flipkart_price'])})", "url": flipkart_out_url}]
            )
    buttons.append([{"text": "🌐 View Deal • We Worthit", "url": site_deep_link}])

    local_img = image_override if (image_override and image_override.exists()) else _find_local_image(deal)
    remote_img = deal.get("image_url") or ""

    method = "sendPhoto" if (local_img or remote_img) else "sendMessage"
    payload: dict[str, Any] = {
        "deal_id": deal["id"],
        "deal_title": deal["title"],
        "source_network": network,
        "method": method,
        "chat_id": chat_id,
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": buttons},
        "amazon_url_verified": amazon_out_url,
        "site_deep_link": site_deep_link,
    }
    if is_non_amazon_ek:
        payload["earnkaro_url_verified"] = earnkaro_out_url
    if method == "sendPhoto":
        payload["caption"] = text
        payload["photo_source"] = str(local_img) if local_img else remote_img
        payload["is_local_photo"] = bool(local_img)
    else:
        payload["text"] = text
        payload["disable_web_page_preview"] = False
    return payload


def _record_posted(deal: dict[str, Any], message_id: Any, chat_id: str) -> None:
    ensure_dirs()
    state: dict[str, Any] = {"posted": {}}
    if POSTED_STATE_FILE.exists():
        try:
            loaded = json.loads(POSTED_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("posted"), dict):
                state = loaded
        except Exception:
            pass
    state["posted"][deal["id"]] = {
        "title": deal["title"],
        "chat_id": chat_id,
        "message_id": message_id,
        "posted_at": datetime.now(timezone.utc).isoformat(),
    }
    POSTED_STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def send_telegram_payload(payload: dict[str, Any], bot_token: str) -> dict[str, Any]:
    """Send a single prepared payload to Telegram Bot API."""
    api_base = f"https://api.telegram.org/bot{bot_token}"
    method = payload["method"]
    url = f"{api_base}/{method}"

    if method == "sendPhoto":
        data = {
            "chat_id": payload["chat_id"],
            "caption": payload["caption"],
            "parse_mode": payload["parse_mode"],
            "reply_markup": json.dumps(payload["reply_markup"]),
        }
        if payload.get("is_local_photo"):
            with open(payload["photo_source"], "rb") as fh:
                resp = requests.post(url, data=data, files={"photo": fh}, timeout=30)
        else:
            data["photo"] = payload["photo_source"]
            resp = requests.post(url, data=data, timeout=30)
    else:
        body = {
            "chat_id": payload["chat_id"],
            "text": payload["text"],
            "parse_mode": payload["parse_mode"],
            "disable_web_page_preview": payload.get("disable_web_page_preview", False),
            "reply_markup": payload["reply_markup"],
        }
        resp = requests.post(url, json=body, timeout=30)

    result = resp.json()
    if resp.status_code != 200 or not result.get("ok"):
        raise RuntimeError(f"Telegram API error ({resp.status_code}): {result}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Post We Worthit deals to @AffordZone via @AffordZone_bot.")
    parser.add_argument("--deals", type=Path, help="Normalized deals JSON file (defaults to live Supabase fetch).")
    parser.add_argument("--match", type=str, help="Filter deals whose title contains this substring.")
    parser.add_argument("--limit", type=int, default=1, help="Max deals to process per run (default: 1).")
    parser.add_argument("--chat-id", type=str, default=TELEGRAM_CHAT_ID, help=f"Target Telegram channel/chat ID (default: {TELEGRAM_CHAT_ID}).")
    parser.add_argument("--image", type=Path, help="Optional local product image path for a single deal post.")
    parser.add_argument("--include-posted", action="store_true", help="Allow previewing/sending previously posted deals.")
    parser.add_argument("--dry-run", action="store_true", default=True, help="Preview only (DEFAULT).")
    parser.add_argument("--send", action="store_true", help="Actually publish to Telegram (overrides --dry-run).")
    args = parser.parse_args()

    live_send = bool(args.send)
    if live_send and not TELEGRAM_BOT_TOKEN:
        print(
            "Error: TELEGRAM_BOT_TOKEN is not set. Add it to affordzone_pipeline/.env or your environment before using --send.",
            file=sys.stderr,
        )
        return 1
    if live_send and not (args.chat_id or "").strip():
        print(
            "Error: TELEGRAM_CHAT_ID is not set. Add it to affordzone_pipeline/.env or pass --chat-id before using --send.",
            file=sys.stderr,
        )
        return 1

    deals_source = args.deals if args.deals else (DEFAULT_DEALS_JSON if DEFAULT_DEALS_JSON.exists() else None)
    try:
        deals, skipped = load_deals(
            input_path=deals_source,
            match=args.match,
            limit=args.limit,
            include_posted=args.include_posted,
        )
    except Exception as exc:
        print(f"Error loading deals: {exc}", file=sys.stderr)
        return 1

    if not deals:
        print("No matching unposted deals found.")
        if skipped:
            for s in skipped:
                print(f"  [SKIP] {s['title']} — {s['reason']}")
        return 0

    mode_label = "LIVE SEND" if live_send else "DRY-RUN (no message sent)"
    print(f"=== @AffordZone Telegram Publisher — {mode_label} ===")
    print(f"Target channel: {args.chat_id} | Bot: {TELEGRAM_BOT_HANDLE} | Tag: {AMAZON_TAG}")
    if skipped:
        print(f"Filtered/skipped: {len(skipped)} ({', '.join(s['title'] for s in skipped)})")
    print()

    previews: list[dict[str, Any]] = []
    for deal in deals:
        img_override = args.image if (args.image and len(deals) == 1) else None
        payload = build_telegram_payload(deal, chat_id=args.chat_id, image_override=img_override)
        previews.append(payload)

        body = payload.get("caption") or payload.get("text") or ""
        print(f"--- [{payload['method']}] {deal['title']} ---")
        print(body)
        print("Buttons:")
        for row in payload["reply_markup"]["inline_keyboard"]:
            for btn in row:
                print(f"  [{btn['text']}] -> {btn['url']}")
        print(f"Source network: {payload['source_network']}")
        print(f"Verified Amazon.in URL: {payload['amazon_url_verified']}")
        if payload.get("earnkaro_url_verified"):
            print(f"Verified EarnKaro URL: {payload['earnkaro_url_verified']}")
        if payload.get("photo_source"):
            print(f"Photo: {payload['photo_source']}")
        print()

        if live_send:
            res = send_telegram_payload(payload, TELEGRAM_BOT_TOKEN)
            msg_id = res.get("result", {}).get("message_id")
            _record_posted(deal, msg_id, args.chat_id)
            print(f"[SENT] Posted to {args.chat_id} (message_id={msg_id})")

    if not live_send:
        ensure_dirs()
        DRY_RUN_OUT.write_text(json.dumps(previews, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[DRY-RUN] Preview saved to: {DRY_RUN_OUT}")
        print("To post live after adding TELEGRAM_BOT_TOKEN to .env, run with --send.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
