ALTER TABLE public.linkedin_prospecting_campaigns
  ADD COLUMN IF NOT EXISTS search_url text,
  ADD COLUMN IF NOT EXISTS search_next_page jsonb;

ALTER TABLE public.linkedin_prospecting_contacts
  ADD COLUMN IF NOT EXISTS search_position integer;
