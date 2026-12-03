"""Drain confirmed outreach while enforcing the LinkedIn account's schedule."""
import logging

from app.database import get_pool
from app.routers import prospecting
from app.services import prospecting_queue, unipile

logger = logging.getLogger(__name__)


async def claim_outreach():
    async with get_pool().acquire() as conn, conn.transaction():
        await conn.execute('''WITH stale AS (
            UPDATE public.linkedin_outreach_jobs
            SET status='unknown', reason='missing_confirmation', updated_at=now()
            WHERE status='sending' AND updated_at < now() - interval '5 minutes'
            RETURNING id
        ) UPDATE public.linkedin_prospecting_messages m
          SET status='unknown', failure_reason='missing_confirmation'
          FROM stale WHERE m.submission_id=stale.id AND m.status='pending' ''')
        job = await conn.fetchrow('''SELECT j.* FROM public.linkedin_outreach_jobs j
            JOIN public.linkedin_prospecting_accounts a ON a.unipile_account_id=j.account_id
              AND a.user_id=j.user_id AND a.workspace_id=j.workspace_id
            JOIN public.app_users u ON u.id=j.user_id AND u.is_active AND u.deleted_at IS NULL AND lower(u.role)='admin'
            LEFT JOIN public.linkedin_outreach_settings s ON s.account_id=j.account_id
            CROSS JOIN LATERAL (SELECT now() AT TIME ZONE coalesce(s.timezone,'Europe/Paris') AS local_now) t
            WHERE j.status='queued'
              AND extract(isodow FROM t.local_now)::smallint=ANY(coalesce(s.weekdays,ARRAY[1,2,3,4,5]::smallint[]))
              AND t.local_now::time >= coalesce(s.window_start,time '09:00')
              AND t.local_now::time < coalesce(s.window_end,time '18:00')
              AND NOT EXISTS (SELECT 1 FROM public.linkedin_outreach_jobs r
                              WHERE r.account_id=j.account_id AND r.status='sending')
              AND NOT EXISTS (SELECT 1 FROM public.linkedin_outreach_attempts p
                              WHERE p.account_id=j.account_id AND p.started_at > now() - interval '1 minute')
              AND (SELECT count(*) FROM public.linkedin_outreach_attempts p
                   WHERE p.account_id=j.account_id AND p.kind=j.kind
                     AND p.started_at >= (date_trunc('day',t.local_now) AT TIME ZONE coalesce(s.timezone,'Europe/Paris')))
                  < CASE j.kind WHEN 'message' THEN coalesce(s.message_limit,10) ELSE coalesce(s.invitation_limit,10) END
            ORDER BY j.created_at,j.id LIMIT 1 FOR UPDATE OF a,j SKIP LOCKED''')
        if not job:
            return None
        # A concurrent worker may have reserved the account after this statement's snapshot.
        busy = await conn.fetchval('''SELECT EXISTS (SELECT 1 FROM public.linkedin_outreach_jobs
            WHERE account_id=$1 AND status='sending') OR EXISTS (SELECT 1 FROM public.linkedin_outreach_attempts
            WHERE account_id=$1 AND started_at > now() - interval '1 minute')''', job['account_id'])
        if busy:
            return None
        if job['campaign_id'] and not job['chat_id'] and not await conn.fetchval('''SELECT EXISTS (SELECT 1
            FROM public.linkedin_prospecting_contacts WHERE campaign_id=$1 AND profile_slug=$2
            AND added_at IS NOT NULL AND ignored_at IS NULL)''', job['campaign_id'], job['profile_slug']):
            await conn.execute("UPDATE public.linkedin_outreach_jobs SET status='skipped', updated_at=now() WHERE id=$1", job['id'])
            return None
        if job['kind'] == 'message' and not job['chat_id']:
            reserved = await conn.fetchval('''INSERT INTO public.linkedin_prospecting_messages
                (submission_id,user_id,workspace_id,profile_slug,status,campaign_id)
                VALUES ($1,$2,$3,$4,'pending',$5) ON CONFLICT DO NOTHING RETURNING submission_id''',
                job['id'], job['user_id'], job['workspace_id'], job['profile_slug'], job['campaign_id'])
            if not reserved:
                reserved = await conn.fetchval('''UPDATE public.linkedin_prospecting_messages m
                    SET status='pending', failure_reason=NULL, upstream_status=NULL
                    WHERE m.submission_id=$1 AND m.status='failed' AND NOT EXISTS (
                      SELECT 1 FROM public.linkedin_prospecting_messages other
                      WHERE other.campaign_id=m.campaign_id AND other.profile_slug=m.profile_slug
                        AND other.status IN ('pending','sent','unknown'))
                    RETURNING m.submission_id''', job['id'])
            if not reserved:
                await conn.execute("UPDATE public.linkedin_outreach_jobs SET status='skipped', updated_at=now() WHERE id=$1", job['id'])
                return None
        await conn.execute("UPDATE public.linkedin_outreach_jobs SET status='sending', updated_at=now() WHERE id=$1", job['id'])
        await conn.execute('''INSERT INTO public.linkedin_outreach_attempts (job_id,account_id,kind)
            VALUES ($1,$2,$3)''', job['id'], job['account_id'], job['kind'])
    return job


async def deliver_outreach(job, receipt):
    account, slug, body = (job[key] for key in ('account_id', 'profile_slug', 'body'))
    if job['kind'] == 'message':
        async def allow_provider(provider_id):
            async with get_pool().acquire() as conn:
                claimed = await conn.fetchval('''UPDATE public.linkedin_outreach_jobs j SET provider_id=$2
                    WHERE j.id=$1 AND j.status='sending' AND NOT EXISTS (
                      SELECT 1 FROM public.linkedin_outreach_jobs other
                      WHERE other.account_id=j.account_id AND other.provider_id=$2
                        AND other.kind=j.kind AND other.content_key=j.content_key
                        AND other.id<>j.id AND other.status IN ('sent','unknown'))
                    RETURNING j.id''', job['id'], provider_id)
                return claimed is not None
        return await prospecting.send_to_profile(
            account, slug, body, receipt=receipt, allow_provider=allow_provider,
            chat_id=job['chat_id'], provider_id=job['provider_id'],
        )
    try:
        status = await prospecting.process_invitation(account, job['campaign_id'], slug, body, False, receipt=receipt)
    except unipile.UnipileError:
        status = False
    invitation_status = receipt.get('invitation_status')
    if invitation_status in ('sending', 'unknown'):
        return 'unknown', 'missing_confirmation', None
    if invitation_status == 'invited' and status:
        return 'sent', None, None
    if invitation_status in ('connected', 'existing'):
        return 'skipped', 'invitation_exists', None
    return 'failed', receipt.get('reason') or 'send_request', receipt.get('upstream_status')


async def run_outreach_cycle():
    if not unipile.api_origin():
        return
    job = await claim_outreach()
    if not job:
        return
    receipt = {}
    try:
        status, reason, upstream_status = await deliver_outreach(job, receipt)
    except Exception:
        logger.exception('Outreach attempt %s needs review', job['id'])
        status, reason, upstream_status = 'unknown', 'missing_confirmation', None
    async with get_pool().acquire() as conn, conn.transaction():
        await conn.fetchval('''SELECT unipile_account_id FROM public.linkedin_prospecting_accounts
            WHERE unipile_account_id=$1 FOR UPDATE''', job['account_id'])
        updated = await conn.fetchval('''UPDATE public.linkedin_outreach_jobs
            SET status=$2, reason=$3, upstream_status=$4, provider_id=coalesce($5,provider_id),
              chat_id=coalesce($6,chat_id), message_ids=$7, updated_at=now()
            WHERE id=$1 AND status='sending' RETURNING id''',
            job['id'], status, reason, upstream_status, receipt.get('provider_id'), receipt.get('chat_id'),
            receipt.get('message_ids', []))
        if updated and job['kind'] == 'message' and not job['chat_id']:
            await conn.execute('''UPDATE public.linkedin_prospecting_messages
                SET status=$2, failure_reason=$3, upstream_status=$4
                WHERE submission_id=$1 AND status='pending' ''',
                job['id'], 'failed' if status == 'skipped' else status, reason, upstream_status)
            if status == 'sent' and job['campaign_id']:
                await conn.execute('''UPDATE public.linkedin_prospecting_contacts SET draft_message=$3
                    WHERE campaign_id=$1 AND profile_slug=$2''', job['campaign_id'], job['profile_slug'], job['body'])
        if updated and receipt.get('provider_id'):
            await prospecting_queue.apply_events(conn, job['account_id'], receipt['provider_id'])
