"""LinkedIn account linking and outreach from SocialAI."""
import asyncio
import csv
import hmac
import io
import json
import re
import time
from datetime import datetime, time as datetime_time, timedelta, timezone
from typing import Literal
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
from asyncpg import UniqueViolationError
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.config import get_settings
from app.database import get_pool
from app.dependencies.auth import require_admin
from app.i18n import resolve_locale, translate
from app.public_origin import resolve_public_origin
from app.security import new_oauth_state, oauth_state_hash
from app.services import ai, prospecting_queue, unipile
from app.templating import templates


router = APIRouter(tags=['Prospecting'])
PAGE = '/app/prospecting'
PROVIDER = 'unipile_linkedin'
ACCOUNT_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
# Allow two 25-second Unipile calls per recipient within the proxy's 300-second timeout.
MAX_RECIPIENTS = 5
CampaignSection = Literal['suggestions', 'contacts', 'ignored']
CONFIRMATION_TTL = 900
photo_requests = asyncio.Semaphore(3)

CONTACT_DELIVERY = """LEFT JOIN LATERAL (
  SELECT messages.status FROM (
    SELECT m.status,m.created_at FROM public.linkedin_prospecting_messages m
    WHERE m.campaign_id=c.campaign_id AND m.profile_slug=c.profile_slug
    UNION ALL
    SELECT j.status,j.created_at FROM public.linkedin_outreach_jobs j
    WHERE j.campaign_id=c.campaign_id AND j.profile_slug=c.profile_slug
      AND j.account_id=a.unipile_account_id AND j.kind='message'
      AND j.status NOT IN ('cancelled','skipped')
  ) messages
  ORDER BY (messages.status IN ('queued','paused','sending','pending','sent','unknown')) DESC,
    messages.created_at DESC LIMIT 1
) delivery ON true"""
CONTACT_MESSAGE_BLOCKED = {
    'pending': 'prospecting.status.pending',
    'sent': 'prospecting.status.sent',
    'unknown': 'prospecting.status.unknown',
    'queued': 'prospecting.outreach.status.queued',
    'paused': 'prospecting.outreach.status.paused',
    'sending': 'prospecting.outreach.status.sending',
}

OUTREACH_FOLLOW_UP = """a.unipile_account_id IS NOT NULL AND j.status='sent' AND (
  (j.kind='invitation' AND j.accepted_at IS NOT NULL
    AND (j.campaign_id IS NULL OR (c.added_at IS NOT NULL AND c.ignored_at IS NULL))
    AND NOT EXISTS (
      SELECT 1 FROM public.linkedin_outreach_jobs m
      WHERE m.account_id=j.account_id AND m.user_id=j.user_id AND m.workspace_id=j.workspace_id
        AND m.campaign_id IS NOT DISTINCT FROM j.campaign_id
        AND (m.profile_slug=j.profile_slug OR m.provider_id=j.provider_id)
        AND m.kind='message' AND m.status IN ('queued','paused','sending','sent','unknown')
    ) AND NOT EXISTS (
      SELECT 1 FROM public.linkedin_prospecting_messages m
      WHERE m.campaign_id=j.campaign_id AND m.profile_slug=j.profile_slug
        AND m.status IN ('pending','sent','unknown')
    )
  )
  OR (j.kind='message' AND j.replied_at IS NOT NULL AND j.chat_id IS NOT NULL AND j.provider_id IS NOT NULL
    AND NOT EXISTS (
      SELECT 1 FROM public.linkedin_outreach_jobs m
      WHERE m.account_id=j.account_id AND m.user_id=j.user_id AND m.workspace_id=j.workspace_id
        AND m.kind='message' AND m.chat_id=j.chat_id AND m.provider_id=j.provider_id
        AND (
          (m.status='sent' AND (m.updated_at,m.created_at,m.id)>(j.updated_at,j.created_at,j.id))
          OR (m.status IN ('queued','paused','sending','unknown') AND m.created_at>=j.replied_at)
        )
    )
  )
)"""


async def search_options(request: Request, search_criteria: str = Form(default='', max_length=1200),
                         search_exclusions: str = Form(default='', max_length=1200),
                         search_max_profiles: int | None = Form(default=None, ge=1, le=30),
                         search_min_score: int | None = Form(default=None, ge=0, le=100)):
    form = await request.form()
    return {
        'search_criteria': search_criteria.strip() if 'search_criteria' in form else None,
        'search_exclusions': search_exclusions.strip() if 'search_exclusions' in form else None,
        'search_max_profiles': search_max_profiles,
        'search_min_score': search_min_score,
    }


class ConnectionNotification(BaseModel):
    status: str
    account_id: str = Field(max_length=128)
    name: str = Field(max_length=128)


def form_token(request, user):
    session = request.cookies.get(get_settings().session_cookie_name, '')
    context = f'linkedin-prospecting:{user.active_workspace_id}'.encode()
    return hmac.digest(session.encode(), context, 'sha256').hex() if session else ''


def check_form(request, user, csrf):
    token = form_token(request, user)
    if not token or not hmac.compare_digest(csrf.encode(), token.encode()):
        raise HTTPException(403)


def notice(status, campaign_id=None, slug=None, *, section=None):
    location = f'{PAGE}/campaigns/{campaign_id}' if campaign_id else PAGE
    if campaign_id and slug:
        location += '/prospects/' + quote(slug, safe='')
    params = {'section': section} if campaign_id and section and not slug else {}
    location += '?' + urlencode({**params, 'result': status})
    return RedirectResponse(location, status_code=303)


async def outreach_confirmation(request, user, csrf, account, campaign_id, *, confirmation,
                                kind, payload, recipients, blocked=(), spread=False, back_url=None):
    """Bind the final POST to the exact action and texts shown in the preview."""
    now = int(time.time())
    settings = get_settings()
    key = request.cookies.get(settings.session_cookie_name)
    if not key:
        raise HTTPException(403)
    async with get_pool().acquire() as conn:
        quota = await prospecting_queue.quota_for(conn, account['unipile_account_id'], kind)

    def signature(expires):
        body = json.dumps([
            'prospecting-confirmation', str(user.id), str(user.active_workspace_id), str(campaign_id),
            account['unipile_account_id'], request.url.path, kind, expires, payload,
        ], sort_keys=True, ensure_ascii=False)
        return hmac.digest(key.encode(), body.encode(), 'sha256').hex()

    if confirmation:
        match = re.fullmatch(r'(\d{1,12})\.([0-9a-f]{64})', confirmation)
        if match:
            expires = int(match[1])
            if not (now <= expires <= now + CONFIRMATION_TTL and hmac.compare_digest(signature(expires), match[2])):
                return notice('confirmation_expired', campaign_id)
            if quota['limit'] and (spread or len(recipients) <= quota['remaining']):
                return None
        else:
            return notice('confirmation_expired', campaign_id)

    expires = now + CONFIRMATION_TTL
    fields = [(name, value) for name, values in payload.items()
              for value in (values if isinstance(values, list) else [values])]
    campaign_url = back_url or (f'{PAGE}/campaigns/{campaign_id}?section=contacts' if campaign_id else PAGE)
    return templates.TemplateResponse(request, 'prospecting_confirmation.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'action': request.url.path,
        'campaign_url': campaign_url, 'kind': kind, 'account': account, 'recipients': recipients,
        'blocked': blocked, 'fields': fields, 'csrf': csrf, 'confirmation': f'{expires}.{signature(expires)}',
        'quota': quota, 'needs_spread': len(recipients) > quota['remaining'],
    }, headers={'Cache-Control': 'no-store'})


def normalize_outreach_text(text):
    return text.replace('\r\n', '\n').replace('\r', '\n').strip()


async def connected_account(conn, user):
    return await conn.fetchrow('''SELECT a.unipile_account_id, a.display_name, s.tone, s.signature
        FROM public.linkedin_prospecting_accounts a LEFT JOIN public.linkedin_outreach_settings s
          ON s.account_id=a.unipile_account_id
        WHERE a.user_id=$1::uuid AND a.workspace_id=$2::uuid''',
        user.id, user.active_workspace_id)


async def owned_campaign(conn, user, campaign_id):
    campaign = await conn.fetchrow('''SELECT id, name, target, goal, offer, search_keywords, search_status,
        search_progress, search_result, search_stage, search_criteria, search_exclusions,
        search_max_profiles, search_min_score, search_run_id, search_url, search_next_page
        FROM public.linkedin_prospecting_campaigns
        WHERE id=$1 AND user_id=$2::uuid AND workspace_id=$3::uuid''', campaign_id, user.id, user.active_workspace_id)
    if not campaign:
        raise HTTPException(404)
    return campaign


@router.get('/prospecting', response_class=HTMLResponse)
async def index(request: Request, result: str = '', campaign_id: UUID | None = None, user=Depends(require_admin)):
    if campaign_id:
        return notice(result, campaign_id)
    return await render_page(request, user, result)


@router.get('/prospecting/followers', response_class=HTMLResponse)
async def followers_page(request: Request, offset: int = Query(0, ge=0),
                         cursor: str | None = Query(None, max_length=4000), user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        account = await connected_account(conn, user)
    followers, next_page, error = [], {}, False
    if account:
        try:
            items, next_page = await unipile.list_followers(account['unipile_account_id'], offset=offset, cursor=cursor)
        except unipile.UnipileError:
            error = True
        else:
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = item.get('display_name') or item.get('name')
                if not isinstance(name, str) or not name.strip():
                    continue
                profile = item.get('profile_url')
                slug = None
                if isinstance(profile, str):
                    try:
                        slug = unipile.profile_slug(profile)
                    except ValueError:
                        pass
                headline = item.get('description') or item.get('headline')
                followers.append({'name': name, 'headline': headline if isinstance(headline, str) else '',
                                  'url': 'https://www.linkedin.com/in/' + quote(slug, safe='') if slug else ''})
    return templates.TemplateResponse(request, 'prospecting_followers.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'account': account, 'followers': followers,
        'error': error, 'next_query': urlencode(next_page),
        'previous_offset': max(0, offset - unipile.FOLLOWERS_PAGE_SIZE) if offset and not cursor else None,
        'has_cursor': bool(cursor),
    }, headers={'Cache-Control': 'no-store'})


@router.get('/prospecting/campaigns/new', response_class=HTMLResponse)
async def new_campaign(request: Request, user=Depends(require_admin)):
    return await render_page(request, user, '', view='new')


@router.get('/prospecting/campaigns/{campaign_id}', response_class=HTMLResponse)
async def campaign_detail(request: Request, campaign_id: UUID, result: str = '',
                          section: CampaignSection = 'suggestions', user=Depends(require_admin)):
    return await render_page(request, user, result, campaign_id, view='detail', section=section)


@router.get('/prospecting/campaigns/{campaign_id}/prospects/{slug}', response_class=HTMLResponse)
async def prospect_detail(request: Request, campaign_id: UUID, slug: str, result: str = '',
                          user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        campaign = await owned_campaign(conn, user, campaign_id)
        account = await connected_account(conn, user)
        account_id = account['unipile_account_id'] if account else None
        contact = await conn.fetchrow('''SELECT c.*, i.status AS invitation_status, i.updated_at AS invitation_updated_at
            FROM public.linkedin_prospecting_contacts c
            LEFT JOIN public.linkedin_prospecting_invitations i ON i.provider_id=c.provider_id AND i.account_id=$3
            WHERE c.campaign_id=$1 AND c.profile_slug=$2 AND (c.ignored_at IS NOT NULL OR c.added_at IS NOT NULL
              OR (c.is_qualified AND ($4::uuid IS NULL OR c.qualification_run_id=$4)))''',
            campaign_id, slug, account_id, campaign.get('search_run_id'))
        if not contact:
            raise HTTPException(404)
        history = await conn.fetch('''SELECT status, failure_reason, upstream_status, created_at
            FROM public.linkedin_prospecting_messages
            WHERE campaign_id=$1 AND profile_slug=$2 ORDER BY created_at DESC LIMIT 20''', campaign_id, slug)
        timeline = await prospecting_queue.conversation_history(conn, user, account_id, campaign_id, slug) if account_id else []

    profile, posts = {}, []
    opaque = unipile.is_opaque_linkedin_id(slug)
    if account_id and unipile.api_origin() and not opaque:
        async with photo_requests:
            try:
                profile = await asyncio.wait_for(unipile.get_profile(account_id, slug, detailed=True), timeout=12)
            except (unipile.UnipileError, asyncio.TimeoutError):
                pass
        provider_id = unipile.linkedin_provider_id(profile)
        if provider_id and profile.get('posts_count') != 0:
            async with photo_requests:
                try:
                    response = await asyncio.wait_for(unipile.recent_profile_posts(account_id, provider_id), timeout=8)
                    items = response.get('data') or response.get('items')
                    if isinstance(items, list):
                        for item in items[:3]:
                            text = item.get('text') if isinstance(item, dict) else None
                            if isinstance(text, str) and text.strip():
                                posts.append(text.strip()[:360])
                except (unipile.UnipileError, asyncio.TimeoutError):
                    pass
    connected = unipile.linkedin_connected(profile) or contact.get('invitation_status') == 'connected'
    scores = contact.get('criterion_scores') or {}
    if isinstance(scores, str):
        scores = json.loads(scores)
    return templates.TemplateResponse(request, 'prospecting_prospect.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'campaign': campaign, 'contact': contact,
        'profile': unipile.linkedin_profile_sections(profile), 'posts': posts, 'history': history, 'timeline': timeline, 'scores': scores,
        'profile_loaded': bool(profile), 'opaque': opaque, 'connected': connected,
        'photo': unipile.linkedin_photo(profile) or contact.get('photo_url'),
        'can_outreach': bool(account_id and unipile.api_origin() and contact['added_at'] and not contact['ignored_at'] and not opaque),
        'locked': bool(history and history[0]['status'] in ('pending', 'sent', 'unknown')),
        'csrf': form_token(request, user), 'submission_id': uuid4(), 'result': result,
    }, headers={'Cache-Control': 'no-store'})


@router.get('/prospecting/campaigns/{campaign_id}/photos/{slug}', include_in_schema=False)
async def contact_photo(campaign_id: UUID, slug: str, user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        exists = await conn.fetchval('''SELECT EXISTS (SELECT 1 FROM public.linkedin_prospecting_contacts
            WHERE campaign_id=$1 AND profile_slug=$2)''', campaign_id, slug)
        account = await connected_account(conn, user) if exists else None
    headers = {'Cache-Control': 'private, max-age=120', 'Referrer-Policy': 'no-referrer'}
    if not account:
        return Response(status_code=404, headers=headers)
    try:
        async with photo_requests:
            profile = await asyncio.wait_for(unipile.get_profile(account['unipile_account_id'], slug), timeout=8)
    except (unipile.UnipileError, asyncio.TimeoutError):
        return Response(status_code=404, headers=headers)
    url = unipile.linkedin_photo(profile)
    if not url:
        return Response(status_code=404, headers=headers)
    async with get_pool().acquire() as conn:
        await conn.execute('''UPDATE public.linkedin_prospecting_contacts SET photo_url=$3
            WHERE campaign_id=$1 AND profile_slug=$2''', campaign_id, slug, url)
    return RedirectResponse(url, status_code=302, headers=headers)


async def campaign_statistics(conn, user, campaign_id=None):
    return await conn.fetch('''SELECT c.id, c.name, c.search_status, c.search_progress, c.search_result, c.search_stage,
        count(p.profile_slug) FILTER (WHERE c.search_run_id IS NULL OR p.qualification_run_id=c.search_run_id)::int AS found,
        count(p.profile_slug) FILTER (WHERE p.is_qualified AND
            (c.search_run_id IS NULL OR p.qualification_run_id=c.search_run_id))::int AS qualified,
        count(p.profile_slug) FILTER (WHERE p.review_completed AND p.qualification_run_id=c.search_run_id)::int AS reviewed,
        count(p.profile_slug) FILTER (WHERE p.review_completed AND NOT p.is_qualified
            AND p.qualification_run_id=c.search_run_id)::int AS excluded,
        count(p.added_at)::int AS added,
        count(*) FILTER (WHERE p.added_at IS NOT NULL AND invitation.status='invited')::int AS invited,
        count(*) FILTER (WHERE p.added_at IS NOT NULL AND invitation.status='connected')::int AS connected,
        count(*) FILTER (WHERE delivery.status='sent')::int AS sent,
        count(*) FILTER (WHERE delivery.status='failed')::int AS failed,
        count(*) FILTER (WHERE delivery.status IN ('pending','unknown'))::int AS review,
        coalesce(max(outreach.replies),0)::int AS replies
        FROM public.linkedin_prospecting_campaigns c
        LEFT JOIN public.linkedin_prospecting_contacts p ON p.campaign_id=c.id
        LEFT JOIN public.linkedin_prospecting_accounts a ON a.user_id=c.user_id AND a.workspace_id=c.workspace_id
        LEFT JOIN public.linkedin_prospecting_invitations invitation
            ON invitation.provider_id=p.provider_id AND invitation.account_id=a.unipile_account_id
        LEFT JOIN LATERAL (SELECT m.status FROM public.linkedin_prospecting_messages m
            WHERE m.campaign_id=p.campaign_id AND m.profile_slug=p.profile_slug
            ORDER BY m.created_at DESC LIMIT 1) delivery ON true
        LEFT JOIN LATERAL (SELECT count(DISTINCT j.profile_slug)::int AS replies
            FROM public.linkedin_outreach_jobs j WHERE j.campaign_id=c.id AND j.replied_at IS NOT NULL) outreach ON true
        WHERE c.user_id=$1::uuid AND c.workspace_id=$2::uuid AND ($3::uuid IS NULL OR c.id=$3)
        GROUP BY c.id ORDER BY c.created_at DESC, c.id DESC''', user.id, user.active_workspace_id, campaign_id)


@router.get('/prospecting/progress', response_class=JSONResponse)
async def search_progress(request: Request, campaign_id: UUID | None = None, user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        rows = await campaign_statistics(conn, user, campaign_id)
    if campaign_id and not rows:
        raise HTTPException(404)
    response = []
    locale = resolve_locale(request)
    for row in rows:
        entry = dict(row)
        entry['id'] = str(row['id'])
        entry['status_label'] = translate('prospecting.search_status.' + row['search_status'], locale)
        entry['result_label'] = translate('prospecting.result.' + row['search_result'], locale) if row['search_result'] else ''
        stage = row.get('search_stage')
        entry['stage_label'] = translate('prospecting.stage.' + stage, locale) if stage and row['search_status'] == 'running' else ''
        response.append(entry)
    return JSONResponse(response, headers={'Cache-Control': 'no-store'})


async def render_page(request, user, result, campaign_id=None, brief=None, view='list', section='suggestions'):
    async with get_pool().acquire() as conn:
        account = await connected_account(conn, user)
        campaigns = await campaign_statistics(conn, user, campaign_id) if view != 'new' else []
        campaign = await owned_campaign(conn, user, campaign_id) if campaign_id else None
        contacts = await conn.fetch(f'''SELECT c.*,delivery.status,invitation.status AS invitation_status,reply.id AS reply_job_id,
            EXISTS (SELECT 1 FROM public.linkedin_outreach_jobs j WHERE j.campaign_id=c.campaign_id
              AND j.profile_slug=c.profile_slug AND j.account_id=a.unipile_account_id
              AND j.kind='invitation' AND j.status IN ('queued','paused','sending','unknown')) AS invitation_in_progress
            FROM public.linkedin_prospecting_contacts c
            LEFT JOIN public.linkedin_prospecting_accounts a ON a.unipile_account_id=$2
            {CONTACT_DELIVERY}
            LEFT JOIN public.linkedin_prospecting_invitations invitation
                ON invitation.provider_id=c.provider_id AND invitation.account_id=$2
            LEFT JOIN LATERAL (
                SELECT j.id FROM public.linkedin_outreach_jobs j WHERE j.campaign_id=c.campaign_id
                  AND j.profile_slug=c.profile_slug AND j.account_id=a.unipile_account_id
                  AND j.kind='message' AND ({OUTREACH_FOLLOW_UP})
                ORDER BY j.replied_at DESC,j.id DESC LIMIT 1
            ) reply ON true
            WHERE c.campaign_id=$1 AND (c.ignored_at IS NOT NULL OR c.added_at IS NOT NULL OR (c.is_qualified AND
                ($3::uuid IS NULL OR c.qualification_run_id=$3)))
            ORDER BY CASE WHEN $4::boolean AND c.qualification_run_id=$3 THEN c.search_position END NULLS LAST,
                relevance DESC, display_name, profile_slug''',
            campaign_id, account['unipile_account_id'] if account else None, campaign.get('search_run_id'),
            bool(campaign.get('search_url'))) if campaign else []
        history = await conn.fetch('''SELECT m.profile_slug, m.status, m.created_at, m.failure_reason,
            m.upstream_status, c.display_name
            FROM public.linkedin_prospecting_messages m
            LEFT JOIN public.linkedin_prospecting_contacts c
                ON c.campaign_id=m.campaign_id AND c.profile_slug=m.profile_slug
            WHERE m.user_id=$1::uuid AND m.workspace_id=$2::uuid AND m.campaign_id IS NOT DISTINCT FROM $3::uuid
            ORDER BY m.created_at DESC LIMIT 20''', user.id, user.active_workspace_id, campaign_id)
    return templates.TemplateResponse(request, 'prospecting.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'account': account, 'history': history,
        'configured': bool(unipile.api_origin()), 'unipile_v2': unipile.uses_v2(),
        'csrf': form_token(request, user), 'submission_id': uuid4(),
        'result': result, 'max_recipients': MAX_RECIPIENTS,
        'campaigns': campaigns, 'campaign': campaign, 'contacts': contacts,
        'message_blocked_statuses': CONTACT_MESSAGE_BLOCKED,
        'is_opaque_linkedin_id': unipile.is_opaque_linkedin_id,
        'brief': brief or {},
        'view': view, 'section': section,
    }, headers={'Cache-Control': 'no-store'})

@router.post('/prospecting/campaigns/draft')
async def draft_campaign(request: Request, csrf: str = Form(), name: str = Form(default='', max_length=120),
                         target: str = Form(default='', max_length=1200), goal: str = Form(default='', max_length=1200),
                         offer: str = Form(default='', max_length=1200), offer_prompt: str = Form(default='', max_length=1200),
                         keywords: str = Form(default='', max_length=220), options=Depends(search_options),
                         user=Depends(require_admin)):
    check_form(request, user, csrf)
    brief = {'name': name.strip(), 'target': target.strip(), 'goal': goal.strip(), 'offer': offer.strip()}
    form = {**brief, **options, 'offer_prompt': offer_prompt.strip(), 'keywords': keywords.strip()}
    if not any((form['offer_prompt'], brief['target'], brief['offer'])):
        return await render_page(request, user, 'draft_target_required', brief=form, view='new')
    if form['offer_prompt']:
        brief['offer_prompt'] = form['offer_prompt']
    try:
        draft = await asyncio.wait_for(ai.draft_prospecting_campaign(brief, resolve_locale(request)), timeout=45)
    except (ai.AIGenerationError, httpx.HTTPError, asyncio.TimeoutError):
        return await render_page(request, user, 'draft_failed', brief=form, view='new')
    if draft.get('questions'):
        return await render_page(request, user, '', brief={**form, 'questions': draft['questions']}, view='new')
    generated = [key for key, value in draft.items() if value != form.get(key)]
    return await render_page(request, user, 'campaign_draft_ready',
                             brief={**form, **draft, 'generated': generated}, view='new')


@router.post('/prospecting/campaigns')
async def create_campaign(request: Request, csrf: str = Form(), name: str = Form(max_length=120),
                          target: str = Form(max_length=1200), goal: str = Form(default='', max_length=1200),
                          offer: str = Form(default='', max_length=1200), keywords: str = Form(default='', max_length=220),
                          offer_prompt: str = Form(default='', max_length=1200),
                          intent: str = Form(default='save', pattern='^(save|launch)$'),
                          options=Depends(search_options), user=Depends(require_admin)):
    check_form(request, user, csrf)
    launch = intent == 'launch'
    brief = {'name': name.strip(), 'target': target.strip(), 'goal': goal.strip(), 'offer': offer.strip(),
             'keywords': keywords.strip(), 'offer_prompt': offer_prompt.strip(), **options}
    if not brief['name'] or (launch and not all(brief[key] for key in ('target', 'goal', 'offer'))):
        return await render_page(request, user, 'brief_required' if brief['name'] else 'campaign_name_required',
                                 brief=brief, view='new')
    if launch and not unipile.api_origin():
        return await render_page(request, user, 'configuration', brief=brief, view='new')
    async with get_pool().acquire() as conn:
        campaign_id = await conn.fetchval('''INSERT INTO public.linkedin_prospecting_campaigns
            (user_id, workspace_id, name, target, goal, offer, search_criteria, search_exclusions,
             search_max_profiles, search_min_score, search_status, search_locale, search_keywords)
            SELECT $1::uuid,$2::uuid,$3::text,$4::text,$5::text,$6::text,$7::text,$8::text,$9::int,$10::int,
                   $11::text,$12::text,$13::text
            WHERE $11::text != 'queued' OR EXISTS (SELECT 1 FROM public.linkedin_prospecting_accounts
                WHERE user_id=$1::uuid AND workspace_id=$2::uuid)
            RETURNING id''',
            user.id, user.active_workspace_id, brief['name'], brief['target'], brief['goal'],
            brief['offer'] or brief['offer_prompt'],
            options['search_criteria'] or '', options['search_exclusions'] or '',
            options['search_max_profiles'] or 30, 60 if options['search_min_score'] is None else options['search_min_score'],
            'queued' if launch else 'idle', resolve_locale(request), brief['keywords'])
    if not campaign_id:
        return await render_page(request, user, 'not_connected', brief=brief, view='new')
    return notice('search_queued' if launch else 'campaign_created', campaign_id)


@router.post('/prospecting/campaigns/{campaign_id}/brief')
async def update_campaign_brief(request: Request, campaign_id: UUID, csrf: str = Form(),
                               target: str = Form(max_length=1200), goal: str = Form(max_length=1200),
                               offer: str = Form(max_length=1200), name: str | None = Form(default=None, max_length=120),
                               options=Depends(search_options), user=Depends(require_admin)):
    check_form(request, user, csrf)
    brief = [value.strip() for value in (target, goal, offer)]
    if not all(brief):
        return notice('brief_required', campaign_id)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        updated = await conn.execute('''UPDATE public.linkedin_prospecting_campaigns
            SET target=$2, goal=$3, offer=$4, name=COALESCE(NULLIF($7,''),name),
                search_criteria=COALESCE($8,search_criteria), search_exclusions=COALESCE($9,search_exclusions),
                search_max_profiles=COALESCE($10,search_max_profiles), search_min_score=COALESCE($11,search_min_score)
            WHERE id=$1 AND user_id=$5::uuid AND workspace_id=$6::uuid
              AND search_status NOT IN ('queued','running')''',
            campaign_id, *brief, user.id, user.active_workspace_id, (name or '').strip(), *options.values())
    return notice('search_busy' if updated == 'UPDATE 0' else 'brief_saved', campaign_id)


@router.post('/prospecting/campaigns/{campaign_id}/search')
async def search_campaign(request: Request, campaign_id: UUID, csrf: str = Form(),
                          keywords: str = Form(default='', max_length=220),
                          search_url: str | None = Form(default=None, max_length=8192), user=Depends(require_admin)):
    return await queue_campaign_search(request, campaign_id, csrf, user, keywords=keywords.strip(), search_url=search_url)


@router.post('/prospecting/campaigns/{campaign_id}/search-more')
async def search_more(request: Request, campaign_id: UUID, csrf: str = Form(), user=Depends(require_admin)):
    return await queue_campaign_search(request, campaign_id, csrf, user, append=True)


async def queue_campaign_search(request, campaign_id, csrf, user, *, keywords='', search_url=None, append=False):
    check_form(request, user, csrf)
    if search_url is not None:
        try:
            search_url = unipile.linkedin_people_search_url(search_url)
        except ValueError:
            return notice('search_url_invalid', campaign_id)
    async with get_pool().acquire() as conn:
        campaign = await owned_campaign(conn, user, campaign_id)
        if not (search_url or (append and campaign.get('search_url')) or campaign['target'].strip()):
            return notice('brief_required', campaign_id)
        if not await connected_account(conn, user):
            return notice('not_connected', campaign_id)
        if campaign['search_status'] in ('queued', 'running'):
            return notice('search_busy', campaign_id)
        if append and campaign.get('search_url') and campaign.get('search_next_page') is None:
            return notice('search_url_complete', campaign_id)
        updated = await conn.execute('''UPDATE public.linkedin_prospecting_campaigns
            SET search_status='queued', search_progress=0, search_result='', search_stage='',
                search_keywords=CASE WHEN $4 THEN search_keywords ELSE $2 END,
                search_locale=$3, search_append=$4,
                search_url=CASE WHEN $4 THEN search_url ELSE $5 END,
                search_next_page=CASE WHEN $4 THEN search_next_page ELSE NULL END
            WHERE id=$1 AND search_status NOT IN ('queued','running')
              AND (NOT $4 OR (search_run_id IS NOT NULL AND (search_url IS NULL OR search_next_page IS NOT NULL)))''',
            campaign_id, keywords, resolve_locale(request), append, search_url)
    return notice('search_busy' if updated == 'UPDATE 0' else 'search_queued', campaign_id)


@router.post('/prospecting/campaigns/{campaign_id}/stop-search')
async def stop_search(request: Request, campaign_id: UUID, csrf: str = Form(), user=Depends(require_admin)):
    check_form(request, user, csrf)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        await conn.execute('''UPDATE public.linkedin_prospecting_campaigns
            SET search_status='stopped', search_result='search_stopped', search_lease=NULL
            WHERE id=$1 AND user_id=$2::uuid AND workspace_id=$3::uuid
              AND search_status IN ('queued','running')''',
            campaign_id, user.id, user.active_workspace_id)
    return RedirectResponse(f'{PAGE}/campaigns/{campaign_id}', status_code=303)


@router.post('/prospecting/campaigns/{campaign_id}/contacts')
async def add_contacts(request: Request, campaign_id: UUID, csrf: str = Form(),
                       slugs: list[str] = Form(default=[]), single: str = Form(default='', max_length=160),
                       user=Depends(require_admin)):
    check_form(request, user, csrf)
    selected = [single] if single else list(dict.fromkeys(slugs))
    form = await request.form()
    drafts = []
    for slug in selected:
        message = form.get(f'message:{slug}', '')
        if not isinstance(message, str) or len(message.strip()) > 3000:
            return notice('personalized_messages_required', campaign_id)
        drafts.append(message.strip() or None)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        updated = await conn.execute('''UPDATE public.linkedin_prospecting_contacts AS contact
            SET added_at=now(), draft_message=COALESCE(selected.draft, contact.draft_message)
            FROM unnest($2::text[], $3::text[]) AS selected(slug, draft)
            WHERE contact.campaign_id=$1 AND contact.added_at IS NULL AND contact.ignored_at IS NULL
              AND contact.profile_slug=selected.slug
              AND contact.is_qualified AND EXISTS (
                  SELECT 1 FROM public.linkedin_prospecting_campaigns c WHERE c.id=contact.campaign_id
                  AND (c.search_run_id IS NULL OR c.search_run_id=contact.qualification_run_id)
              )''',
            campaign_id, selected, drafts)
    if updated == 'UPDATE 0':
        return notice('pick_contacts', campaign_id)
    return notice('contacts_added', campaign_id, section='contacts')


@router.post('/prospecting/campaigns/{campaign_id}/save-message')
async def save_message(request: Request, campaign_id: UUID, csrf: str = Form(),
                       single: str = Form(max_length=160), detail: bool = False,
                       section: CampaignSection | None = Form(default=None), user=Depends(require_admin)):
    check_form(request, user, csrf)
    form = await request.form()
    message = form.get(f'message:{single}')
    if not isinstance(message, str) or not 0 < len(message.strip()) <= 3000:
        return notice('personalized_messages_required', campaign_id, single if detail else None, section=section)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        updated = await conn.execute('''UPDATE public.linkedin_prospecting_contacts AS contact SET draft_message=$3
            WHERE campaign_id=$1 AND profile_slug=$2 AND ignored_at IS NULL AND NOT EXISTS (
                SELECT 1 FROM public.linkedin_prospecting_messages AS delivery
                WHERE delivery.campaign_id=contact.campaign_id AND delivery.profile_slug=contact.profile_slug
                  AND delivery.status IN ('pending', 'sent', 'unknown')
            )''', campaign_id, single, normalize_outreach_text(message))
    return notice('message_saved' if updated != 'UPDATE 0' else 'message_unavailable',
                  campaign_id, single if detail else None, section=section)


@router.post('/prospecting/campaigns/{campaign_id}/ignore')
async def ignore_contacts(request: Request, campaign_id: UUID, csrf: str = Form(), restore: bool = False,
                          slugs: list[str] = Form(default=[]), single: str = Form(default='', max_length=160),
                          section: CampaignSection | None = Form(default=None),
                          user=Depends(require_admin)):
    check_form(request, user, csrf)
    selected = [single] if single else list(dict.fromkeys(slugs))
    if not selected:
        return notice('pick_contacts', campaign_id, section=section)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        result = await conn.execute('''UPDATE public.linkedin_prospecting_contacts
            SET ignored_at=CASE WHEN $3::boolean THEN NULL ELSE now() END
            WHERE campaign_id=$1 AND profile_slug=ANY($2::text[])
              AND (ignored_at IS NOT NULL)=$3''', campaign_id, selected, restore)
    return notice('pick_contacts' if result == 'UPDATE 0' else ('contacts_restored' if restore else 'contacts_ignored'),
                  campaign_id, section=section)


@router.post('/prospecting/campaigns/{campaign_id}/export')
async def export_contacts(request: Request, campaign_id: UUID, csrf: str = Form(),
                          slugs: list[str] = Form(default=[]), user=Depends(require_admin)):
    check_form(request, user, csrf)
    if not slugs:
        return notice('pick_contacts', campaign_id)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        rows = await conn.fetch('''SELECT profile_slug, display_name, headline, company, location, industry,
            relevance, reason FROM public.linkedin_prospecting_contacts
            WHERE campaign_id=$1 AND profile_slug=ANY($2::text[]) ORDER BY display_name, profile_slug''',
            campaign_id, list(dict.fromkeys(slugs)))
    output = io.StringIO()
    writer = csv.writer(output)
    locale = resolve_locale(request)
    writer.writerow([translate('prospecting.' + key, locale) for key in
                     ('contact_profile', 'job_title', 'company', 'location', 'industry', 'score', 'fit', 'linkedin_profile')])
    for row in rows:
        slug = row['profile_slug']
        link = '' if unipile.is_opaque_linkedin_id(slug) else 'https://www.linkedin.com/in/' + slug
        values = [row['display_name'], row['headline'], row['company'], row['location'], row['industry'],
                  row['relevance'] if row['reason'] else '', row['reason'], link]
        writer.writerow(["'" + value if isinstance(value, str) and
                         (value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')))
                         else value for value in values])
    return Response('\ufeff' + output.getvalue(), media_type='text/csv',
                    headers={'Content-Disposition': 'attachment; filename="prospects.csv"', 'Cache-Control': 'no-store'})


@router.post('/prospecting/campaigns/{campaign_id}/draft-messages')
async def draft_messages(request: Request, campaign_id: UUID, csrf: str = Form(),
                         slugs: list[str] = Form(default=[]), single: str = Form(default='', max_length=160),
                         tone: str = Form(default='', pattern='^(|formal|friendly|direct|casual)$'),
                         detail: bool = False, user=Depends(require_admin)):
    check_form(request, user, csrf)
    slugs = [single] if single else list(dict.fromkeys(slugs))
    destination = single if detail else None
    if not slugs:
        return notice('pick_contacts', campaign_id)
    if len(slugs) > MAX_RECIPIENTS:
        return notice('too_many_profiles', campaign_id)
    async with get_pool().acquire() as conn:
        campaign = await owned_campaign(conn, user, campaign_id)
        account = await connected_account(conn, user)
        contacts = await conn.fetch('''SELECT profile_slug, display_name, headline, location
            FROM public.linkedin_prospecting_contacts c WHERE campaign_id=$1 AND ignored_at IS NULL
              AND added_at IS NOT NULL
              AND profile_slug=ANY($2::text[]) ORDER BY profile_slug''', campaign_id, slugs)
    if not account:
        return notice('not_connected', campaign_id, destination)
    if len(contacts) != len(slugs):
        return notice('pick_contacts', campaign_id, destination)
    if not campaign['goal'] or not campaign['offer']:
        return notice('brief_required', campaign_id, destination)

    async def describe(contact):
        profile = {}
        try:
            profile = await unipile.get_profile(account['unipile_account_id'], contact['profile_slug'])
        except unipile.UnipileError:
            pass
        return {
            'first_name': str(profile.get('first_name') or '')[:120],
            'headline': str(profile.get('headline') or profile.get('description') or contact['headline'])[:400],
            'location': str(contact['location'])[:160],
        }

    profiles = await asyncio.gather(*(describe(contact) for contact in contacts))
    brief = {key: campaign[key] for key in ('target', 'goal', 'offer')}
    brief['tone'] = tone or account.get('tone') or prospecting_queue.DEFAULTS['tone']
    try:
        generated = await asyncio.wait_for(ai.draft_prospecting_messages(
            brief, [{'index': i, **profile} for i, profile in enumerate(profiles)], resolve_locale(request)), timeout=50)
    except (ai.AIGenerationError, httpx.HTTPError, asyncio.TimeoutError):
        return notice('draft_failed', campaign_id, destination)
    drafts = {}
    for item in generated:
        if not isinstance(item, dict):
            continue
        i, message = item.get('index'), item.get('text')
        if type(i) is int and 0 <= i < len(contacts) and isinstance(message, str) and 0 < len(message.strip()) <= 3000:
            drafts.setdefault(contacts[i]['profile_slug'],
                              prospecting_queue.signed_draft(normalize_outreach_text(message), account.get('signature') or ''))
    if len(drafts) != len(contacts):
        return notice('draft_failed', campaign_id, destination)
    async with get_pool().acquire() as conn:
        await conn.executemany('''UPDATE public.linkedin_prospecting_contacts AS contact SET draft_message=$3
            WHERE campaign_id=$1 AND profile_slug=$2 AND ignored_at IS NULL
              AND added_at IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.linkedin_prospecting_messages AS delivery
                WHERE delivery.campaign_id=contact.campaign_id AND delivery.profile_slug=contact.profile_slug
                  AND delivery.status IN ('pending', 'sent', 'unknown')
            )''',
            [(campaign_id, slug, message) for slug, message in drafts.items()])
    return notice('message_drafts_ready', campaign_id, destination, section='contacts')


async def message_suggestion(request, *, mode, campaign, contact, current, tone, signature='', history=()):
    locale = resolve_locale(request)
    if signature and current.endswith(signature):
        current = current.removesuffix(signature).rstrip()
    context = {
        'campaign': {key: campaign.get(key) for key in ('target', 'goal', 'offer')},
        'contact': {key: str(contact.get(key) or '')[:400] for key in ('display_name', 'headline', 'company')},
        'current_draft': current,
        'tone': tone or prospecting_queue.DEFAULTS['tone'],
        'conversation': history,
    }
    try:
        draft = normalize_outreach_text(
            await asyncio.wait_for(ai.suggest_prospecting_message(mode, context, locale), timeout=50))
        limit = 300 if mode == 'invitation' else 3000
        if len(draft) > limit:
            raise ai.AIGenerationError('Prospecting suggestion exceeds field length')
        draft = prospecting_queue.signed_draft(draft, signature)
    except (ai.AIGenerationError, httpx.HTTPError, asyncio.TimeoutError):
        return JSONResponse({'error': translate('prospecting.outreach.suggestion_error', locale)}, status_code=502)
    return JSONResponse({'text': draft}, headers={'Cache-Control': 'no-store'})


@router.post('/prospecting/campaigns/{campaign_id}/message-suggestion')
async def suggest_contact_message(
    request: Request, campaign_id: UUID, csrf: str = Form(), current: str = Form(default='', max_length=3000),
    profile_slug: str = Form(default='', max_length=160), mode: Literal['intro', 'invitation'] = Form(default='intro'),
    tone: str = Form(default='', pattern='^(|formal|friendly|direct|casual)$'), user=Depends(require_admin),
):
    check_form(request, user, csrf)
    async with get_pool().acquire() as conn:
        campaign = await owned_campaign(conn, user, campaign_id)
        account = await connected_account(conn, user) or {}
        contact = {}
        if profile_slug:
            contact = await conn.fetchrow('''SELECT c.display_name, c.headline, c.company FROM public.linkedin_prospecting_contacts c
                WHERE c.campaign_id=$1 AND c.profile_slug=$2 AND c.ignored_at IS NULL
                  AND c.added_at IS NOT NULL
                  AND ($3='invitation' OR NOT EXISTS (
                    SELECT 1 FROM public.linkedin_prospecting_messages m
                    WHERE m.campaign_id=c.campaign_id AND m.profile_slug=c.profile_slug
                      AND m.status IN ('pending','sent','unknown')
                  ))''', campaign_id, profile_slug, mode)
            if contact is None:
                raise HTTPException(404)
        elif mode != 'invitation':
            raise HTTPException(422)
    return await message_suggestion(
        request, mode=mode, campaign=campaign, contact=contact, current=current.strip(),
        tone=tone or account.get('tone'), signature=(account.get('signature') or '') if mode == 'intro' else '',
    )


@router.post('/prospecting/connect')
async def connect(request: Request, csrf: str = Form(), user=Depends(require_admin)):
    check_form(request, user, csrf)
    origin = resolve_public_origin(request)
    if urlsplit(origin).scheme != 'https' or not unipile.api_origin() or unipile.uses_v2():
        return notice('configuration')
    state = new_oauth_state()
    expiry = datetime.now(timezone.utc) + timedelta(minutes=15)
    async with get_pool().acquire() as conn:
        account = await connected_account(conn, user)
        await conn.execute('''INSERT INTO public.app_social_oauth_states
            (user_id, workspace_id, state_hash, provider, expires_at) VALUES ($1::uuid,$2::uuid,$3,$4,$5)''',
            user.id, user.active_workspace_id, oauth_state_hash(state), PROVIDER, expiry)
    payload = {
        'type': 'reconnect' if account else 'create', 'providers': ['LINKEDIN'],
        'api_url': unipile.api_origin(), 'expiresOn': expiry.isoformat(), 'name': state,
        'notify_url': origin + PAGE + '/notify', 'success_redirect_url': origin + PAGE + '?result=connecting',
        'failure_redirect_url': origin + PAGE + '?result=connect_failed',
    }
    if account:
        payload['reconnect_account'] = account['unipile_account_id']
    try:
        data = await unipile.request('POST', 'hosted/accounts/link', json=payload)
        url = data.get('url')
        parts = urlsplit(url) if isinstance(url, str) else None
        if parts and parts.scheme == 'https' and parts.netloc == 'account.unipile.com':
            return RedirectResponse(url, status_code=303)
    except (unipile.UnipileError, ValueError):
        pass
    return notice('connect_failed')


@router.post('/prospecting/attach')
async def attach(request: Request, csrf: str = Form(), account_id: str = Form(max_length=128),
                 user=Depends(require_admin)):
    check_form(request, user, csrf)
    if not unipile.uses_v2():
        return notice('configuration')
    account_id = account_id.strip()
    if not unipile.V2_ACCOUNT_ID.fullmatch(account_id):
        return notice('account_id_invalid')
    try:
        account = await unipile.request('GET', f'accounts/{account_id}')
    except unipile.UnipileError:
        return notice('attach_failed')
    if (account.get('id') != account_id or account.get('provider') != 'linkedin'
            or account.get('is_locked') or account.get('status') not in ('running', 'partial', 'degraded')):
        return notice('attach_failed')
    async with get_pool().acquire() as conn:
        inserted = await conn.fetchval('''INSERT INTO public.linkedin_prospecting_accounts
            (user_id, workspace_id, unipile_account_id, display_name) VALUES ($1::uuid,$2::uuid,$3,$4)
            ON CONFLICT DO NOTHING RETURNING unipile_account_id''',
            user.id, user.active_workspace_id, account_id, str(account.get('name') or 'LinkedIn')[:250])
    return notice('attached' if inserted else 'account_already_linked')


@router.post('/prospecting/notify', include_in_schema=False)
async def notify(event: ConnectionNotification):
    if unipile.uses_v2() or event.status not in ('CREATION_SUCCESS', 'RECONNECTED') or not ACCOUNT_ID.fullmatch(event.account_id):
        return Response(status_code=204)
    state_hash = oauth_state_hash(event.name)
    async with get_pool().acquire() as conn:
        valid = await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM public.app_social_oauth_states AS pending
            JOIN public.app_users AS owner ON owner.id=pending.user_id
            WHERE pending.state_hash=$1 AND pending.provider=$2 AND pending.expires_at>now()
              AND lower(owner.role)='admin' AND owner.is_active AND owner.deleted_at IS NULL)''', state_hash, PROVIDER)
    if not valid:
        return Response(status_code=204)
    try:
        account = await unipile.request('GET', f'accounts/{event.account_id}')
    except unipile.UnipileError:
        return Response(status_code=502)
    if account.get('type') != 'LINKEDIN' or account.get('id') != event.account_id:
        return Response(status_code=204)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            state = await conn.fetchrow('''DELETE FROM public.app_social_oauth_states AS pending
                USING public.app_users AS owner
                WHERE pending.state_hash=$1 AND pending.provider=$2 AND pending.expires_at>now()
                  AND owner.id=pending.user_id AND lower(owner.role)='admin' AND owner.is_active AND owner.deleted_at IS NULL
                RETURNING pending.user_id, pending.workspace_id''',
                state_hash, PROVIDER)
            if state:
                name = str(account.get('name') or 'LinkedIn')[:250]
                if event.status == 'CREATION_SUCCESS':
                    await conn.execute('''INSERT INTO public.linkedin_prospecting_accounts
                        (user_id, workspace_id, unipile_account_id, display_name) VALUES ($1,$2,$3,$4)
                        ON CONFLICT DO NOTHING''', state['user_id'], state['workspace_id'], event.account_id, name)
                else:
                    await conn.execute('''UPDATE public.linkedin_prospecting_accounts SET display_name=$4
                        WHERE user_id=$1 AND workspace_id=$2 AND unipile_account_id=$3''',
                        state['user_id'], state['workspace_id'], event.account_id, name)
    return Response(status_code=204)


@router.post('/prospecting/events', include_in_schema=False)
async def outreach_event(request: Request):
    secret = get_settings().unipile_webhook_secret
    header = request.headers.get('unipile-signature', '')
    parts = dict(part.split('=', 1) for part in header.split(',') if '=' in part)
    stamp, supplied = parts.get('t', ''), parts.get('v0', '')
    if (not secret or not re.fullmatch(r'[0-9]{1,12}', stamp) or
            not re.fullmatch(r'[0-9a-f]{64}', supplied) or abs(time.time() - int(stamp)) > 300):
        raise HTTPException(401)
    raw = await request.body()
    if len(raw) > 256_000:
        raise HTTPException(413)
    expected = hmac.digest(secret.encode(), stamp.encode() + b'.' + raw, 'sha256').hex()
    if not hmac.compare_digest(expected, supplied):
        raise HTTPException(401)
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422) from None
    if not isinstance(event, dict):
        raise HTTPException(422)
    event_id, account_id, kind, payload = (event.get(key) for key in ('id', 'account_id', 'type', 'payload'))
    provider = event.get('account_provider')
    supported = ('relation.new', 'message.new', 'message.receipt.read')
    if not isinstance(provider, str) or provider.lower() != 'linkedin' or kind not in supported:
        return Response(status_code=204)
    if not (isinstance(event_id, str) and 0 < len(event_id) <= 128 and isinstance(account_id, str)
            and ACCOUNT_ID.fullmatch(account_id) and isinstance(payload, dict)):
        raise HTTPException(422)
    chat_id = message_id = text = None
    if kind == 'relation.new':
        relation_user = payload.get('user')
        provider_id = (relation_user.get('id') if isinstance(relation_user, dict) else None) or payload.get('id')
        timestamp = event.get('created_at')
    else:
        chat_id = payload.get('chat_id')
        timestamp = payload.get('timestamp')
        if not isinstance(chat_id, str) or not 0 < len(chat_id) <= 512:
            raise HTTPException(422)
        if kind == 'message.receipt.read':
            provider_id = payload.get('user_id')
            message_id = payload.get('message_id')
            if not isinstance(message_id, str) or not 0 < len(message_id) <= 512:
                raise HTTPException(422)
        else:
            if payload.get('is_sender') is not False or payload.get('is_event'):
                return Response(status_code=204)
            provider_id = payload.get('sender_id')
            incoming = payload.get('text')
            if isinstance(incoming, str):
                text = incoming.replace('\x00', '')[:8000]
    if not isinstance(provider_id, str) or not 0 < len(provider_id) <= 160 or not isinstance(timestamp, str):
        raise HTTPException(422)
    try:
        occurred_at = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    except ValueError:
        raise HTTPException(422) from None
    if not occurred_at.tzinfo:
        raise HTTPException(422)
    async with get_pool().acquire() as conn, conn.transaction():
        tracked = await conn.fetchval('''SELECT unipile_account_id FROM public.linkedin_prospecting_accounts
            WHERE unipile_account_id=$1 FOR UPDATE''', account_id)
        if tracked:
            inserted = await conn.fetchval('''INSERT INTO public.linkedin_outreach_events
                (id,account_id,kind,provider_id,chat_id,occurred_at,message_id,body)
                SELECT $1,$2,$3,$4,$5,$6,$7,$8
                WHERE $3='relation.new' OR EXISTS (
                    SELECT 1 FROM public.linkedin_outreach_jobs j
                    WHERE j.account_id=$2 AND j.provider_id=$4 AND j.kind='message'
                      AND ((j.status='sent' AND j.chat_id=$5)
                        OR (j.status='sending' AND (j.chat_id=$5 OR j.chat_id IS NULL)))
                )
                ON CONFLICT DO NOTHING RETURNING id''',
                event_id, account_id, kind, provider_id, chat_id, occurred_at, message_id, text)
            if inserted:
                await prospecting_queue.apply_events(conn, account_id, provider_id)
    return Response(status_code=204)


@router.post('/prospecting/disconnect')
async def disconnect(request: Request, csrf: str = Form(), user=Depends(require_admin)):
    check_form(request, user, csrf)
    async with get_pool().acquire() as conn:
        account = await connected_account(conn, user)
        if account:
            account_id = account['unipile_account_id']
            if not unipile.uses_v2() and not unipile.V2_ACCOUNT_ID.fullmatch(account_id):
                try:
                    await unipile.request('DELETE', f'accounts/{account_id}')
                except unipile.UnipileError as exc:
                    if exc.status != 404:
                        return notice('disconnect_failed')
            await conn.execute('''DELETE FROM public.linkedin_prospecting_accounts
                WHERE user_id=$1::uuid AND workspace_id=$2::uuid AND unipile_account_id=$3''',
                user.id, user.active_workspace_id, account_id)
    return notice('disconnected')


@router.post('/prospecting/send')
async def send(request: Request, csrf: str = Form(), submission_id: UUID = Form(),
               profile_urls: str = Form(max_length=6144), message: str = Form(max_length=3000),
               confirmation: str = Form(default='', max_length=80), spread: bool = Form(default=False),
               user=Depends(require_admin)):
    check_form(request, user, csrf)
    try:
        slugs = list(dict.fromkeys(unipile.profile_slug(line).casefold()
                                   for line in profile_urls.splitlines() if line.strip()))
    except ValueError:
        return notice('profile_invalid')
    if not slugs:
        return notice('profile_invalid')
    if len(slugs) > MAX_RECIPIENTS:
        return notice('too_many_profiles')
    message = normalize_outreach_text(message)
    if not message:
        return notice('message_required')
    async with get_pool().acquire() as conn:
        account = await connected_account(conn, user)
    if not account:
        return notice('not_connected')
    review = await outreach_confirmation(
        request, user, csrf, account, None, confirmation=confirmation, kind='message',
        payload={'submission_id': str(submission_id), 'profile_urls': '\n'.join(
            'https://www.linkedin.com/in/' + quote(slug, safe='') for slug in slugs), 'message': message},
        recipients=[{'name': slug, 'text': message} for slug in slugs], spread=spread,
    )
    if review is not None:
        return review
    return await send_batch(user, submission_id, slugs, message, account=account, spread=spread)


@router.post('/prospecting/campaigns/{campaign_id}/send')
async def send_campaign(request: Request, campaign_id: UUID, csrf: str = Form(), submission_id: UUID = Form(),
                        slugs: list[str] = Form(default=[]), single: str = Form(default=''),
                        confirmation: str = Form(default='', max_length=80), spread: bool = Form(default=False),
                        user=Depends(require_admin)):
    check_form(request, user, csrf)
    slugs = [single] if single else list(dict.fromkeys(slugs))
    if not slugs:
        return notice('pick_contacts', campaign_id)
    if len(slugs) > MAX_RECIPIENTS:
        return notice('too_many_profiles', campaign_id)
    form = await request.form()
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        eligible = await conn.fetch(f'''SELECT c.profile_slug,c.display_name,delivery.status
            FROM public.linkedin_prospecting_contacts c
            LEFT JOIN public.linkedin_prospecting_accounts a ON a.user_id=$3::uuid AND a.workspace_id=$4::uuid
            {CONTACT_DELIVERY}
            WHERE c.campaign_id=$1 AND c.added_at IS NOT NULL AND c.ignored_at IS NULL
              AND c.profile_slug=ANY($2::text[])''', campaign_id, slugs, user.id, user.active_workspace_id)
        if len(eligible) != len(slugs):
            return notice('pick_contacts', campaign_id)
        account = await connected_account(conn, user)
    if not account:
        return notice('not_connected', campaign_id)
    contacts = {row['profile_slug']: row for row in eligible}
    blocked, messages = [], {}
    for slug in slugs:
        reason = CONTACT_MESSAGE_BLOCKED.get(contacts[slug].get('status'))
        if unipile.is_opaque_linkedin_id(slug):
            reason = 'prospecting.delivery_reason.invalid_profile'
        if reason:
            blocked.append({'name': contacts[slug].get('display_name') or slug, 'status': reason})
            continue
        message = form.get(f'message:{slug}')
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 3000:
            return notice('personalized_messages_required', campaign_id, section='contacts')
        messages[slug] = normalize_outreach_text(message)
    slugs = list(messages)
    review = await outreach_confirmation(
        request, user, csrf, account, campaign_id, confirmation=confirmation, kind='message',
        payload={'submission_id': str(submission_id), 'slugs': slugs,
                 **{f'message:{slug}': messages[slug] for slug in slugs}},
        recipients=[{'name': contacts[slug].get('display_name') or slug, 'text': messages[slug]} for slug in slugs],
        blocked=blocked, spread=spread,
    )
    if review is not None:
        return review
    return await send_batch(user, submission_id, slugs, messages, campaign_id, account=account, spread=spread)


@router.post('/prospecting/campaigns/{campaign_id}/import-contacts')
async def import_contacts(request: Request, campaign_id: UUID, csrf: str = Form(),
                          profiles: str = Form(max_length=5000), user=Depends(require_admin)):
    check_form(request, user, csrf)
    try:
        slugs = list(dict.fromkeys(unipile.profile_slug(value).casefold() for value in profiles.split()))
    except ValueError:
        return notice('import_invalid', campaign_id)
    if not slugs or len(slugs) > MAX_RECIPIENTS:
        return notice('import_invalid', campaign_id)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        account = await connected_account(conn, user)
    if not account:
        return notice('not_connected', campaign_id)
    imported = 0
    for slug in slugs:
        try:
            profile = await unipile.get_profile(account['unipile_account_id'], slug)
        except unipile.UnipileError:
            continue
        provider_id = unipile.linkedin_provider_id(profile)
        if not provider_id:
            continue
        name = profile.get('display_name') or profile.get('name') or ' '.join(
            str(profile.get(key) or '') for key in ('first_name', 'last_name')
        ).strip()
        async with get_pool().acquire() as conn:
            await conn.execute('''INSERT INTO public.linkedin_prospecting_contacts
                (campaign_id, profile_slug, display_name, headline, location, reason, relevance,
                 added_at, photo_url, provider_id)
                VALUES ($1,$2,$3,$4,$5,'',0,now(),$6,$7)
                ON CONFLICT (campaign_id, profile_slug) DO UPDATE
                SET added_at=coalesce(linkedin_prospecting_contacts.added_at, now()), provider_id=excluded.provider_id''',
                campaign_id, slug, str(name or slug)[:220], str(profile.get('headline') or profile.get('description') or '')[:500],
                str(profile.get('location') or '')[:220], unipile.linkedin_photo(profile), provider_id)
        imported += 1
    return notice('import_done' if imported == len(slugs) else 'import_incomplete', campaign_id,
                  section='contacts' if imported else 'suggestions')


@router.post('/prospecting/campaigns/{campaign_id}/invitations')
async def campaign_invitations(request: Request, campaign_id: UUID, csrf: str = Form(),
                               slugs: list[str] = Form(default=[]), single: str = Form(default=''),
                               note: str = Form(default='', max_length=300), refresh: bool = False,
                               confirmation: str = Form(default='', max_length=80), spread: bool = Form(default=False),
                               user=Depends(require_admin)):
    check_form(request, user, csrf)
    selected = [single] if single else list(dict.fromkeys(slugs))
    if not selected:
        return notice('pick_contacts', campaign_id)
    if len(selected) > MAX_RECIPIENTS:
        return notice('too_many_profiles', campaign_id)
    async with get_pool().acquire() as conn:
        await owned_campaign(conn, user, campaign_id)
        account = await connected_account(conn, user)
        if not account:
            return notice('not_connected', campaign_id)
        eligible = await conn.fetch('''SELECT c.profile_slug, c.display_name, i.status AS invitation_status
            FROM public.linkedin_prospecting_contacts c LEFT JOIN public.linkedin_prospecting_invitations i
                ON i.provider_id=c.provider_id AND i.account_id=$3
            WHERE c.campaign_id=$1 AND c.added_at IS NOT NULL AND c.ignored_at IS NULL
              AND c.profile_slug=ANY($2::text[])''', campaign_id, selected, account['unipile_account_id'])
    if len(eligible) != len(selected):
        return notice('pick_contacts', campaign_id)
    note = normalize_outreach_text(note)
    if not refresh:
        contacts = {row['profile_slug']: row for row in eligible}
        blocked = [{'name': contacts[slug].get('display_name') or slug,
                    'status': 'prospecting.invitation.' + contacts[slug]['invitation_status']}
                   for slug in selected if contacts[slug].get('invitation_status') in ('connected', 'invited', 'sending', 'unknown')]
        selected = [slug for slug in selected
                    if contacts[slug].get('invitation_status') not in ('connected', 'invited', 'sending', 'unknown')]
        review = await outreach_confirmation(
            request, user, csrf, account, campaign_id, confirmation=confirmation, kind='invitation',
            payload={'slugs': selected, 'note': note},
            recipients=[{'name': contacts[slug].get('display_name') or slug, 'text': note} for slug in selected],
            blocked=blocked, spread=spread,
        )
        if review is not None:
            return review
        queued = await prospecting_queue.enqueue(user, account['unipile_account_id'], campaign_id, 'invitation',
                                                 confirmation, dict.fromkeys(selected, note), spread=spread)
        return outreach_redirect(campaign_id, queued)
    failures = 0
    for slug in selected:
        if not await process_invitation(account['unipile_account_id'], campaign_id, slug, note, refresh):
            failures += 1
    return notice('invitations_incomplete' if failures else 'invitations_processed', campaign_id, section='contacts')


async def process_invitation(account_id, campaign_id, slug, note, refresh, *, receipt=None):
    receipt = receipt if receipt is not None else {}
    if unipile.is_opaque_linkedin_id(slug):
        return False
    try:
        profile = await unipile.get_profile(account_id, slug)
    except unipile.UnipileError as exc:
        receipt.update(reason='profile_lookup', upstream_status=exc.status)
        return False
    provider_id = unipile.linkedin_provider_id(profile)
    if not provider_id:
        return False
    receipt['provider_id'] = provider_id
    connected = unipile.linkedin_connected(profile)
    async with get_pool().acquire() as conn, conn.transaction():
        await conn.execute('''UPDATE public.linkedin_prospecting_contacts SET provider_id=$3
            WHERE campaign_id=$1 AND profile_slug=$2''', campaign_id, slug, provider_id)
        if connected:
            await conn.execute('''INSERT INTO public.linkedin_prospecting_invitations (account_id,provider_id,status)
                VALUES ($1,$2,'connected') ON CONFLICT (account_id,provider_id)
                DO UPDATE SET status='connected', updated_at=now()''', account_id, provider_id)
            receipt['invitation_status'] = 'connected'
            return True
        if refresh:
            return True
        reserved = await conn.fetchval('''INSERT INTO public.linkedin_prospecting_invitations (account_id,provider_id,status)
            VALUES ($1,$2,'sending') ON CONFLICT (account_id,provider_id)
            DO UPDATE SET status='sending', updated_at=now()
            WHERE linkedin_prospecting_invitations.status='failed' RETURNING true''', account_id, provider_id)
    if not reserved:
        receipt['invitation_status'] = 'existing'
        return True
    try:
        await unipile.send_invitation(account_id, provider_id, note)
        status = 'invited'
    except unipile.UnipileError as exc:
        status = 'failed' if exc.status in (400, 401, 403, 404, 422, 429) else 'unknown'
        receipt['upstream_status'] = exc.status
    receipt['invitation_status'] = status
    async with get_pool().acquire() as conn:
        await conn.execute('''UPDATE public.linkedin_prospecting_invitations SET status=$3, updated_at=now()
            WHERE account_id=$1 AND provider_id=$2 AND status='sending' ''', account_id, provider_id, status)
    return status == 'invited'


def outreach_redirect(campaign_id=None, queued=0):
    query = {'result': 'outreach_quota_changed' if queued is None else ('outreach_queued' if queued else 'already_submitted')}
    if campaign_id:
        query['campaign_id'] = str(campaign_id)
    return RedirectResponse(f'{PAGE}/outreach?{urlencode(query)}', status_code=303)


async def send_batch(user, submission_id, slugs, message, campaign_id=None, *, account, spread):
    messages = {slug: message[slug] if isinstance(message, dict) else message for slug in slugs}
    queued = await prospecting_queue.enqueue(user, account['unipile_account_id'], campaign_id, 'message',
                                             str(submission_id), messages, spread=spread)
    return outreach_redirect(campaign_id, queued)


@router.get('/prospecting/outreach', response_class=HTMLResponse)
async def outreach_page(request: Request, campaign_id: UUID | None = None, result: str = '',
                        page: int = Query(default=1, ge=1, le=1000000),
                        tab: Literal['all', 'todo'] = 'all', user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        campaign = await owned_campaign(conn, user, campaign_id) if campaign_id else None
        rows = await conn.fetch(f'''WITH tracking AS (
            SELECT j.id,j.campaign_id,j.kind,j.profile_slug,j.body,j.status,j.reason,j.upstream_status,
              j.created_at,j.updated_at,j.accepted_at,j.read_at,j.replied_at,c.display_name,a.display_name AS sender,
              ({OUTREACH_FOLLOW_UP}) AS can_follow_up
            FROM public.linkedin_outreach_jobs j
            LEFT JOIN public.linkedin_prospecting_contacts c ON c.campaign_id=j.campaign_id AND c.profile_slug=j.profile_slug
            LEFT JOIN public.linkedin_prospecting_accounts a ON a.unipile_account_id=j.account_id
              AND a.user_id=j.user_id AND a.workspace_id=j.workspace_id
            WHERE j.user_id=$1::uuid AND j.workspace_id=$2::uuid AND ($3::uuid IS NULL OR j.campaign_id=$3)
        ), totals AS (
            SELECT count(*) FILTER (WHERE can_follow_up) AS todo_count FROM tracking
        ), page_rows AS (
            SELECT * FROM tracking WHERE NOT $5::boolean OR can_follow_up
            ORDER BY (status IN ('queued','paused','sending')) DESC,
              CASE WHEN $5 THEN coalesce(replied_at,accepted_at) ELSE created_at END DESC,id DESC
            LIMIT 101 OFFSET $4
        )
        SELECT page_rows.*,totals.todo_count FROM totals LEFT JOIN page_rows ON true
        ORDER BY (status IN ('queued','paused','sending')) DESC,
          CASE WHEN $5 THEN coalesce(replied_at,accepted_at) ELSE created_at END DESC,id DESC''',
            user.id, user.active_workspace_id, campaign_id, (page - 1) * 100, tab == 'todo')
    jobs = [row for row in rows if row['id'] is not None]
    return templates.TemplateResponse(request, 'prospecting_outreach.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'campaign': campaign, 'jobs': jobs[:100],
        'page': page, 'has_next': len(jobs) > 100, 'tab': tab, 'todo_count': rows[0]['todo_count'] if rows else 0,
        'result': result, 'csrf': form_token(request, user),
    }, headers={'Cache-Control': 'no-store'})


async def outreach_conversation(conn, user, job_id):
    job = await conn.fetchrow(f'''SELECT j.id, j.campaign_id, j.account_id, j.profile_slug, j.kind, j.body,
        j.chat_id, j.provider_id, c.display_name, c.headline, c.company, c.draft_message, a.display_name AS sender,
        s.signature, s.tone, p.target, p.goal, p.offer,
        ({OUTREACH_FOLLOW_UP}) AS can_follow_up
        FROM public.linkedin_outreach_jobs j
        LEFT JOIN public.linkedin_prospecting_accounts a ON a.unipile_account_id=j.account_id
          AND a.user_id=j.user_id AND a.workspace_id=j.workspace_id
        LEFT JOIN public.linkedin_prospecting_campaigns p ON p.id=j.campaign_id
          AND p.user_id=j.user_id AND p.workspace_id=j.workspace_id
        LEFT JOIN public.linkedin_prospecting_contacts c ON c.campaign_id=j.campaign_id AND c.profile_slug=j.profile_slug
        LEFT JOIN public.linkedin_outreach_settings s ON s.account_id=j.account_id
        WHERE j.id=$1 AND j.user_id=$2::uuid AND j.workspace_id=$3::uuid''',
        job_id, user.id, user.active_workspace_id)
    if job is None:
        raise HTTPException(404)
    return job


@router.get('/prospecting/outreach/{job_id}/compose', response_class=HTMLResponse)
async def outreach_compose_page(request: Request, job_id: UUID, result: str = '',
                                tab: Literal['all', 'todo'] = 'all', campaign_view: bool = False,
                                user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        job = await outreach_conversation(conn, user, job_id)
        timeline = await prospecting_queue.conversation_history(
            conn, user, job['account_id'], job['campaign_id'], job['profile_slug'], job['chat_id'],
        )
    draft = ''
    if job['can_follow_up'] and job['kind'] == 'invitation':
        draft = job['draft_message'] or prospecting_queue.signed_draft(
            translate('prospecting.outreach.accepted_draft', resolve_locale(request)), job['signature'] or '')
    scope = {'tab': tab}
    if campaign_view and job['campaign_id']:
        scope['campaign_id'] = str(job['campaign_id'])
    return templates.TemplateResponse(request, 'prospecting_outreach_compose.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'job': job, 'draft': draft, 'result': result, 'timeline': timeline,
        'submission_id': uuid4(), 'csrf': form_token(request, user), 'back_url': f'{PAGE}/outreach?{urlencode(scope)}',
    }, headers={'Cache-Control': 'no-store'})


@router.post('/prospecting/outreach/{job_id}/compose')
async def prepare_outreach_message(request: Request, job_id: UUID, csrf: str = Form(), submission_id: UUID = Form(),
                                   message: str = Form(max_length=3000), confirmation: str = Form(default='', max_length=80),
                                   spread: bool = Form(default=False), user=Depends(require_admin)):
    check_form(request, user, csrf)
    async with get_pool().acquire() as conn:
        job = await outreach_conversation(conn, user, job_id)
    if not job['can_follow_up']:
        return RedirectResponse(f'{PAGE}/outreach/{job_id}/compose?result=outreach_unchanged', status_code=303)
    back_url = f'{PAGE}/outreach/{job_id}/compose'
    message = normalize_outreach_text(message)
    if not message:
        return RedirectResponse(f'{back_url}?result=message_required', status_code=303)
    account = {'unipile_account_id': job['account_id'], 'display_name': job['sender']}
    review = await outreach_confirmation(
        request, user, csrf, account, job['campaign_id'], confirmation=confirmation, kind='message',
        payload={'submission_id': str(submission_id), 'message': message},
        recipients=[{'name': job['display_name'] or job['profile_slug'], 'text': message}],
        spread=spread, back_url=back_url,
    )
    if review is not None:
        return review
    queued = await prospecting_queue.enqueue(
        user, job['account_id'], job['campaign_id'], 'message', str(submission_id), {job['profile_slug']: message},
        spread=spread, chat_id=job['chat_id'], provider_id=job['provider_id'] if job['chat_id'] else None,
    )
    return outreach_redirect(job['campaign_id'], queued)


@router.post('/prospecting/outreach/{job_id}/suggestion')
async def suggest_outreach_message(request: Request, job_id: UUID, csrf: str = Form(),
                                   current: str = Form(default='', max_length=3000), user=Depends(require_admin)):
    check_form(request, user, csrf)
    async with get_pool().acquire() as conn:
        job = await outreach_conversation(conn, user, job_id)
        if not job['can_follow_up']:
            raise HTTPException(404)
        timeline = await prospecting_queue.conversation_history(
            conn, user, job['account_id'], job['campaign_id'], job['profile_slug'], job['chat_id'],
        )
    history = [
        {'kind': item['kind'], 'text': (item['body'] or '')[:1200]} for item in timeline
        if (item['kind'] == 'incoming' or item['status'] == 'sent')
        and (not job['chat_id'] or item['chat_id'] == job['chat_id'])
    ]
    return await message_suggestion(
        request, mode='accepted' if job['kind'] == 'invitation' else 'reply',
        campaign=job, contact=job, current=current.strip(), tone=job['tone'],
        signature=(job['signature'] or '') if job['kind'] == 'invitation' else '', history=history[-8:],
    )


@router.post('/prospecting/outreach/control')
async def control_outreach(request: Request, csrf: str = Form(), operation: str = Form(),
                           campaign_id: UUID | None = Form(default=None), job_id: UUID | None = Form(default=None),
                           user=Depends(require_admin)):
    check_form(request, user, csrf)
    transitions = {'pause': (['queued'], 'paused'), 'resume': (['paused'], 'queued'),
                   'cancel': (['queued', 'paused'], 'cancelled'), 'retry': (['failed'], 'queued')}
    if operation not in transitions or (operation == 'retry' and not job_id):
        raise HTTPException(422)
    previous, status = transitions[operation]
    async with get_pool().acquire() as conn:
        if campaign_id:
            await owned_campaign(conn, user, campaign_id)
        try:
            changed = await conn.execute('''UPDATE public.linkedin_outreach_jobs
                SET status=$6, updated_at=now(), reason=NULL, upstream_status=NULL
                WHERE user_id=$1::uuid AND workspace_id=$2::uuid AND ($3::uuid IS NULL OR campaign_id=$3)
                  AND ($4::uuid IS NULL OR id=$4) AND status=ANY($5::text[])''',
                user.id, user.active_workspace_id, campaign_id, job_id, previous, status)
        except UniqueViolationError:
            changed = 'UPDATE 0'
    query = {'result': 'outreach_updated' if changed != 'UPDATE 0' else 'outreach_unchanged'}
    if campaign_id:
        query['campaign_id'] = str(campaign_id)
    return RedirectResponse(f'{PAGE}/outreach?{urlencode(query)}', status_code=303)


@router.get('/prospecting/settings', response_class=HTMLResponse)
async def outreach_settings(request: Request, result: str = '', user=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        account = await connected_account(conn, user)
        settings = await prospecting_queue.settings_for(conn, account['unipile_account_id']) if account else None
    return templates.TemplateResponse(request, 'prospecting_settings.html', {
        'auth_user': user, 'active_nav': 'prospecting', 'account': account, 'settings': settings,
        'result': result, 'csrf': form_token(request, user),
    }, headers={'Cache-Control': 'no-store'})


@router.post('/prospecting/settings')
async def save_outreach_settings(request: Request, csrf: str = Form(),
                                 invitation_limit: int = Form(ge=0, le=100), message_limit: int = Form(ge=0, le=100),
                                 weekdays: list[int] = Form(default=[]), window_start: datetime_time = Form(),
                                 window_end: datetime_time = Form(), timezone_name: str = Form(max_length=100),
                                 tone: str = Form(pattern='^(friendly|formal|direct|casual)$'),
                                 signature: str = Form(default='', max_length=400), user=Depends(require_admin)):
    check_form(request, user, csrf)
    days = sorted(set(weekdays))
    zone = timezone_name.strip()
    async with get_pool().acquire() as conn, conn.transaction():
        account_id = await conn.fetchval('''SELECT unipile_account_id FROM public.linkedin_prospecting_accounts
            WHERE user_id=$1::uuid AND workspace_id=$2::uuid FOR UPDATE''', user.id, user.active_workspace_id)
        if not account_id:
            return notice('not_connected')
        if (not days or any(day not in range(1, 8) for day in days) or window_start.tzinfo or window_end.tzinfo
                or window_end <= window_start or not await conn.fetchval(
                    'SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name=$1)', zone)):
            return RedirectResponse(f'{PAGE}/settings?result=outreach_invalid', status_code=303)
        await conn.execute('''INSERT INTO public.linkedin_outreach_settings
            (account_id,invitation_limit,message_limit,weekdays,window_start,window_end,timezone,tone,signature)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            ON CONFLICT (account_id) DO UPDATE SET invitation_limit=excluded.invitation_limit,
                message_limit=excluded.message_limit, weekdays=excluded.weekdays, window_start=excluded.window_start,
                window_end=excluded.window_end, timezone=excluded.timezone, tone=excluded.tone, signature=excluded.signature''',
            account_id, invitation_limit, message_limit, days, window_start, window_end, zone, tone,
            signature.strip())
    return RedirectResponse(f'{PAGE}/settings?result=outreach_saved', status_code=303)


async def send_to_profile(account_id, slug, message, *, receipt=None, allow_provider=None,
                          chat_id=None, provider_id=None):
    if not chat_id:
        if unipile.is_opaque_linkedin_id(slug):
            return 'failed', 'invalid_profile', None
        try:
            profile = await unipile.get_profile(account_id, slug)
        except unipile.UnipileError as exc:
            return 'failed', 'profile_lookup', exc.status
        provider_id = unipile.linkedin_provider_id(profile)
    if not provider_id:
        return 'failed', 'invalid_profile', None
    if receipt is not None:
        receipt['provider_id'] = provider_id
    if allow_provider and not await allow_provider(provider_id):
        return 'skipped', 'message_exists', None
    try:
        sent = await unipile.send_message(account_id, provider_id, message, chat_id=chat_id)
    except unipile.UnipileError as exc:
        status = 'failed' if exc.status in (400, 401, 403, 404, 409, 422, 429) else 'unknown'
        reason = {
            'api/invalid_parameters': 'unipile_invalid_parameters',
            'errors/invalid_parameters': 'unipile_invalid_parameters',
            'errors/missing_parameters': 'unipile_invalid_parameters',
            'provider/invalid_parameters': 'linkedin_invalid_parameters',
            'provider/invalid_authorization': 'linkedin_reconnect',
            'provider/insufficient_permissions': 'linkedin_permissions',
            'api/insufficient_permissions': 'unipile_permissions',
        }.get(exc.error_type, 'send_request')
        return status, reason, exc.status
    message_ids = sent.get('message_id')
    if isinstance(message_ids, str):
        message_ids = [message_ids]
    elif not isinstance(message_ids, list):
        message_ids = []
    ids = [value for value in message_ids if isinstance(value, str) and 0 < len(value) <= 512 and '\x00' not in value]
    if receipt is not None:
        if isinstance(sent.get('chat_id'), str) and not chat_id:
            receipt['chat_id'] = sent['chat_id']
        receipt['message_ids'] = ids
    return ('sent', None, None) if ids else ('unknown', 'missing_confirmation', None)
