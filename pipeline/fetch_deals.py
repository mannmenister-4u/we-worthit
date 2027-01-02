#!/usr/bin/env python3
"""Step 1: Fetch, normalize, filter, and audit We Worthit deals from Supabase or JSON.

Default mode is --dry-run (prints summary without writing files).
Pass --save to write normalized deals to output/deals.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import requests

from config import (
    AMAZON_TAG,
    DEFAULT_DEALS_JSON,
    PENDING_QUEUE_JSON,
    POSTED_STATE_FILE,
    SUPABASE_ANON_KEY,
    SUPABASE_TABLE,
    SUPABASE_URL,
    append_utm_params,
    calc_discount_pct,
    clean_earnkaro_url,
    clean_optional_url,
    enforce_amazon_in_url,
    ensure_dirs,
    format_inr,
    is_blocked_deal,
    slugify,
)


def _to_float(val: Any) -> float:
    try:
        n = float(val)
        return n if n > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def load_posted_ids(state_file: Path = POSTED_STATE_FILE) -> set[str]:
    if not state_file.exists():
        return set()
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("posted"), dict):
            return set(data["posted"].keys())
        if isinstance(data, list):
            return {str(x) for x in data}
    except Exception:
        return set()
    return set()


def fetch_raw_supabase_rows(
    supabase_url: str = SUPABASE_URL,
    anon_key: str = SUPABASE_ANON_KEY,
    table: str = SUPABASE_TABLE,
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """Fetch approved deals from the Supabase REST API."""
    if not supabase_url or not anon_key:
        raise ValueError("Missing SUPABASE_URL or SUPABASE_ANON_KEY.")

    headers = {
        "apikey": anon_key,
        "Accept": "application/json",
    }
    # Legacy JWT anon keys require Bearer; sb_publishable_ keys only use apikey
    if anon_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {anon_key}"

    primary_url = f"{supabase_url}/rest/v1/{table}?select=*&status=eq.approved&order=created_at.desc"
    resp = requests.get(primary_url, headers=headers, timeout=timeout)

    if resp.status_code == 400:
        fallback_url = f"{supabase_url}/rest/v1/{table}?select=*&limit=60"
        resp = requests.get(fallback_url, headers=headers, timeout=timeout)

    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        raise ValueError("Unexpected response format from Supabase (expected list).")
    return rows


def normalize_row(
    row: dict[str, Any],
    idx: int = 0,
    tag: str = AMAZON_TAG,
    resolve_shortlinks: bool = False,
) -> dict[str, Any]:
    """Normalize either the live Supabase multi-store schema or generic deal schema."""
    title = str(row.get("title") or row.get("name") or row.get("product_name") or f"Deal #{idx + 1}").strip()
    deal_id = str(row.get("id") or slugify(title))
    slug = slugify(title)

    # Support both live columns (amazon_price, flipkart_price, other_store_price) and generic (price)
    amazon_price = _to_float(row.get("amazon_price"))
    flipkart_price = _to_float(row.get("flipkart_price"))
    other_price = _to_float(row.get("other_store_price"))
    generic_price = _to_float(row.get("price") or row.get("deal_price") or row.get("sale_price"))
    mrp = _to_float(row.get("mrp") or row.get("original_price") or row.get("list_price"))

    raw_amazon_url = str(row.get("amazon_url") or row.get("affiliate_url") or row.get("url") or "").strip()
    flipkart_url = clean_optional_url(row.get("flipkart_url"))
    other_url = clean_optional_url(row.get("other_store_url"))
    other_store_name = str(row.get("other_store_name") or "").strip()

    # Optional EarnKaro Profit Link (validated strictly against EARNKARO_DOMAINS allowlist)
    earnkaro_url = ""
    for candidate in (
        row.get("earnkaro_url"),
        row.get("profit_link"),
        row.get("earnkaro_link"),
        row.get("ek_url"),
        other_url,
        flipkart_url,
        row.get("affiliate_url"),
        row.get("url"),
    ):
        validated = clean_earnkaro_url(str(candidate) if candidate is not None else "")
        if validated:
            earnkaro_url = validated
            break

    # Always generate a strictly tagged amazon.in URL for Amazon CTA / fallback
    amazon_url, amazon_link_mode = enforce_amazon_in_url(
        raw_amazon_url,
        title=title,
        tag=tag,
        resolve_shortlinks=resolve_shortlinks,
    )
    # Preserve search_fallback classification when reloading normalized deals.json or /s search URLs
    if row.get("amazon_link_mode") == "search_fallback" or "/s?" in amazon_url:
        amazon_link_mode = "search_fallback"

    def _amazon_source_network() -> str:
        return "amazon_direct" if amazon_link_mode in {"direct_dp", "resolved", "amazon_in"} else "search_fallback"

    # Determine primary store, URL, price, and source_network.
    # Amazon deals keep strictly amazon.in + tag=worthit07e-21.
    # Non-Amazon Profit Link deals prefer validated earnkaro_url.
    if amazon_price > 0:
        primary_store = "Amazon"
        price = amazon_price
        primary_url = amazon_url
        source_network = _amazon_source_network()
    elif flipkart_price > 0 and (earnkaro_url or flipkart_url):
        primary_store = "Flipkart"
        price = flipkart_price
        if earnkaro_url:
            primary_url = earnkaro_url
            source_network = "earnkaro_profit"
        else:
            primary_url = flipkart_url
            source_network = "flipkart_link"
    elif other_price > 0 and (earnkaro_url or other_url):
        primary_store = other_store_name or "Partner Store"
        price = other_price
        if earnkaro_url:
            primary_url = earnkaro_url
            source_network = "earnkaro_profit"
        elif "flipkart" in primary_store.lower():
            primary_url = other_url
            source_network = "flipkart_link"
        else:
            primary_url = other_url
            source_network = "search_fallback"
    elif generic_price > 0:
        raw_store = str(
            row.get("primary_store") or row.get("store") or row.get("platform") or row.get("source") or "Amazon"
        ).strip()
        raw_store_l = raw_store.lower()
        if "amazon" in raw_store_l or "worthit" in raw_store_l or not raw_store:
            primary_store = "Amazon"
            primary_url = amazon_url
            source_network = _amazon_source_network()
        elif earnkaro_url:
            primary_store = raw_store
            primary_url = earnkaro_url
            source_network = "earnkaro_profit"
        elif "flipkart" in raw_store_l and flipkart_url:
            primary_store = "Flipkart"
            primary_url = flipkart_url
            source_network = "flipkart_link"
        else:
            primary_store = raw_store
            primary_url = clean_optional_url(raw_amazon_url) or amazon_url
            source_network = "search_fallback"
        price = generic_price
    else:
        primary_store = "Amazon"
        price = 0.0
        primary_url = amazon_url
        source_network = _amazon_source_network()

    discount_pct = calc_discount_pct(price, mrp)
    savings = max(0, int(round(mrp - price))) if price > 0 and mrp > price else 0

    badge = str(row.get("badge") or "").strip()
    if not badge:
        if discount_pct >= 50:
            badge = f"{discount_pct}% OFF • HOT DEAL"
        elif discount_pct >= 15:
            badge = f"{discount_pct}% OFF"
        else:
            badge = "WORTHIT PICK"

    category = str(row.get("category") or "General").strip() or "General"
    image_url = clean_optional_url(row.get("image_url") or row.get("image") or row.get("thumbnail"))

    return {
        "id": deal_id,
        "slug": slug,
        "title": title,
        "category": category,
        "primary_store": primary_store,
        "source_network": source_network,
        "price": int(round(price)) if price > 0 else 0,
        "mrp": int(round(mrp)) if mrp > 0 else 0,
        "savings": savings,
        "discount_pct": discount_pct,
        "badge": badge,
        "amazon_price": int(round(amazon_price)) if amazon_price > 0 else 0,
        "amazon_url": amazon_url,
        "amazon_link_mode": amazon_link_mode,
        "raw_amazon_url": clean_optional_url(raw_amazon_url),
        "earnkaro_url": earnkaro_url,
        "flipkart_price": int(round(flipkart_price)) if flipkart_price > 0 else 0,
        "flipkart_url": flipkart_url,
        "other_store_name": other_store_name,
        "other_store_price": int(round(other_price)) if other_price > 0 else 0,
        "other_store_url": other_url,
        "primary_url": primary_url,
        "primary_url_utm": append_utm_params(primary_url),
        "raw_url": clean_optional_url(row.get("raw_url") or raw_amazon_url),
        "needs_earnkaro_convert": bool(
            row.get("needs_earnkaro_convert")
            if "needs_earnkaro_convert" in row
            else (primary_store != "Amazon" and not earnkaro_url)
        ),
        "source_channel": str(row.get("source_channel") or ""),
        "source_post": str(row.get("source_post") or ""),
        "image_url": image_url,
        "status": str(row.get("status") or "approved"),
        "created_at": str(row.get("created_at") or ""),
    }


def load_deals(
    input_path: Path | None = None,
    match: str | None = None,
    limit: int | None = None,
    include_posted: bool = False,
    resolve_shortlinks: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Load, normalize, and filter deals. Returns (valid_deals, skipped_entries)."""
    if input_path is not None:
        raw_data = json.loads(input_path.read_text(encoding="utf-8"))
        if isinstance(raw_data, dict) and isinstance(raw_data.get("deals"), list):
            rows = raw_data["deals"]
        elif isinstance(raw_data, list):
            rows = raw_data
        else:
            raise ValueError(f"Invalid JSON deal file: {input_path}")
    else:
        rows = fetch_raw_supabase_rows()

    posted_ids = set() if include_posted else load_posted_ids()
    valid: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or row.get("name") or row.get("product_name") or "").strip()
        blocked, reason = is_blocked_deal(title)
        if blocked:
            skipped.append({"title": title or "(empty)", "reason": reason})
            continue

        deal = normalize_row(row, idx=idx, resolve_shortlinks=resolve_shortlinks)

        if deal["id"] in posted_ids:
            skipped.append({"title": deal["title"], "reason": "already posted to Telegram"})
            continue

        if match and match.lower() not in deal["title"].lower():
            continue

        valid.append(deal)
        if limit is not None and len(valid) >= limit:
            break

    return valid, skipped


def _print_summary(deals: list[dict[str, Any]], skipped: list[dict[str, str]], saved_to: Path | None) -> None:
    print(f"=== We Worthit Deal Fetcher ({'SAVED' if saved_to else 'DRY-RUN'}) ===")
    print(f"Active deals: {len(deals)} | Filtered/skipped: {len(skipped)}")
    if skipped:
        for s in skipped:
            print(f"  [SKIP] {s['title']} — {s['reason']}")
    print()
    for i, d in enumerate(deals, 1):
        price_str = format_inr(d["price"]) or "Check live price"
        mrp_str = f" (MRP {format_inr(d['mrp'])}, {d['discount_pct']}% OFF)" if d["discount_pct"] > 0 else ""
        ek_flag = " [NEEDS EARNKARO CONVERT]" if d.get("needs_earnkaro_convert") else ""
        print(f"{i}. {d['title']}{ek_flag}")
        print(f"   ID: {d['id']} | Store: {d['primary_store']} | Network: {d['source_network']} | Price: {price_str}{mrp_str}")
        print(f"   Image: {d['image_url'] or '(none — fallback card will be used)'}")
        if d.get("source_channel"):
            print(f"   Source: {d['source_channel']} ({d.get('source_post', '')})")
        if d.get("earnkaro_url"):
            print(f"   EarnKaro Profit Link: {d['earnkaro_url']}")
        print(f"   Amazon.in ({d['amazon_link_mode']}): {d['amazon_url']}")
        if d["flipkart_url"] and d["flipkart_price"] > 0:
            print(f"   Flipkart ({format_inr(d['flipkart_price'])}): {d['flipkart_url']}")
    if saved_to:
        print(f"\nSaved normalized deals to: {saved_to}")
    else:
        print("\n[DRY-RUN] No files written. Re-run with --save to write output/deals.json.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch and normalize approved We Worthit deals.")
    parser.add_argument("--input", type=Path, help="Read raw deals from a local JSON file instead of Supabase.")
    parser.add_argument(
        "--scrape",
        action="store_true",
        help="Scrape fresh deals from public Telegram web previews via scrape_deals.py (queues as pending with --save).",
    )
    parser.add_argument("--channels", type=str, help="Comma-separated Telegram channel usernames (used with --scrape).")
    parser.add_argument("--per-channel", type=int, default=8, help="Max items to inspect per channel (used with --scrape).")
    parser.add_argument(
        "--source",
        type=str,
        default="auto",
        choices=("auto", "t.me", "direct", "telegram.me", "telegram.dog", "mirror", "proxy"),
        help="Telegram preview host strategy for --scrape (default: auto fallback).",
    )
    parser.add_argument("--no-resolve", action="store_true", help="Skip HTTP shortlink expansion (used with --scrape).")
    parser.add_argument("--no-dedup", action="store_true", help="Skip Supabase dedup check (used with --scrape).")
    parser.add_argument("--match", type=str, help="Filter deals whose title contains this text.")
    parser.add_argument("--limit", type=int, help="Maximum number of deals to return.")
    parser.add_argument("--include-posted", action="store_true", help="Include deals already posted to Telegram.")
    parser.add_argument(
        "--resolve-shortlinks",
        action="store_true",
        help="Attempt to expand amzn.in shortlinks to canonical amazon.in URLs.",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_DEALS_JSON, help="Output JSON path when using --save.")
    parser.add_argument("--save", action="store_true", help="Write normalized deals to --output (and queue pending if --scrape).")
    parser.add_argument("--dry-run", action="store_true", help="Preview only (enabled by default unless --save is set).")
    args = parser.parse_args()

    if args.scrape:
        from scrape_deals import insert_pending_to_supabase, save_pending_queue, scrape_channels

        channels = [c.strip().lstrip("@") for c in args.channels.split(",") if c.strip()] if args.channels else None
        try:
            deals, skipped = scrape_channels(
                channels=channels,
                per_channel=args.per_channel,
                resolve_shortlinks=not args.no_resolve,
                dedup_supabase=not args.no_dedup,
                source=args.source,
            )
        except Exception as exc:
            print(f"Error scraping live deals: {exc}", file=sys.stderr)
            return 1

        if args.match:
            deals = [d for d in deals if args.match.lower() in d["title"].lower()]
        if args.limit is not None:
            deals = deals[: args.limit]

        saved_to: Path | None = None
        if args.save and not args.dry_run:
            ensure_dirs()
            inserted, sb_errors = insert_pending_to_supabase(deals)
            save_pending_queue(deals, path=PENDING_QUEUE_JSON)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "source": "public_telegram_scrape",
                "status_filter": "pending",
                "amazon_tag": AMAZON_TAG,
                "count": len(deals),
                "skipped": skipped,
                "deals": deals,
            }
            args.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            saved_to = args.output
            print(f"Inserted into Supabase (status='pending'): {inserted}/{len(deals)}")
            print(f"Saved pending queue to: {PENDING_QUEUE_JSON}")
            for err in sb_errors:
                print(f"  [SUPABASE] {err}")

        _print_summary(deals, skipped, saved_to)
        if saved_to:
            print("Next step: run `python3 queue_deals.py` to review, paste EarnKaro links, and approve.")
        return 0

    try:
        deals, skipped = load_deals(
            input_path=args.input,
            match=args.match,
            limit=args.limit,
            include_posted=args.include_posted,
            resolve_shortlinks=args.resolve_shortlinks,
        )
    except Exception as exc:
        print(f"Error fetching deals: {exc}", file=sys.stderr)
        return 1

    saved_to = None
    if args.save and not args.dry_run:
        ensure_dirs()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": str(args.input) if args.input else f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}",
            "amazon_tag": AMAZON_TAG,
            "count": len(deals),
            "skipped": skipped,
            "deals": deals,
        }
        args.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        saved_to = args.output

    _print_summary(deals, skipped, saved_to)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
