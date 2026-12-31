# We Worthit — Supabase Schema Notes (Optional Future Enhancements)

This document captures lightweight, non-breaking schema extensions already stubbed in [`index.html`](./index.html) so future features (price history snapshots, coupon codes, deal expiry, and EarnKaro Profit Links) drop in cleanly. Runnable idempotent SQL lives in [`supabase/schema_stub.sql`](./supabase/schema_stub.sql).

## 1. Deep-Link Convention

- Shareable deal link: `https://mannmenister-4u.github.io/we-worthit/?deal=<deals.id>`
- On load, `index.html` waits for the live Supabase sync to finish before matching `deal=<id>`:
  - **Match found:** resets conflicting filters, scrolls the card into view, highlights & focuses it, and opens the Deal Detail Modal.
  - **Missing or expired:** shows a dismissible fallback banner with Browse All Deals, tagged Amazon search (`tag=worthit07e-21`), and `@AffordZone_bot` actions.

## 2. Optional Columns on `public.deals`

```sql
ALTER TABLE public.deals
  ADD COLUMN IF NOT EXISTS coupon_code text,
  ADD COLUMN IF NOT EXISTS coupon_note text,
  ADD COLUMN IF NOT EXISTS coupon_expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS earnkaro_url text;
```

- **`coupon_code` / `coupon_note`:** Rendered automatically as a compact pill on cards and a copyable box inside the Deal Detail Modal when non-empty.
- **`expires_at`:** Rows with a timestamp in the past are hidden client-side (and trigger the missing/expired fallback banner when linked via `?deal=<id>`).
- **`earnkaro_url`:** Per-product Profit Link on allowlisted domains (`earnkaro.com`, `ekaro.in`, `fktr.in`) for **non-Amazon** stores only. Never store a referral URL (`EARNKARO_REFERRAL_URL`) here, and never overwrite `amazon.in` links (`tag=worthit07e-21`).

## 3. Proposed `public.price_history` Table (Snapshots)

```sql
CREATE TABLE IF NOT EXISTS public.price_history (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  deal_id uuid NOT NULL REFERENCES public.deals(id) ON DELETE CASCADE,
  store text NOT NULL,              -- 'Amazon' | 'Flipkart' | 'Meesho' | partner store
  price numeric(10, 2) NOT NULL CHECK (price > 0),
  mrp numeric(10, 2),
  currency text NOT NULL DEFAULT 'INR',
  recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_price_history_deal_time
  ON public.price_history (deal_id, recorded_at DESC);

ALTER TABLE public.price_history ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Public read price_history"
  ON public.price_history
  FOR SELECT
  USING (true);
```

- `index.html` already includes a safe `normalizePriceHistory(row.price_history)` stub (hiding the UI section until snapshots exist). Later, fetch recent snapshots per deal with:
  `GET /rest/v1/price_history?deal_id=eq.<id>&order=recorded_at.desc&limit=6`

## 4. Store & Affiliate Priority Rules

Both `index.html` and `affordzone_pipeline/fetch_deals.py` apply the same order so Flipkart/Meesho items are never mislabeled as Amazon:

1. `amazon_price > 0` → store `'Amazon'`, enforce `amazon.in` with `tag=worthit07e-21` (keep valid `amzn.in` shortlinks).
2. `flipkart_price > 0` → store `'Flipkart'`, use allowlisted `earnkaro_url` or `flipkart_url`, else `flipkart.com/search?q=...`.
3. `other_store_price > 0` → store from `other_store_name` (or hostname detection), use allowlisted `earnkaro_url` or `other_store_url`, else store-specific fallback (`meesho.com/search?q=...` for Meesho).
4. Generic fallback → infer store from `store`/`platform`/`source`, then URL hostname (`flipkart.`, `meesho.`, `amazon.in`/`amzn.in`) before defaulting to `'We Worthit'`.
5. Filter out blocked titles (`test product`, `sample product`, `dummy`, `do not post`).
