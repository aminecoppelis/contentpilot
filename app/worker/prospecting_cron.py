"""Durable background discovery and AI hooks for LinkedIn campaigns."""
import asyncio
import json
import logging
import re
from uuid import uuid4

import httpx

from app.database import get_pool
from app.services import ai, prospecting_queue, unipile

logger = logging.getLogger(__name__)
MAX_PAGES = 3
MAX_APPEND_PAGES = 20
SCORE_CRITERIA = ('role', 'industry', 'company_size', 'location', 'seniority', 'interest')
AI_ERRORS = (ai.AIGenerationError, httpx.HTTPError, asyncio.TimeoutError)


def real_profiles(data):
    profiles = {}
    items = data.get('items')
    if not isinstance(items, list):
        items = data.get('data')
    if not isinstance(items, list):
        return []
    for item in items:
        if not isinstance(item, dict) or item.get('type') not in (None, 'PEOPLE', 'individual'):
            continue
        identifier = item.get('public_identifier')
        url = item.get('public_profile_url') or item.get('profile_url')
        try:
            slug = unipile.profile_slug(url if isinstance(url, str) else '').casefold()
        except ValueError:
            if (not isinstance(identifier, str) or not re.fullmatch(r'[\w-]{1,160}', identifier)
                    or unipile.is_opaque_linkedin_id(identifier)):
                continue
            slug = identifier.casefold()
        specifics = item.get('specifics') or {}
        linkedin = (specifics.get('linkedin') or specifics) if isinstance(specifics, dict) else {}
        location = item.get('location') or (linkedin.get('location') if isinstance(linkedin, dict) else '')
        fields = {'name': str(item.get('name') or item.get('display_name') or '')[:250],
                  'first_name': str(item.get('first_name') or '')[:120],
                  'headline': str(item.get('headline') or item.get('description') or '')[:400],
                  'location': location[:200] if isinstance(location, str) else '', 'photo_url': unipile.linkedin_photo(item)}
        if isinstance(linkedin, dict):
            for key in ('company', 'industry'):
                value = item.get(key) or linkedin.get(key)
                if isinstance(value, dict):
                    value = value.get('name')
                if isinstance(value, str):
                    fields[key] = value[:200]
        profiles.setdefault(slug, fields)
        if len(profiles) == 10:
            break
    return list(profiles.items())


async def set_search_state(job, progress, *, status='running', result='', profiles=(), qualified=(),
                           stage=None, reviewed=False):
    async with get_pool().acquire() as conn, conn.transaction():
        updated = await conn.execute('''UPDATE public.linkedin_prospecting_campaigns
            SET search_progress=GREATEST(search_progress, $3), search_status=$4, search_result=$5,
                search_stage=COALESCE($6,search_stage),
                search_started_at=CASE WHEN $4='running' THEN now() ELSE search_started_at END,
                search_lease=CASE WHEN $4='running' THEN search_lease ELSE NULL END
            WHERE id=$1 AND search_lease=$2''', job['id'], job['search_lease'], progress, status, result, stage)
        if updated == 'UPDATE 0':
            return False
        if profiles:
            await conn.executemany('''INSERT INTO public.linkedin_prospecting_contacts AS contact
                (campaign_id, profile_slug, display_name, headline, location, reason, relevance, company, industry,
                 criterion_scores, draft_message, photo_url, qualification_run_id, is_qualified, review_completed, discovered_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12,$13,$14,$15,now())
                ON CONFLICT (campaign_id,profile_slug) DO UPDATE SET
                display_name=EXCLUDED.display_name, headline=EXCLUDED.headline, location=EXCLUDED.location,
                company=COALESCE(NULLIF(EXCLUDED.company,''),contact.company),
                industry=COALESCE(NULLIF(EXCLUDED.industry,''),contact.industry),
                discovered_at=COALESCE(contact.discovered_at,EXCLUDED.discovered_at),
                qualification_run_id=EXCLUDED.qualification_run_id, is_qualified=EXCLUDED.is_qualified,
                review_completed=EXCLUDED.review_completed,
                photo_url=COALESCE(NULLIF(EXCLUDED.photo_url, ''), contact.photo_url),
                reason=CASE WHEN EXCLUDED.reason='' THEN contact.reason ELSE EXCLUDED.reason END,
                relevance=CASE WHEN EXCLUDED.reason='' THEN contact.relevance ELSE EXCLUDED.relevance END,
                criterion_scores=CASE WHEN EXCLUDED.reason='' THEN contact.criterion_scores ELSE EXCLUDED.criterion_scores END,
                draft_message=CASE WHEN contact.draft_message='' THEN EXCLUDED.draft_message ELSE contact.draft_message END''',
                [(*row, job['search_run_id'], row[1] in qualified, reviewed) for row in profiles])
        return True


def contact_rows(job, profiles, ranks=None, hooks=None):
    ranks, hooks = ranks or {}, hooks or {}
    return [(job['id'], slug, fields['name'] or slug, fields['headline'], fields['location'],
             *ranks.get(i, ('', 0, '{}'))[:2], fields.get('company', ''), fields.get('industry', ''),
             ranks.get(i, ('', 0, '{}'))[2],
             hooks.get(i, ''), fields['photo_url']) for i, (slug, fields) in enumerate(profiles)]


async def analyse_contacts(job, profiles, *, progress):
    summaries = [{'index': i, 'headline': fields['headline'], 'location': fields['location'],
                  **{key: fields[key] for key in ('company', 'industry') if key in fields}}
                 for i, (_, fields) in enumerate(profiles)]
    brief = {key: job[key] for key in ('target', 'goal', 'offer')}
    brief['tone'] = job.get('outreach_tone') or prospecting_queue.DEFAULTS['tone']
    min_score = job.get('search_min_score')
    ranks, hooks = {}, {}
    try:
        ranking = await asyncio.wait_for(ai.rank_prospecting_contacts(
            '\n'.join(filter(None, (job['target'], job.get('search_criteria')))),
            summaries, job['search_locale']), timeout=20)
    except AI_ERRORS:
        if min_score is not None:
            raise
        ranking = []
    for match in ranking if isinstance(ranking, list) else []:
        if not isinstance(match, dict):
            continue
        i, score, reason = match.get('index'), match.get('score'), match.get('reason')
        if (type(i) is int and 0 <= i < len(profiles) and type(score) is int and 0 <= score <= 100
                and isinstance(reason, str) and reason.strip()):
            criteria = match.get('criteria')
            breakdown = {}
            for key, entry in (criteria.items() if isinstance(criteria, dict) else ()):
                if key not in SCORE_CRITERIA or not isinstance(entry, dict):
                    continue
                part_score, evidence = entry.get('score'), entry.get('evidence')
                if type(part_score) is int and 0 <= part_score <= 100 and isinstance(evidence, str) and evidence.strip():
                    breakdown[key] = {'score': part_score, 'evidence': evidence.strip()[:200]}
            ranks.setdefault(i, (reason.strip()[:500], score, json.dumps(breakdown, ensure_ascii=False)))
    message_profiles = [
        {**summary, 'first_name': fields['first_name']}
        for i, (summary, (_, fields)) in enumerate(zip(summaries, profiles))
        if min_score is None or (i in ranks and ranks[i][1] >= min_score)
    ]
    if not message_profiles:
        return ranks, hooks
    if not await set_search_state(job, progress, stage='drafting'):
        return ranks, hooks
    try:
        drafts = await asyncio.wait_for(ai.draft_prospecting_messages(
            brief, message_profiles, job['search_locale']), timeout=35)
    except AI_ERRORS:
        return ranks, hooks
    allowed_indices = {profile['index'] for profile in message_profiles}
    for message in drafts if isinstance(drafts, list) else []:
        if not isinstance(message, dict):
            continue
        i, text = message.get('index'), message.get('text')
        if type(i) is int and i in allowed_indices and isinstance(text, str) and 0 < len(text.strip()) <= 3000:
            hooks.setdefault(i, prospecting_queue.signed_draft(text.strip(), job.get('outreach_signature') or ''))
    return ranks, hooks


async def search_campaign(job):
    if not job['unipile_account_id']:
        await set_search_state(job, 0, status='failed', result='not_connected')
        return
    keywords = job['search_keywords']
    alternatives = []
    if not keywords:
        try:
            keywords = await asyncio.wait_for(ai.prospecting_keywords(job['target']), timeout=8)
        except AI_ERRORS:
            keywords = job['target'][:220]
        roles = [part.strip(' "()') for part in re.split(
            r'\s+(?:OR|OU|et|and)\s+|[,;\n]+', keywords, flags=re.IGNORECASE
        )]
        alternatives = list(dict.fromkeys(role for role in roles if role and role != keywords))[:2]
    if not await set_search_state(job, 15, stage='discovery'):
        return
    cursor, seen, incomplete = None, set(), False
    append = job.get('search_append', False)
    previous_slugs = set()
    if append:
        async with get_pool().acquire() as conn:
            previous_slugs = {row['profile_slug'].casefold() for row in await conn.fetch(
                'SELECT profile_slug FROM public.linkedin_prospecting_contacts WHERE campaign_id=$1', job['id']
            )}
    unusable = ranking_failed = False
    kept = set()
    max_profiles = job.get('search_max_profiles', 30)
    min_score = job.get('search_min_score')
    employer = re.fullmatch(r'[^\n,;]+?\s+(?:chez|at)\s+([^\n,;.!?]+)[.!?]?',
                            job.get('target', '').strip(), re.IGNORECASE)
    employer_name = employer[1].strip().casefold() if employer else ''
    employer_headline = re.compile(
        r'(?:\b(?:chez|at)\b|@)\s*' + re.escape(employer_name) + r'\s*(?=$|[|,;•–—])',
        re.IGNORECASE,
    ) if employer_name else None
    terms = [term.strip() for term in re.split(r'[,;\n]+', job.get('search_exclusions', '')) if term.strip()]
    exclusion = re.compile(r'(?<!\w)(?:' + '|'.join(map(re.escape, terms)) + r')(?!\w)', re.IGNORECASE) if terms else None
    page_limit = MAX_APPEND_PAGES if append else MAX_PAGES
    for page in range(page_limit):
        progress = page * 75 // page_limit
        if page and not await set_search_state(job, 15 + progress, stage='discovery'):
            return
        try:
            data = await asyncio.wait_for(unipile.search_contacts(job['unipile_account_id'], keywords, cursor=cursor), timeout=22)
        except (unipile.UnipileError, asyncio.TimeoutError) as exc:
            status = getattr(exc, 'status', None)
            result = {401: 'search_account_error', 403: 'search_account_error', 404: 'search_account_error',
                      429: 'search_rate_limited', None: 'search_timeout'}.get(status, 'search_failed')
            await set_search_state(job, 100 if seen else 0, status='done' if seen else 'failed', result=result)
            return
        if not isinstance(data.get('items'), list) and not isinstance(data.get('data'), list):
            await set_search_state(job, 100 if seen else 0, status='done' if seen else 'failed', result='search_unusable')
            return
        matches = real_profiles(data)
        unusable |= not matches and bool(data.get('items') or data.get('data'))
        profiles = [(slug, fields) for slug, fields in matches
                    if slug not in seen and slug not in previous_slugs][:max_profiles - len(seen)]
        if profiles:
            seen.update(slug for slug, _ in profiles)
            if not await set_search_state(job, 22 + progress, stage='preparation', profiles=contact_rows(job, profiles)):
                return
            eligible = [
                i for i, (_, fields) in enumerate(profiles)
                if (not employer_name
                    or fields.get('company', '').strip().casefold() == employer_name
                    or (not fields.get('company', '').strip() and employer_headline.search(fields['headline'])))
                and (not exclusion or not exclusion.search(' '.join(
                    fields.get(key, '') for key in ('name', 'headline', 'company', 'industry', 'location')
                )))
            ]
            reviewed = True
            try:
                ranks, hooks = {}, {}
                if eligible:
                    if not await set_search_state(job, 25 + progress, stage='scoring'):
                        return
                    ranks, hooks = await analyse_contacts(job, [profiles[i] for i in eligible], progress=min(95, 30 + progress))
            except AI_ERRORS:
                ranking_failed = True
                reviewed = False
                ranks, hooks = {}, {}
            qualified = {
                profiles[i][0] for j, i in enumerate(eligible)
                if min_score is None or (j in ranks and ranks[j][1] >= min_score)
            }
            kept.update(qualified)
            retained_hooks = {eligible[j]: text for j, text in hooks.items() if profiles[eligible[j]][0] in qualified}
            incomplete |= len(retained_hooks) < len(qualified)
            if not await set_search_state(job, min(98, 40 + progress), qualified=qualified, reviewed=reviewed, profiles=contact_rows(
                job, profiles, {eligible[j]: rank for j, rank in ranks.items()}, retained_hooks
            )):
                return
        if len(seen) >= max_profiles:
            break
        next_cursor = data.get('next_cursor') or data.get('cursor')
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            if not seen and alternatives:
                keywords, cursor = alternatives.pop(0), None
                continue
            break
        cursor = next_cursor
    result = ('matches_partial_hooks' if incomplete else 'matches_ready') if kept else ('no_qualified' if seen else 'no_matches')
    if append and not seen:
        result = 'no_new_matches'
    if not seen and unusable:
        await set_search_state(job, 0, status='failed', result='search_unusable')
        return
    if ranking_failed:
        await set_search_state(job, 100 if kept else 0, status='done' if kept else 'failed', result='ranking_incomplete')
        return
    await set_search_state(job, 100, status='done', result=result)


async def run_prospecting_cycle():
    async with get_pool().acquire() as conn:
        job = await conn.fetchrow('''WITH next_campaign AS (
            SELECT c.id FROM public.linkedin_prospecting_campaigns c
            WHERE c.search_status='queued' OR (c.search_status='running'
                AND c.search_started_at < now() - interval '8 minutes')
            ORDER BY c.created_at LIMIT 1 FOR UPDATE SKIP LOCKED
        ), claimed AS (
            UPDATE public.linkedin_prospecting_campaigns c SET search_status='running', search_progress=5,
                search_lease=$1, search_run_id=CASE WHEN c.search_append THEN COALESCE(c.search_run_id, $1) ELSE $1 END,
                search_stage='discovery', search_started_at=now()
                FROM next_campaign n WHERE c.id=n.id RETURNING c.*
        ) SELECT c.*, a.unipile_account_id, s.tone AS outreach_tone, s.signature AS outreach_signature FROM claimed c
          LEFT JOIN public.app_users u ON u.id=c.user_id AND lower(u.role)='admin'
              AND u.is_active AND u.deleted_at IS NULL
          LEFT JOIN public.linkedin_prospecting_accounts a ON a.user_id=u.id AND a.workspace_id=c.workspace_id
          LEFT JOIN public.linkedin_outreach_settings s ON s.account_id=a.unipile_account_id''', uuid4())
    if job:
        try:
            await search_campaign(job)
        except Exception:
            logger.exception('Background LinkedIn search failed for campaign %s', job['id'])
            await set_search_state(job, 0, status='failed', result='search_failed')


