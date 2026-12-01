ALTER TABLE public.linkedin_prospecting_campaigns
  ADD COLUMN IF NOT EXISTS search_stage text NOT NULL DEFAULT ''
    CHECK (search_stage IN ('', 'discovery', 'preparation', 'scoring', 'drafting'));

ALTER TABLE public.linkedin_prospecting_contacts
  ADD COLUMN IF NOT EXISTS review_completed boolean NOT NULL DEFAULT false;
