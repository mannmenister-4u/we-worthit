-- Minimal, idempotent Supabase schema stub for We Worthit
-- Mirrors SCHEMA_NOTES.md; does NOT alter status='approved', fetch_deals.py, or approval workflows.

-- 1. Optional non-breaking columns on public.deals
ALTER TABLE public.deals
  ADD COLUMN IF NOT EXISTS coupon_code text,
  ADD COLUMN IF NOT EXISTS coupon_note text,
  ADD COLUMN IF NOT EXISTS coupon_expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS earnkaro_url text;

-- 2. Optional public.coupons table (multi-coupon support)
CREATE TABLE IF NOT EXISTS public.coupons (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  deal_id uuid REFERENCES public.deals(id) ON DELETE CASCADE,
  code text NOT NULL,
  note text,
  store text,                       -- 'Amazon' | 'Flipkart' | 'Meesho' | partner store
  is_active boolean NOT NULL DEFAULT true,
  expires_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_coupons_deal_active
  ON public.coupons (deal_id, is_active);

ALTER TABLE public.coupons ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'public' AND tablename = 'coupons' AND policyname = 'Public read active coupons'
  ) THEN
    CREATE POLICY "Public read active coupons"
      ON public.coupons
      FOR SELECT
      USING (is_active = true);
  END IF;
END $$;

-- 3. Proposed public.price_history table (price snapshots)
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

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'public' AND tablename = 'price_history' AND policyname = 'Public read price_history'
  ) THEN
    CREATE POLICY "Public read price_history"
      ON public.price_history
      FOR SELECT
      USING (true);
  END IF;
END $$;
