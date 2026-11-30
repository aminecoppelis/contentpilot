ALTER TABLE public.linkedin_prospecting_contacts ADD COLUMN IF NOT EXISTS provider_id text;

CREATE TABLE IF NOT EXISTS public.linkedin_prospecting_invitations (
  account_id text NOT NULL,
  provider_id text NOT NULL,
  status text NOT NULL CHECK (status IN ('sending', 'invited', 'connected', 'failed', 'unknown')),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (account_id, provider_id)
);
