ALTER TABLE public.linkedin_prospecting_campaigns
  ADD COLUMN IF NOT EXISTS search_append boolean NOT NULL DEFAULT false;
