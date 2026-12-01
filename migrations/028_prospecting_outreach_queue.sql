CREATE TABLE IF NOT EXISTS public.linkedin_outreach_settings (
  account_id text PRIMARY KEY,
  invitation_limit integer NOT NULL CHECK (invitation_limit BETWEEN 0 AND 100),
  message_limit integer NOT NULL CHECK (message_limit BETWEEN 0 AND 100),
  weekdays smallint[] NOT NULL,
  window_start time NOT NULL,
  window_end time NOT NULL CHECK (window_end > window_start),
  timezone text NOT NULL,
  tone text NOT NULL CHECK (tone IN ('friendly','formal','direct','casual')),
  signature text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS public.linkedin_outreach_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES public.app_users(id) ON DELETE CASCADE,
  workspace_id uuid NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
  campaign_id uuid REFERENCES public.linkedin_prospecting_campaigns(id) ON DELETE CASCADE,
  account_id text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('message','invitation')),
  profile_slug text NOT NULL,
  body text NOT NULL,
  content_key text NOT NULL,
  approval_key text NOT NULL,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN
    ('queued','paused','sending','sent','failed','unknown','cancelled','skipped')),
  reason text,
  upstream_status integer,
  provider_id text,
  chat_id text,
  accepted_at timestamptz,
  replied_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (account_id, approval_key, profile_slug)
);

CREATE UNIQUE INDEX IF NOT EXISTS linkedin_outreach_content_idx
  ON public.linkedin_outreach_jobs (account_id, profile_slug, kind, content_key)
  WHERE status IN ('queued','paused','sending','sent','unknown');
CREATE INDEX IF NOT EXISTS linkedin_outreach_ready_idx
  ON public.linkedin_outreach_jobs (account_id, created_at) WHERE status IN ('queued','sending');

CREATE TABLE IF NOT EXISTS public.linkedin_outreach_attempts (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id uuid NOT NULL REFERENCES public.linkedin_outreach_jobs(id) ON DELETE CASCADE,
  account_id text NOT NULL,
  kind text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS linkedin_outreach_attempts_account_idx
  ON public.linkedin_outreach_attempts (account_id, started_at DESC);

CREATE TABLE IF NOT EXISTS public.linkedin_outreach_events (
  id text PRIMARY KEY,
  account_id text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('message.new','relation.new')),
  provider_id text NOT NULL,
  chat_id text,
  occurred_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS linkedin_outreach_event_account_idx
  ON public.linkedin_outreach_events (account_id, provider_id, occurred_at);
