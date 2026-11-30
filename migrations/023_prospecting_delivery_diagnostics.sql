ALTER TABLE public.linkedin_prospecting_messages
  ADD COLUMN IF NOT EXISTS failure_reason text,
  ADD COLUMN IF NOT EXISTS upstream_status integer;
