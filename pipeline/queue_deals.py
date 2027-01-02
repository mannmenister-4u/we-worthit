#!/usr/bin/env python3
"""Manual approval queue for We Worthit / @AffordZone deals.

Merges pending deals from Supabase (`status=eq.pending`) with local
`output/pending_queue.json`, prompts you to optionally attach your own EarnKaro
Profit Link for Flipkart/Meesho items flagged `needs_earnkaro_convert: true`,
and marks approved deals ready for `post_telegram.py`.

Safety: NEVER posts to Telegram automatically. Supports `--list` (read-only)
and `--dry-run` (simulate approvals without mutating Supabase or local files).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from config import (
    APPROVED_QUEUE_JSON,
    EARNKARO_DOMAINS,
    PENDING_QUEUE_JSON,
    SUPABASE_KEY,
    SUPABASE_TABLE,
    SUPABASE_URL,
    append_utm_params,
    build_supabase_headers,
    clean_earnkaro_url,
    ensure_dirs,
    format_inr,
    is_blocked_deal,
    is_foreign_affiliate_url,
)
from fetch_deals import normalize_row

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _norm_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())


def fetch_supabase_pending(
    supabase_url: str = SUPABASE_URL,
    api_key: str = SUPABASE_KEY,
    table: str = SUPABASE_TABLE,
    timeout: float = 15.0,
) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Fetch pending deals from Supabase REST API."""
    if not supabase_url or not api_key:
        return [], "Missing SUPABASE_URL or SUPABASE_KEY."
    headers = build_supabase_headers(api_key)
    endpoint = f"{supabase_url}/rest/v1/{table}?select=*&status=eq.pending&order=created_at.desc"
    try:
        resp = requests.get(endpoint, headers=headers, timeout=timeout)
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list):
            return [], "Unexpected Supabase response (expected list)."
        normalized = []
        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            d = normalize_row(row, idx=idx)
            blocked, _ = is_blocked_deal(d["title"])
            if blocked:
                continue
            if d["primary_store"] != "Amazon" and not d.get("earnkaro_url"):
                d["needs_earnkaro_convert"] = True
            d["_origin"] = "supabase"
            normalized.append(d)
        return normalized, None
    except Exception as exc:
        return [], f"Supabase pending fetch warning: {exc}"


def load_local_pending(path: Path = PENDING_QUEUE_JSON) -> list[dict[str, Any]]:
    """Load pending deals from local JSON queue file."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data.get("deals", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        out: list[dict[str, Any]] = []
        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            d = normalize_row(row, idx=idx)
            # Keep scrape-specific metadata intact
            for key in ("needs_earnkaro_convert", "raw_url", "source_channel", "source_post"):
                if key in row:
                    d[key] = row[key]
            d["_origin"] = "local"
            out.append(d)
        return out
    except Exception:
        return []


def merge_pending(
    supabase_deals: list[dict[str, Any]],
    local_deals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge Supabase and local pending deals, deduplicating by ID or normalized title."""
    merged: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    by_title: dict[str, dict[str, Any]] = {}

    for d in supabase_deals:
        blocked, _ = is_blocked_deal(d["title"])
        if blocked:
            continue
        merged.append(d)
        by_id[str(d["id"])] = d
        tk = _norm_title_key(d["title"])
        if tk:
            by_title[tk] = d

    for d in local_deals:
        blocked, _ = is_blocked_deal(d["title"])
        if blocked:
            continue
        did = str(d["id"])
        tk = _norm_title_key(d["title"])
        existing = by_id.get(did) or (by_title.get(tk) if tk else None)
        if existing is not None:
            # Enrich Supabase row with scrape-time metadata from local queue
            for key in ("raw_url", "source_channel", "source_post", "needs_earnkaro_convert"):
                if key not in existing and key in d:
                    existing[key] = d[key]
                elif key == "needs_earnkaro_convert" and d.get(key) and not existing.get("earnkaro_url"):
                    existing[key] = True
            existing["_origin"] = "supabase+local"
        else:
            merged.append(d)
            by_id[did] = d
            if tk:
                by_title[tk] = d

    return merged


def _patch_supabase_approval(
    deal: dict[str, Any],
    earnkaro_url: str = "",
    supabase_url: str = SUPABASE_URL,
    api_key: str = SUPABASE_KEY,
    table: str = SUPABASE_TABLE,
    timeout: float = 15.0,
) -> tuple[bool, str]:
    """PATCH deal status='approved' (and earnkaro_url if column exists) in Supabase."""
    deal_id = str(deal.get("id") or "")
    if not _UUID_RE.match(deal_id):
        return False, "local-only item (no Supabase UUID yet); saved to approved_queue.json"
    if not supabase_url or not api_key:
        return False, "missing SUPABASE_URL or SUPABASE_KEY"

    headers = build_supabase_headers(api_key, prefer="return=representation")
    endpoint = f"{supabase_url}/rest/v1/{table}?id=eq.{deal_id}"
    payload: dict[str, Any] = {"status": "approved"}
    if earnkaro_url:
        payload["earnkaro_url"] = earnkaro_url

    try:
        resp = requests.patch(endpoint, headers=headers, json=payload, timeout=timeout)
        if resp.status_code == 400 and "earnkaro_url" in resp.text and "earnkaro_url" in payload:
            payload.pop("earnkaro_url", None)
            resp = requests.patch(endpoint, headers=headers, json=payload, timeout=timeout)
            if resp.status_code in {200, 204}:
                return True, "approved in Supabase (note: earnkaro_url column missing; saved locally)"
        if resp.status_code in {200, 204}:
            return True, "approved in Supabase"
        if resp.status_code in {401, 403}:
            return False, f"HTTP {resp.status_code} (set SUPABASE_KEY service_role in .env to update Supabase)"
        return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
    except Exception as exc:
        return False, str(exc)


def _append_approved_queue(deal: dict[str, Any], path: Path = APPROVED_QUEUE_JSON) -> None:
    ensure_dirs()
    existing: list[dict[str, Any]] = []
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            existing = raw.get("deals", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        except Exception:
            existing = []
    clean_deal = {k: v for k, v in deal.items() if not k.startswith("_")}
    clean_deal["status"] = "approved"
    clean_deal["approved_at"] = datetime.now(timezone.utc).isoformat()
    clean_deal["primary_url_utm"] = append_utm_params(clean_deal.get("primary_url"))

    seen_ids = {str(x.get("id")) for x in existing}
    if str(clean_deal.get("id")) in seen_ids:
        existing = [clean_deal if str(x.get("id")) == str(clean_deal.get("id")) else x for x in existing]
    else:
        existing.append(clean_deal)

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(existing),
        "deals": existing,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _prune_local_pending(handled_ids: set[str], handled_titles: set[str], path: Path = PENDING_QUEUE_JSON) -> None:
    if not path.exists() or (not handled_ids and not handled_titles):
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw.get("deals", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    except Exception:
        return
    kept = [
        r for r in rows
        if str(r.get("id")) not in handled_ids and _norm_title_key(str(r.get("title") or "")) not in handled_titles
    ]
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(kept),
        "deals": kept,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _print_deal_card(idx: int, total: int, deal: dict[str, Any]) -> None:
    price_str = format_inr(deal.get("price")) or "Check live price"
    mrp_val = int(deal.get("mrp") or 0)
    price_val = int(deal.get("price") or 0)
    mrp_str = f" / MRP {format_inr(mrp_val)} ({deal.get('discount_pct', 0)}% OFF)" if mrp_val > price_val else ""
    flag = " [NEEDS EARNKARO CONVERT]" if deal.get("needs_earnkaro_convert") else ""
    print(f"\n[{idx}/{total}] [{deal['primary_store']}] {deal['title']}{flag}")
    print(f"  Price: {price_str}{mrp_str} | Network: {deal['source_network']} | Origin: {deal.get('_origin', 'local')}")
    print(f"  ID: {deal['id']} | Image: {'YES' if deal.get('image_url') else 'none (fallback card)'}")
    if deal.get("source_channel"):
        print(f"  Source: {deal['source_channel']} ({deal.get('source_post', '')})")
    print(f"  Primary URL: {deal['primary_url']}")
    if deal.get("earnkaro_url"):
        print(f"  EarnKaro URL: {deal['earnkaro_url']}")
    if deal.get("raw_url") and deal.get("raw_url") != deal.get("primary_url"):
        print(f"  Original (not reposted): {deal['raw_url']}")


def _prompt_earnkaro_link(deal: dict[str, Any]) -> str:
    """Prompt owner to paste their own EarnKaro link for non-Amazon deals needing conversion."""
    allowed = ", ".join(EARNKARO_DOMAINS)
    while True:
        entered = input(
            f"  Paste your EarnKaro link ({allowed}) [Enter to keep clean URL, 's' to skip]: "
        ).strip()
        if not entered:
            return ""
        if entered.lower() == "s":
            return "__SKIP__"
        validated = clean_earnkaro_url(entered)
        if not validated:
            print(f"  [!] Link must be an http(s) URL on allowlisted EarnKaro domains: {allowed}")
            continue
        if is_foreign_affiliate_url(validated) and not any(
            d in validated.lower() for d in ("ekaro.in", "earnkaro.com", "fktr.in")
        ):
            print("  [!] That looks like a non-EarnKaro third-party shortlink. Please paste your own EarnKaro link.")
            continue
        return validated


def main() -> int:
    parser = argparse.ArgumentParser(description="Review and approve pending We Worthit / @AffordZone deals.")
    parser.add_argument("--list", action="store_true", help="List pending deals without prompting or modifying state.")
    parser.add_argument("--local-only", action="store_true", help="Read only output/pending_queue.json (skip Supabase).")
    parser.add_argument("--pending-file", type=Path, default=PENDING_QUEUE_JSON, help="Local pending queue JSON path.")
    parser.add_argument("--approved-file", type=Path, default=APPROVED_QUEUE_JSON, help="Local approved queue JSON path.")
    parser.add_argument("--dry-run", action="store_true", help="Preview approval flow without mutating Supabase or files.")
    args = parser.parse_args()

    supabase_deals: list[dict[str, Any]] = []
    sb_warning: Optional[str] = None
    if not args.local_only:
        supabase_deals, sb_warning = fetch_supabase_pending()

    local_deals = load_local_pending(args.pending_file)
    queue = merge_pending(supabase_deals, local_deals)

    print(f"=== We Worthit Pending Approval Queue ({len(queue)} deals) ===")
    if sb_warning:
        print(f"[Supabase] {sb_warning}")

    if not queue:
        print("No pending deals found. Run: python3 fetch_deals.py --scrape --save")
        return 0

    if args.list:
        for i, d in enumerate(queue, 1):
            _print_deal_card(i, len(queue), d)
        print("\nNext step: run `python3 queue_deals.py` (interactive) to approve deals and paste EarnKaro links.")
        return 0

    approved_count = 0
    skipped_count = 0
    handled_ids: set[str] = set()
    handled_titles: set[str] = set()

    for i, d in enumerate(queue, 1):
        _print_deal_card(i, len(queue), d)

        chosen_ek = d.get("earnkaro_url") or ""
        if d["primary_store"] != "Amazon" and d.get("needs_earnkaro_convert") and not chosen_ek:
            ek_input = _prompt_earnkaro_link(d)
            if ek_input == "__SKIP__":
                skipped_count += 1
                print("  -> Skipped.")
                continue
            if ek_input:
                chosen_ek = ek_input
                d["earnkaro_url"] = chosen_ek
                d["primary_url"] = chosen_ek
                d["source_network"] = "earnkaro_profit"
                d["needs_earnkaro_convert"] = False
                print(f"  -> Applied EarnKaro Profit Link: {chosen_ek}")

        while True:
            ans = input("  Approve this deal? [y] approve / [n] skip / [q] quit: ").strip().lower()
            if ans in {"y", "n", "q"}:
                break
            print("  Please enter y, n, or q.")

        if ans == "q":
            print("Stopped queue review.")
            break
        if ans == "n":
            skipped_count += 1
            print("  -> Skipped (left untouched).")
            continue

        if args.dry_run:
            approved_count += 1
            print("  -> [DRY-RUN] Would mark status='approved' (no Supabase/file changes written).")
            continue

        ok, msg = _patch_supabase_approval(d, earnkaro_url=chosen_ek)
        _append_approved_queue(d, path=args.approved_file)
        handled_ids.add(str(d["id"]))
        tk = _norm_title_key(d["title"])
        if tk:
            handled_titles.add(tk)
        approved_count += 1
        print(f"  -> {'OK' if ok else 'LOCAL'}: {msg}")
        print(f"  -> Saved locally to {args.approved_file}")

    if not args.dry_run and (handled_ids or handled_titles):
        _prune_local_pending(handled_ids, handled_titles, path=args.pending_file)

    print(f"\nSummary: approved={approved_count}, skipped={skipped_count}")
    if approved_count > 0:
        print("Reminder: live Telegram posting stays manual. Preview first with:")
        print("  python3 post_telegram.py --dry-run")
        print("  # then after review: python3 post_telegram.py --match \"<title>\" --limit 1 --send")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
