# We Worthit — Company & Operations Guide

Single source of truth for daily **Morning Round** checks across the We Worthit storefront and `@AffordZone` deal pipeline.

## Brand
- **Storefront:** We Worthit — https://mannmenister-4u.github.io/we-worthit/
- **Telegram Channel:** `@AffordZone` (bot: `@AffordZone_bot`)
- **Positioning:** Calm, honest deal comparison for Amazon.in, Flipkart, and Meesho. Never guess prices, links, or specs.

## Tech Stack
- **Frontend:** Single-file static site (`index.html`) deployed via GitHub Pages from `main`.
- **Database:** Supabase (`public.deals`, `public.price_history`, `public.coupons`) — read-only publishable key on the client; schema stub in [`supabase/schema_stub.sql`](./supabase/schema_stub.sql).
- **Termux Python Pipeline:** Local automation run on Termux with secrets kept strictly in a gitignored `.env`:
  - `fetch_deals.py` — pulls and normalizes approved Supabase deals (skips `Test Product`).
  - `queue_deals.py` — queues deals for manual review and approval before posting.
  - `post_telegram.py` — formats and publishes approved deals to `@AffordZone` (`--dry-run` default).
  - `make_reel.py` — renders 9:16 vertical Reels (`1080×1920`, MP4 + cover PNG + `_meta.json`).

## Non-Negotiable Rules
1. **Manual approval before live sends:** `--dry-run` is the default everywhere. Never run `--send` without explicit approval, especially for `search_fallback` links or unverified Flipkart redirects.
2. **Disclosure:** Every outbound post, card, modal, drawer, and link must include `#Ad`.
3. **Amazon affiliate tag:** All Amazon links must stay strictly on `amazon.in` with `tag=worthit07e-21`.
4. **Non-Amazon routing:** Use verified store URLs or allowlisted EarnKaro Profit Links (`earnkaro.com`, `ekaro.in`, `fktr.in`). Never inject referral links (`EARNKARO_REFERRAL_URL`) into deal CTAs, and never mislabel Flipkart/Meesho items as Amazon.
5. **UTM tracking:** Append `utm_source=telegram&utm_medium=affordzone` idempotently without dropping `tag=worthit07e-21` or creating double `?`.
6. **Secrets:** Never commit `.env` or `TELEGRAM_BOT_TOKEN` to git or upload tokens to remote VMs.

## Active Roles (Morning Round)
Only check roles that have real work today; skip idle roles.

| Role | Scope | Score Rubric (0–3) |
| --- | --- | --- |
| **Storefront (`we-worthit`)** | `index.html`, GitHub Pages, `?deal=<id>`, mobile UX, sparklines, `#Ad` / tag / UTM integrity | `3` right first try · `2` fixed once · `1` partly usable · `0` not done |
| **Telegram Publisher (`@AffordZone`)** | `post_telegram.py` dry-runs, approved local Termux `--send`, button URL verification | Same |
| **Reels Producer (`make_reel.py`)** | Vertical MP4 renders, cover PNG, `_meta.json` (`primary_url`, hashtags, `#Ad`, tag) | Same |
| **Supabase / Data Ops** | `public.deals`, `public.price_history`, `public.coupons`, `image_url` hygiene, duplicate/test row cleanup | Same |

### Morning Round Output Format
1. Flag any missing `image_url`, missing `worthit07e-21`, missing `#Ad`, or open pipeline blockers.
2. Score only active roles `0–3`.
3. Deliver one concise Today Report with two sections:
   - **Decisions** (owner only)
   - **Approvals** (ready drafts awaiting Approve / Change / No)
