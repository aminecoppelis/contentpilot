-- Repair databases that recorded an earlier version of 028 before 029 runs.
CREATE TABLE IF NOT EXISTS public.linkedin_outreach_events (
  id text PRIMARY KEY,
  account_id text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('message.new', 'relation.new')),
  provider_id text NOT NULL,
  chat_id text,
  occurred_at timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS linkedin_outreach_event_account_idx
  ON public.linkedin_outreach_events (account_id, provider_id, occurred_at);
