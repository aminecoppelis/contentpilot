"""Server-side client for the Unipile LinkedIn messaging integration."""
import logging
import re
from urllib.parse import quote, unquote, urlsplit

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

V2_ORIGIN = 'https://api.unipile.com'
V2_ACCOUNT_ID = re.compile(r'acc_[A-Za-z0-9_-]{1,124}')
FOLLOWERS_PAGE_SIZE = 20
MESSAGE_FIELDS = re.compile(r'\b(?:account_id|inbox_id|users_ids|attendees_ids|text|specifics|linkedin)\b')


class UnipileError(Exception):
    def __init__(self, status: int = 502, error_type: str | None = None, *,
                 request_id: str | None = None, mentioned_fields: tuple[str, ...] = ()):
        super().__init__(status)
        self.status = status
        self.error_type = error_type
        self.request_id = request_id
        self.mentioned_fields = mentioned_fields

    @classmethod
    def from_response(cls, response: httpx.Response):
        try:
            body = response.json()
        except ValueError:
            return cls(response.status_code)
        if not isinstance(body, dict):
            return cls(response.status_code)
        error_type = body.get('type')
        if not isinstance(error_type, str) or not re.fullmatch(r'(?:api|provider|errors)/[a-z_]{1,64}', error_type):
            error_type = None
        request_id = body.get('req_id')
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
            request_id = None
        detail = body.get('detail')
        fields = MESSAGE_FIELDS.findall(detail[:4000]) if isinstance(detail, str) else ()
        return cls(response.status_code, error_type, request_id=request_id,
                   mentioned_fields=tuple(dict.fromkeys(fields)))


def api_origin() -> str:
    settings = get_settings()
    if not settings.unipile_api_key.strip():
        return ''
    dsn = settings.unipile_dsn.strip().rstrip('/')
    if dsn in ('', V2_ORIGIN, V2_ORIGIN + '/v2', 'api.unipile.com'):
        return V2_ORIGIN
    if dsn and '://' not in dsn:
        dsn = 'https://' + dsn
    try:
        parts = urlsplit(dsn)
        valid = (parts.scheme == 'https' and parts.hostname
                 and parts.hostname.endswith('.unipile.com') and not parts.username
                 and not parts.password and not parts.path and not parts.query and not parts.fragment)
    except ValueError:
        valid = False
    return dsn if valid else ''


def uses_v2() -> bool:
    return api_origin() == V2_ORIGIN


def is_opaque_linkedin_id(value: str) -> bool:
    return bool(re.fullmatch(r'(?:ACoAA|ADoAA)[A-Za-z0-9_-]{23,155}', value, re.IGNORECASE))


def profile_slug(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        match = re.fullmatch(r'/in/([^/]+)/?', unquote(parts.path))
    except ValueError:
        raise ValueError('invalid LinkedIn URL') from None
    if (parts.scheme != 'https' or parts.netloc.lower() not in ('linkedin.com', 'www.linkedin.com')
            or not match or not re.fullmatch(r'[\w-]{1,160}', match[1]) or is_opaque_linkedin_id(match[1])):
        raise ValueError('invalid LinkedIn URL')
    return match[1]


def linkedin_people_search_url(value: str) -> str:
    value = value.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        raise ValueError('invalid LinkedIn search URL') from None
    if (parts.scheme != 'https' or parts.netloc.lower() not in ('linkedin.com', 'www.linkedin.com')
            or parts.path.rstrip('/') != '/search/results/people'
            or any(char.isspace() or ord(char) < 32 for char in value)):
        raise ValueError('invalid LinkedIn search URL')
    return parts._replace(fragment='').geturl()


async def request(method: str, path: str, **kwargs) -> dict:
    origin = api_origin()
    if not origin:
        raise UnipileError(503)
    headers = {'X-API-KEY': get_settings().unipile_api_key.strip(), 'Accept': 'application/json'}
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            prefix = '/v2/' if origin == V2_ORIGIN else '/api/v1/'
            response = await client.request(method, origin + prefix + path, headers=headers, **kwargs)
        if not response.is_success:
            raise UnipileError.from_response(response)
        if response.status_code == 204:
            return {}
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise UnipileError() from None
    if not isinstance(data, dict):
        raise UnipileError()
    return data


async def search_contacts(account_id: str, keywords: str, *, cursor: str | None = None) -> dict:
    pagination = {'cursor': cursor} if cursor else {}
    if uses_v2():
        return await request('POST', f'{account_id}/linkedin/search/people',
                             params=pagination, json={'keywords': keywords, 'network_distance': [1, 2, 3]})
    return await request('POST', 'linkedin/search', params={'account_id': account_id, 'limit': 10, **pagination},
                         json={'api': 'classic', 'category': 'people', 'keywords': keywords,
                               'network_distance': [1, 2, 3]})


async def search_contacts_from_url(account_id: str, url: str, *, limit: int,
                                   offset: int = 0, cursor: str | None = None) -> dict:
    body = {'url': linkedin_people_search_url(url)}
    params = {'limit': limit}
    if cursor:
        params['cursor'] = cursor
    if uses_v2():
        if offset and not cursor:
            params['offset'] = offset
        return await request('POST', f'{account_id}/linkedin/search', params=params, json=body)
    params['account_id'] = account_id
    return await request('POST', 'linkedin/search', params=params, json=body)


async def get_profile(account_id: str, slug: str, *, detailed: bool = False) -> dict:
    profile = f'users/{quote(slug, safe="")}'
    sections = ('experience', 'education', 'skills')
    if uses_v2():
        params = {'variant': 'linkedin_classic'}
        if detailed:
            params['with_sections'] = [f'linkedin_{section}_preview' for section in sections]
        return await request('GET', f'{account_id}/{profile}', params=params)
    params = {'account_id': account_id}
    if detailed:
        params['linkedin_sections'] = [f'{section}_preview' for section in sections]
    return await request('GET', profile, params=params)


async def list_followers(account_id: str, *, offset: int = 0, cursor: str | None = None) -> tuple[list, dict]:
    if uses_v2():
        path = f'{quote(account_id, safe="")}/users/me/followers'
        data = await request('GET', path, params={'limit': FOLLOWERS_PAGE_SIZE, 'offset': offset})
        items = data.get('data')
        next_page = {'offset': offset + FOLLOWERS_PAGE_SIZE} if items else {}
    else:
        params = {'account_id': account_id, 'limit': FOLLOWERS_PAGE_SIZE}
        if cursor:
            params['cursor'] = cursor
        data = await request('GET', 'users/followers', params=params)
        items = data.get('items')
        next_cursor = data.get('cursor')
        next_page = {'cursor': next_cursor} if isinstance(next_cursor, str) and next_cursor and next_cursor != cursor else {}
    if not isinstance(items, list):
        raise UnipileError()
    return items, next_page


async def recent_profile_posts(account_id: str, provider_id: str) -> dict:
    path = f'users/{quote(provider_id, safe="")}/posts'
    if uses_v2():
        return await request('GET', f'{account_id}/{path}', params={'limit': 3})
    return await request('GET', path, params={'account_id': account_id, 'limit': 3})


def linkedin_profile_sections(profile: dict) -> dict:
    specifics = profile.get('specifics')
    linkedin = specifics.get('linkedin', specifics) if isinstance(specifics, dict) else {}
    source = {**profile, **linkedin} if isinstance(linkedin, dict) else profile

    def label(value):
        if isinstance(value, dict):
            value = value.get('text') or value.get('name') or value.get('title')
        return value.strip()[:240] if isinstance(value, str) else ''

    def entries(section, keys):
        values = source.get(section)
        if not isinstance(values, list):
            return []
        rows = []
        for item in values[:12]:
            if isinstance(item, dict):
                row = [label(item.get(key)) for key in keys]
            else:
                row = [label(item)]
            text = ' · '.join(dict.fromkeys(filter(None, row)))
            if text:
                rows.append(text)
        return rows

    bio = profile.get('bio') or source.get('summary')
    return {'bio': bio.strip()[:4000] if isinstance(bio, str) else '',
            'experience': entries('experience', ('job_title', 'role', 'title', 'company', 'company_name')),
            'education': entries('education', ('school', 'school_name', 'degree', 'field_of_study')),
            'skills': entries('skills', ('name', 'title', 'text'))}


def linkedin_photo(profile: dict) -> str:
    specifics = profile.get('specifics')
    linkedin = specifics.get('linkedin', specifics) if isinstance(specifics, dict) else {}
    sources = (profile, linkedin) if isinstance(linkedin, dict) else (profile,)
    for source in sources:
        for key in ('public_picture_url', 'public_picture_url_large', 'profile_picture_url', 'profile_picture_url_large'):
            value = source.get(key)
            if not isinstance(value, str) or len(value) > 4096 or any(char.isspace() for char in value):
                continue
            try:
                url = urlsplit(value)
                if (url.scheme == 'https' and (url.hostname or '').endswith('.licdn.com')
                        and not url.username and not url.password and url.port in (None, 443)):
                    return value
            except ValueError:
                continue
    return ''


async def send_message(account_id: str, provider_id: str, message: str, *, chat_id: str | None = None) -> dict:
    v2 = uses_v2()
    try:
        if chat_id:
            path = f'chats/{quote(chat_id, safe="")}/messages'
            if v2:
                return await request('POST', f'{account_id}/{path}/send', json={'text': message})
            return await request('POST', path, files={'text': (None, message)})
        if v2:
            return await request('POST', f'{account_id}/inboxes/CLASSIC_PRIMARY/chats/send',
                                 json={'users_ids': provider_id, 'text': message})
        return await request('POST', 'chats', files={
            'account_id': (None, account_id), 'attendees_ids': (None, provider_id), 'text': (None, message),
        })
    except UnipileError as exc:
        if exc.status == 400:
            logger.warning(
                'Unipile LinkedIn message rejected (HTTP 400): version=%s type=%s req_id=%s fields=%s',
                'v2' if v2 else 'v1', exc.error_type or '-', exc.request_id or '-',
                ','.join(exc.mentioned_fields) or '-',
            )
        raise


def linkedin_provider_id(profile: dict) -> str | None:
    value = profile.get('provider_id') or profile.get('id')
    return value if isinstance(value, str) and re.fullmatch(r'(?:ACo|ADo)[A-Za-z0-9_-]{1,157}', value) else None


def linkedin_connected(profile: dict) -> bool:
    specifics = profile.get('specifics') or {}
    linkedin = specifics.get('linkedin', specifics) if isinstance(specifics, dict) else {}
    return any(
        source.get('is_mutual_contact') is True or source.get('network_distance') in (1, '1', 'FIRST_DEGREE')
        for source in (profile, linkedin) if isinstance(source, dict)
    )


async def send_invitation(account_id: str, provider_id: str, note: str) -> None:
    payload = {'message': note} if note else {}
    if uses_v2():
        await request('POST', f'{account_id}/users/me/relation-requests', json={'user_id': provider_id, **payload})
    else:
        await request('POST', 'users/invite', json={'account_id': account_id, 'provider_id': provider_id, **payload})
