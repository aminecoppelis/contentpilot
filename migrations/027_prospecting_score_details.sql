ALTER TABLE public.linkedin_prospecting_contacts
  ADD COLUMN IF NOT EXISTS criterion_scores jsonb NOT NULL DEFAULT '{}'::jsonb;
