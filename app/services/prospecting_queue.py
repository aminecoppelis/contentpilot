"""Persistence and quotas for confirmed LinkedIn outreach."""
from datetime import time
from hashlib import sha256

from app.database import get_pool

DEFAULTS = {
    'invitation_limit': 10, 'message_limit': 10, 'weekdays': [1, 2, 3, 4, 5],
    'window_start': time(9), 'window_end': time(18), 'timezone': 'Europe/Paris',
    'tone': 'friendly', 'signature': '',
}


async def settings_for(conn, account_id):
    row = await conn.fetchrow('SELECT * FROM public.linkedin_outreach_settings WHERE account_id=$1', account_id)
    return {**DEFAULTS, **dict(row)} if row else DEFAULTS.copy()


async def quota_for(conn, account_id, kind):
    config = await settings_for(conn, account_id)
    used = await conn.fetchval('''SELECT count(*) FROM public.linkedin_outreach_attempts
        WHERE account_id=$1 AND kind=$2 AND started_at >=
        (date_trunc('day',now() AT TIME ZONE $3) AT TIME ZONE $3)''', account_id, kind, config['timezone'])
    waiting = await conn.fetchval('''SELECT count(*) FROM public.linkedin_outreach_jobs
        WHERE account_id=$1 AND kind=$2 AND status='queued' ''', account_id, kind)
    limit = config[f'{kind}_limit']
    return {'limit': limit, 'remaining': max(0, limit - used - waiting), 'timezone': config['timezone']}


async def enqueue(user, account_id, campaign_id, kind, approval, messages, *, spread):
    async with get_pool().acquire() as conn, conn.transaction():
        linked = await conn.fetchval('''SELECT unipile_account_id FROM public.linkedin_prospecting_accounts
            WHERE unipile_account_id=$1 AND user_id=$2::uuid AND workspace_id=$3::uuid FOR UPDATE''',
            account_id, user.id, user.active_workspace_id)
        if not linked:
            return None
        quota = await quota_for(conn, account_id, kind)
        if not quota['limit'] or (not spread and len(messages) > quota['remaining']):
            return None
        queued = 0
        for slug, body in messages.items():
            fingerprint = sha256(body.encode()).hexdigest() if kind == 'message' else ''
            job_id = await conn.fetchval('''INSERT INTO public.linkedin_outreach_jobs
                (user_id,workspace_id,campaign_id,account_id,kind,profile_slug,body,content_key,approval_key,created_at)
                VALUES ($1::uuid,$2::uuid,$3,$4,$5,$6,$7,$8,$9,clock_timestamp())
                ON CONFLICT DO NOTHING RETURNING id''',
                user.id, user.active_workspace_id, campaign_id, account_id, kind, slug, body, fingerprint, approval)
            queued += job_id is not None
    return queued


async def apply_events(conn, account_id, provider_id):
    await conn.execute('''UPDATE public.linkedin_prospecting_invitations i
        SET status='connected', updated_at=now()
        WHERE i.account_id=$1 AND i.provider_id=$2 AND i.status!='connected'
          AND EXISTS (SELECT 1 FROM public.linkedin_outreach_events e
            WHERE e.account_id=i.account_id AND e.provider_id=i.provider_id AND e.kind='relation.new')''',
        account_id, provider_id)
    await conn.execute('''UPDATE public.linkedin_outreach_jobs j SET accepted_at=(
          SELECT min(e.occurred_at) FROM public.linkedin_outreach_events e
          WHERE e.account_id=j.account_id AND e.provider_id=j.provider_id AND e.kind='relation.new'
            AND e.occurred_at >= j.created_at)
        WHERE j.account_id=$1 AND j.provider_id=$2 AND j.kind='invitation' AND j.status='sent'
          AND j.accepted_at IS NULL''', account_id, provider_id)
    await conn.execute('''WITH replies AS (
        SELECT e.occurred_at, (
          SELECT j.id FROM public.linkedin_outreach_jobs j
          JOIN public.linkedin_outreach_attempts a ON a.job_id=j.id
          WHERE j.account_id=e.account_id AND j.provider_id=e.provider_id AND j.chat_id=e.chat_id
            AND j.kind='message' AND j.status='sent' AND a.started_at <= e.occurred_at
          ORDER BY a.started_at DESC, a.id DESC LIMIT 1
        ) AS job_id FROM public.linkedin_outreach_events e
        WHERE e.account_id=$1 AND e.provider_id=$2 AND e.kind='message.new'
    ), first_reply AS (SELECT job_id,min(occurred_at) AS occurred_at FROM replies GROUP BY job_id)
    UPDATE public.linkedin_outreach_jobs j SET replied_at=least(j.replied_at,r.occurred_at)
    FROM first_reply r WHERE j.id=r.job_id AND (j.replied_at IS NULL OR r.occurred_at < j.replied_at)''',
        account_id, provider_id)


def signed_draft(message, signature):
    return message[:3000 - len(signature) - 2].rstrip() + '\n\n' + signature if signature else message
