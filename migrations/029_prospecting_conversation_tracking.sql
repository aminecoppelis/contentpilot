ALTER TABLE public.linkedin_outreach_jobs
  ADD COLUMN IF NOT EXISTS message_ids text[] NOT NULL DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS read_at timestamptz;

ALTER TABLE public.linkedin_outreach_events
  ADD COLUMN IF NOT EXISTS message_id text,
  ADD COLUMN IF NOT EXISTS body text;

ALTER TABLE public.linkedin_outreach_events
  DROP CONSTRAINT IF EXISTS linkedin_outreach_events_kind_check;

ALTER TABLE public.linkedin_outreach_events
  ADD CONSTRAINT linkedin_outreach_events_kind_check
  CHECK (kind IN ('message.new', 'message.receipt.read', 'relation.new'));
