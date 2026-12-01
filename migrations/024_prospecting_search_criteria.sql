ALTER TABLE public.linkedin_prospecting_campaigns
  ADD COLUMN IF NOT EXISTS search_criteria text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS search_exclusions text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS search_max_profiles integer NOT NULL DEFAULT 30 CHECK (search_max_profiles BETWEEN 1 AND 30),
  ADD COLUMN IF NOT EXISTS search_min_score integer CHECK (search_min_score BETWEEN 0 AND 100),
  ADD COLUMN IF NOT EXISTS search_run_id uuid;

ALTER TABLE public.linkedin_prospecting_contacts
  ADD COLUMN IF NOT EXISTS qualification_run_id uuid,
  ADD COLUMN IF NOT EXISTS is_qualified boolean NOT NULL DEFAULT true;
