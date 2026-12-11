import asyncio
import hmac
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import auth
from app.models.auth import AuthUser
from app.routers import prospecting
from app.services import unipile
from app.worker import prospecting_cron
from app.worker import prospecting_outreach


def confirmation_token(response):
    assert response.status_code == 200
    return re.search(r'name="confirmation" value="([^"]+)"', response.text)[1]


def test_outreach_webhook_checks_signature_and_deduplicates_replies():
    conn = AsyncMock()
    conn.fetchval.side_effect = ['acc_example', 'evt_1', 'acc_example', None, 'acc_example', 'evt_2']

    @asynccontextmanager
    async def acquire():
        yield conn

    conn.transaction = acquire
    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    event = {'id': 'evt_1', 'type': 'message.new', 'account_provider': 'linkedin', 'account_id': 'acc_example',
             'payload': {'is_sender': False, 'sender_id': 'ACoExample', 'chat_id': 'chat1',
                         'timestamp': '2026-12-01T10:00:00Z', 'text': 'On en parle demain ?'}}
    receipt = {**event, 'id': 'evt_2', 'type': 'message.receipt.read',
               'payload': {'user_id': 'ACoExample', 'chat_id': 'chat1', 'message_id': 'message_1',
                           'timestamp': '2026-12-01T09:59:00Z'}}
    raw = json.dumps(event).encode()
    timestamp = str(int(time.time()))
    digest = hmac.digest(b'example-secret', timestamp.encode() + b'.' + raw, 'sha256').hex()
    receipt_raw = json.dumps(receipt).encode()
    receipt_digest = hmac.digest(b'example-secret', timestamp.encode() + b'.' + receipt_raw, 'sha256').hex()
    headers = {'unipile-signature': f't={timestamp},v0={digest}'}
    synchronize = AsyncMock()
    with TestClient(app) as client, patch.object(prospecting, 'get_settings', return_value=SimpleNamespace(
            unipile_webhook_secret='example-secret')), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting.prospecting_queue, 'apply_events', synchronize):
        path = '/app/prospecting/events'
        assert client.post(path, content=raw + b' ', headers=headers).status_code == 401
        assert client.post(path, content=raw, headers=headers).status_code == 204
        assert client.post(path, content=raw, headers=headers).status_code == 204
        assert client.post(path, content=receipt_raw,
                           headers={'unipile-signature': f't={timestamp},v0={receipt_digest}'}).status_code == 204
    assert synchronize.await_count == 2
    synchronize.assert_awaited_with(conn, 'acc_example', 'ACoExample')
    assert conn.fetchval.await_args_list[1].args[-2:] == (None, 'On en parle demain ?')
    assert conn.fetchval.await_args.args[1:6] == ('evt_2', 'acc_example', 'message.receipt.read', 'ACoExample', 'chat1')
    assert conn.fetchval.await_args.args[-2:] == ('message_1', None)


def test_outreach_tracking_displays_each_jobs_stored_message():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    common = {'campaign_id': None, 'kind': 'message', 'sender': 'Compte LinkedIn', 'todo_count': 2,
              'updated_at': datetime.now(timezone.utc), 'accepted_at': None, 'replied_at': None}
    sent_id, accepted_id, pending_id = uuid4(), uuid4(), uuid4()
    rows = [
        {**common, 'id': sent_id, 'display_name': 'Marie', 'status': 'sent', 'can_follow_up': True,
         'body': 'Bonjour Marie,\nVoici mon idée <en bref>.\n\nSignature',
         'read_at': common['updated_at'], 'replied_at': common['updated_at']},
        {**common, 'id': uuid4(), 'display_name': 'Paul', 'status': 'failed', 'body': 'Bonjour Paul',
         'reason': 'unipile_invalid_parameters', 'upstream_status': 400},
        {**common, 'id': accepted_id, 'display_name': 'Lou', 'kind': 'invitation', 'status': 'sent',
         'accepted_at': common['updated_at'], 'can_follow_up': True, 'body': ''},
        {**common, 'id': pending_id, 'display_name': 'Romain', 'kind': 'invitation', 'status': 'sent', 'body': ''},
    ]
    conn.fetch.side_effect = [rows, [rows[0], rows[2]], [{'id': None, 'todo_count': 0}]]

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)):
        response = client.get('/app/prospecting/outreach?lang=fr')
        todo = client.get('/app/prospecting/outreach?tab=todo&lang=fr')
        empty = client.get('/app/prospecting/outreach?tab=todo&lang=fr')

    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert 'j.body' in conn.fetch.await_args.args[0]
    assert 'Texte du message' in response.text
    assert '<details class="prospectingOutreachMessage">' in response.text
    assert 'Bonjour Marie,\nVoici mon idée &lt;en bref&gt;.\n\nSignature</p>' in response.text
    assert '<div class="prospectingOutreachText" dir="auto">Bonjour Paul</div>' in response.text
    assert 'Réessayer' in response.text
    assert 'Envoyé Lu Réponse reçue' in response.text
    assert f'/outreach/{sent_id}/compose">Répondre</a>' in response.text
    assert 'Envoyé Invitation acceptée' in response.text
    assert f'/outreach/{accepted_id}/compose">Écrire un message</a>' in response.text
    assert 'En attente d’acceptation' in response.text
    assert f'/outreach/{pending_id}/compose">Romain</a>' in response.text
    assert f'/outreach/{pending_id}/compose">Écrire un message</a>' not in response.text
    assert todo.status_code == empty.status_code == 200
    assert 'À traiter <span class="prospectingSectionCount">2</span>' in todo.text
    assert f'/outreach/{sent_id}/compose?tab=todo">Répondre</a>' in todo.text
    assert 'Bonjour Paul' not in todo.text
    assert 'Aucune invitation acceptée ni réponse à traiter.' in empty.text
    assert [call.args[-1] for call in conn.fetch.await_args_list] == [False, True, True]


def test_outreach_composer_shows_history_suggests_reply_and_confirms_in_original_chat():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    job_id, campaign_id = uuid4(), uuid4()
    job = {'id': job_id, 'campaign_id': campaign_id, 'account_id': 'acc_example', 'profile_slug': 'marie',
           'display_name': 'Marie', 'sender': 'Compte LinkedIn', 'signature': 'Signature', 'draft_message': '',
           'chat_id': 'chat/123==', 'provider_id': 'ACoExample', 'can_follow_up': True, 'tone': 'friendly'}
    invitation = {**job, 'kind': 'invitation', 'chat_id': None}
    message = {**job, 'kind': 'message'}
    conn.fetchrow.side_effect = [invitation, message, message, message, message,
                                 {**message, 'can_follow_up': False}, None]
    occurred = datetime.now(timezone.utc)
    conn.fetch.return_value = [
        {'kind': 'incoming', 'status': None, 'body': 'Conversation distincte',
         'occurred_at': occurred, 'chat_id': 'other-chat'},
        {'kind': 'incoming', 'status': None, 'body': 'Oui, jeudi <matin>.',
         'occurred_at': occurred, 'chat_id': job['chat_id']},
        {'kind': 'message', 'status': 'sent', 'body': 'Avez-vous un moment cette semaine ?',
         'occurred_at': occurred, 'chat_id': job['chat_id']},
    ]

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    quota = AsyncMock(return_value={'remaining': 3, 'limit': 10, 'timezone': 'Europe/Paris'})
    enqueue = AsyncMock(return_value=1)
    suggest = AsyncMock(return_value='Entendu, à jeudi !')
    path = f'/app/prospecting/outreach/{job_id}/compose'
    form = {'csrf': 'test-csrf', 'submission_id': str(uuid4()), 'message': 'Entendu, à jeudi !'}
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting, 'get_settings', return_value=SimpleNamespace(session_cookie_name='session')), \
         patch.object(prospecting.prospecting_queue, 'quota_for', quota), \
         patch.object(prospecting.ai, 'suggest_prospecting_message', suggest), \
         patch.object(prospecting.prospecting_queue, 'enqueue', enqueue):
        client.cookies.set('session', 'test-session')
        invited = client.get(path + '?lang=fr')
        replied = client.get(path + '?lang=fr')
        suggestion = client.post(path.replace('/compose', '/suggestion') + '?lang=fr',
                                 data={'csrf': 'test-csrf', 'current': 'Merci'})
        preview = client.post(path, data=form, follow_redirects=False)
        enqueue.assert_not_awaited()
        answer = client.post(path, data={**form, 'confirmation': confirmation_token(preview)}, follow_redirects=False)
        history_only = client.get(path)
        unavailable = client.get(path)

    assert invited.status_code == replied.status_code == 200
    assert 'merci d’avoir accepté mon invitation.' in invited.text
    assert 'Signature</textarea>' in invited.text
    assert 'Historique de la conversation' in replied.text
    assert 'Oui, jeudi &lt;matin&gt;.' in replied.text
    assert 'Suggérer une réponse avec l’IA' in replied.text
    assert history_only.status_code == 200 and '<textarea id="outreach-message"' not in history_only.text
    assert suggestion.json() == {'text': 'Entendu, à jeudi !'}
    mode, context, locale = suggest.await_args.args
    assert (mode, locale, context['current_draft']) == ('reply', 'fr', 'Merci')
    assert context['conversation'] == [
        {'kind': 'message', 'text': 'Avez-vous un moment cette semaine ?'},
        {'kind': 'incoming', 'text': 'Oui, jeudi <matin>.'},
    ]
    assert unavailable.status_code == 404
    assert answer.status_code == 303 and 'result=outreach_queued' in answer.headers['location']
    enqueue.assert_awaited_once_with(user, 'acc_example', campaign_id, 'message', form['submission_id'],
                                   {'marie': form['message']}, spread=False, chat_id='chat/123==',
                                   provider_id='ACoExample')


def test_suggest_contact_message_scopes_draft_to_the_requested_prospect():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    campaign = {'id': uuid4(), 'goal': 'Découvrir les besoins', 'offer': 'Un échange gratuit'}
    conn.fetchrow.side_effect = [
        {'signature': 'SocialAI'}, {'display_name': 'Lou', 'headline': 'Responsable commerciale'},
        None, None,
    ]

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    suggest = AsyncMock(return_value='Bonjour Lou')
    url = f"/app/prospecting/campaigns/{campaign['id']}/message-suggestion?lang=fr"
    form = {'csrf': 'test-csrf', 'profile_slug': 'lou', 'current': 'Bonjour autrement', 'tone': 'formal'}
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'owned_campaign', AsyncMock(return_value=campaign)), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting.ai, 'suggest_prospecting_message', suggest):
        response = client.post(url, data=form)
        blocked = client.post(url, data={**form, 'profile_slug': 'other'})

    assert response.json() == {'text': 'Bonjour Lou\n\nSocialAI'}
    assert response.headers['cache-control'] == 'no-store'
    assert blocked.status_code == 404
    assert suggest.await_count == 1
    mode, context, locale = suggest.await_args.args
    assert (mode, locale, context['contact']['display_name'], context['tone']) == ('intro', 'fr', 'Lou', 'formal')
    assert context['campaign']['offer'] == 'Un échange gratuit'


def test_prospect_page_shows_detailed_profile_and_only_a_connection_can_send_a_message():
    campaign_id = uuid4()
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    campaign = {'id': campaign_id, 'name': 'Mairies'}
    account = {'unipile_account_id': 'acc_example'}
    contact = {'profile_slug': 'marie-test', 'display_name': 'Marie Test', 'headline': 'Maire',
               'added_at': datetime.now(timezone.utc), 'ignored_at': None, 'draft_message': 'Bonjour',
               'relevance': 80, 'reason': 'Poste adapté', 'invitation_status': None,
               'criterion_scores': '{"role":{"score":80,"evidence":"Poste actuel"}}'}
    conn.fetchrow.side_effect = [campaign, account, contact, campaign, account, contact]
    conn.fetch.return_value = []

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    profile = {'id': 'ACoExample', 'bio': 'Biographie', 'emails': ['private@example.com'],
               'specifics': {'experience': [{'job_title': {'text': 'Maire adjointe'}, 'company': {'name': 'Mairie'}}]}}
    get_profile = AsyncMock(side_effect=[profile, {**profile, 'is_mutual_contact': True}])
    recent = AsyncMock(return_value={'data': [{'text': 'Publication du jour'}]})
    path = f'/app/prospecting/campaigns/{campaign_id}/prospects/marie-test?lang=fr'
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'api_origin', return_value='https://api.unipile.com'), \
         patch.object(unipile, 'get_profile', get_profile), patch.object(unipile, 'recent_profile_posts', recent):
        unknown = client.get(path)
        connected = client.get(path)

    assert unknown.status_code == connected.status_code == 200
    for text in ('Marie Test', 'Biographie', 'Maire adjointe', 'Publication du jour', 'Poste actuel'):
        assert text in unknown.text
    assert 'private@example.com' not in unknown.text
    assert f'formaction="/app/prospecting/campaigns/{campaign_id}/send"' not in unknown.text
    assert f'formaction="/app/prospecting/campaigns/{campaign_id}/send"' in connected.text
    get_profile.assert_awaited_with('acc_example', 'marie-test', detailed=True)


def test_prospect_selection_can_be_ignored_restored_and_exported():
    campaign_id = uuid4()
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.fetchrow.return_value = {'id': campaign_id}
    conn.execute.return_value = 'UPDATE 1'
    conn.fetch.return_value = [{'profile_slug': 'a', 'display_name': '=1+2', 'headline': 'Poste',
                               'company': 'Entreprise', 'location': 'Paris', 'industry': 'Tech',
                               'relevance': 80, 'reason': 'Justification'}]

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    base = f'/app/prospecting/campaigns/{campaign_id}'
    form = {'csrf': 'test-csrf', 'slugs': ['a', 'a', 'b']}
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)):
        ignored = client.post(base + '/ignore', data=form, follow_redirects=False)
        restored = client.post(base + '/ignore?restore=true', data={**form, 'single': 'a'}, follow_redirects=False)
        report = client.post(base + '/export?lang=fr', data=form)
    assert ignored.headers['location'].endswith('result=contacts_ignored')
    assert restored.headers['location'].endswith('result=contacts_restored')
    assert [call.args[1:] for call in conn.execute.await_args_list] == [
        (campaign_id, ['a', 'b'], False), (campaign_id, ['a'], True),
    ]
    assert conn.fetch.await_args.args[1:] == (campaign_id, ['a', 'b'])
    assert report.headers['content-disposition'] == 'attachment; filename="prospects.csv"'
    assert "'=1+2,Poste,Entreprise,Paris,Tech,80" in report.text


def test_linkedin_send_distinguishes_unipile_and_provider_rejections(caplog):
    message = 'Bonjour,\n\nUne question  pour vous.\n\nMerci !'
    upstream = AsyncMock(side_effect=[
        unipile.UnipileError.from_response(httpx.Response(400, json={
            'type': code,
            'detail': 'Invalid users_ids: private recipient',
            'req_id': 'req_example',
        }))
        for code in ('api/invalid_parameters', 'provider/invalid_parameters')
    ])
    with patch.object(unipile, 'get_profile', AsyncMock(return_value={'id': 'ACoExample'})), \
         patch.object(unipile, 'request', upstream), patch.object(unipile, 'uses_v2', return_value=True):
        first = asyncio.run(prospecting.send_to_profile('acc_example', 'example', message))
        second = asyncio.run(prospecting.send_to_profile('acc_example', 'example', message))
    assert first == ('failed', 'unipile_invalid_parameters', 400)
    assert second == ('failed', 'linkedin_invalid_parameters', 400)
    upstream.assert_awaited_with('POST', 'acc_example/inboxes/CLASSIC_PRIMARY/chats/send',
                                 json={'users_ids': 'ACoExample', 'text': message})
    assert 'version=v2 type=api/invalid_parameters req_id=req_example fields=users_ids' in caplog.text
    for private_value in ('private recipient', 'acc_example', 'ACoExample', 'Bonjour'):
        assert private_value not in caplog.text


def test_linkedin_reply_uses_the_original_chat_and_records_message_ids():
    receipt = {}
    with patch.object(unipile, 'uses_v2', return_value=True), \
         patch.object(unipile, 'get_profile', AsyncMock()) as lookup, \
         patch.object(unipile, 'request', AsyncMock(return_value={'message_id': ['message_2']})) as upstream:
        outcome = asyncio.run(prospecting.send_to_profile(
            'acc_example', 'marie', 'À jeudi !', chat_id='chat/123==', provider_id='ACoExample', receipt=receipt,
        ))

    assert outcome == ('sent', None, None)
    assert receipt == {'provider_id': 'ACoExample', 'message_ids': ['message_2']}
    lookup.assert_not_awaited()
    upstream.assert_awaited_once_with('POST', 'acc_example/chats/chat%2F123%3D%3D/messages/send',
                                     json={'text': 'À jeudi !'})


def test_provider_id_is_not_used_as_a_public_profile_link():
    identifier = 'ACoAAci6x94bT0VoH3kF8IIqXCIku5h9DbzY41Y'
    results = {'data': [
        {'public_identifier': identifier, 'profile_url': f'https://www.linkedin.com/in/{identifier}'},
        {'public_identifier': identifier, 'profile_url': 'https://www.linkedin.com/in/contact-valide'},
    ]}
    assert [slug for slug, _ in prospecting_cron.real_profiles(results)] == ['contact-valide']
    with patch.object(unipile, 'get_profile', AsyncMock()) as lookup:
        outcome = asyncio.run(prospecting.send_to_profile('acc_example', identifier.lower(), 'Bonjour'))
    assert outcome == ('failed', 'invalid_profile', None)
    lookup.assert_not_awaited()


def test_invitation_batch_uses_linkedin_ids_and_skips_existing_or_connected_profiles():
    campaign_id = uuid4()
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.fetchrow.side_effect = [{'id': campaign_id}, {'unipile_account_id': 'acc_example'}] * 2
    conn.fetch.return_value = [{'profile_slug': slug} for slug in ('new', 'existing', 'connected')]
    conn.fetchval.side_effect = [True, None]

    @asynccontextmanager
    async def acquire():
        yield conn

    conn.transaction = acquire
    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    lookup = AsyncMock(side_effect=[
        {'id': 'ACoNew'}, {'id': 'ACoExisting'},
        {'id': 'ACoConnected', 'specifics': {'is_mutual_contact': True}},
    ])
    upstream = AsyncMock(return_value={})
    enqueue = AsyncMock(return_value=3)
    quota = AsyncMock(return_value={'limit': 10, 'remaining': 10, 'timezone': 'Europe/Paris'})
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'get_profile', lookup), patch.object(unipile, 'request', upstream), \
         patch.object(prospecting.prospecting_queue, 'quota_for', quota), \
         patch.object(prospecting.prospecting_queue, 'enqueue', enqueue), \
         patch.object(unipile, 'uses_v2', return_value=True):
        client.cookies.set(prospecting.get_settings().session_cookie_name, 'test-session-cookie')
        path = f'/app/prospecting/campaigns/{campaign_id}/invitations'
        data = {
            'csrf': 'test-csrf', 'slugs': ['new', 'existing', 'connected'], 'note': 'Bonjour',
        }
        preview = client.post(path, data=data, follow_redirects=False)
        upstream.assert_not_awaited()
        response = client.post(path, data={**data, 'confirmation': confirmation_token(preview)}, follow_redirects=False)
        upstream.assert_not_awaited()
        outcomes = [
            asyncio.run(prospecting_outreach.deliver_outreach({
                'account_id': 'acc_example', 'profile_slug': slug, 'body': 'Bonjour',
                'kind': 'invitation', 'campaign_id': campaign_id,
            }, {}))
            for slug in data['slugs']
        ]

    assert response.status_code == 303
    assert 'result=outreach_queued' in response.headers['location']
    assert [outcome[0] for outcome in outcomes] == ['sent', 'skipped', 'skipped']
    assert enqueue.await_args.args[1:4] == ('acc_example', campaign_id, 'invitation')
    upstream.assert_awaited_once_with('POST', 'acc_example/users/me/relation-requests',
                                      json={'user_id': 'ACoNew', 'message': 'Bonjour'})
    assert any(call.args[1:] == ('acc_example', 'ACoNew', 'invited') for call in conn.execute.await_args_list)
    assert "'connected'" in conn.execute.await_args.args[0]


def test_missing_search_photo_is_fetched_from_the_full_linkedin_profile():
    campaign_id = uuid4()
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.fetchrow.side_effect = [{'id': campaign_id}, {'unipile_account_id': 'acc_example'}]
    conn.fetchval.return_value = True

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    url = 'https://media.licdn.com/dms/image/profile-photo'
    profile = AsyncMock(return_value={'specifics': {'linkedin': {'public_picture_url_large': url}}})
    with TestClient(app) as client, patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'get_profile', profile):
        response = client.get(f'/app/prospecting/campaigns/{campaign_id}/photos/contact-ia', follow_redirects=False)
    assert response.status_code == 302
    assert response.headers['location'] == url
    profile.assert_awaited_once_with('acc_example', 'contact-ia')
    assert conn.execute.await_args.args[1:] == (campaign_id, 'contact-ia', url)


def test_search_keeps_linkedin_results_when_keyword_and_scoring_steps_fail():
    job = {'id': uuid4(), 'target': 'Responsable IA B2B', 'goal': 'Discovery call', 'offer': 'Assessment',
           'unipile_account_id': 'acc_example', 'search_keywords': '', 'search_locale': 'fr'}
    first = {'type': 'individual', 'public_identifier': 'contact-ia', 'display_name': 'Contact IA',
             'description': 'Responsable IA', 'public_picture_url': 'https://media.licdn.com/dms/image/photo'}
    second = {**first, 'public_identifier': 'contact-b2b', 'display_name': 'Contact B2B',
              'public_picture_url': 'https://media.licdn.com.example.com/photo'}
    search = AsyncMock(side_effect=[{'data': [first], 'next_cursor': 'next'}, {'data': [first, second]}])
    state = AsyncMock(return_value=True)
    ai_error = prospecting.ai.AIGenerationError('Mock failure')
    with patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting.ai, 'prospecting_keywords', AsyncMock(side_effect=ai_error)), \
         patch.object(prospecting.ai, 'rank_prospecting_contacts', AsyncMock(side_effect=ai_error)), \
         patch.object(prospecting.ai, 'draft_prospecting_messages', AsyncMock()) as draft:
        asyncio.run(prospecting_cron.search_campaign(job))
    draft.assert_not_awaited()
    assert [call.kwargs['cursor'] for call in search.await_args_list] == [None, 'next']
    assert [call.kwargs['stage'] for call in state.await_args_list if 'stage' in call.kwargs] == [
        'discovery', 'preparation', 'scoring',
        'discovery', 'preparation', 'scoring',
    ]
    first_row = state.await_args_list[1].kwargs['profiles'][0]
    assert first_row[1] == 'contact-ia'
    assert first_row[-1] == first['public_picture_url']
    assert state.await_args.kwargs == {'status': 'done', 'result': 'matches_ready'}


def test_search_criteria_limit_scoring_to_eligible_profiles():
    job = {'id': uuid4(), 'unipile_account_id': 'acc_example', 'search_keywords': 'mairie',
           'target': 'Mairies', 'goal': 'Échange', 'offer': 'Conseil', 'search_locale': 'fr',
           'search_max_profiles': 3, 'search_min_score': 60, 'search_criteria': 'France',
           'search_exclusions': 'Exclu SARL'}
    search = AsyncMock(return_value={'data': [
        {'public_identifier': 'excluded', 'company': {'name': 'Exclu SARL'}},
        {'public_identifier': 'below-threshold'},
        {'public_identifier': 'qualified'},
        {'public_identifier': 'over-cap'},
    ], 'next_cursor': 'next'})
    rank = AsyncMock(return_value=[{'index': 0, 'score': 59, 'reason': 'Écart'},
                                   {'index': 1, 'score': 60, 'reason': 'Correspond'}])
    draft = AsyncMock()
    state = AsyncMock(return_value=True)
    with patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting.ai, 'rank_prospecting_contacts', rank), \
         patch.object(prospecting.ai, 'draft_prospecting_messages', draft):
        asyncio.run(prospecting_cron.search_campaign(job))

    search.assert_awaited_once()
    assert rank.await_args.args[0] == 'Mairies\nFrance'
    assert len(rank.await_args.args[1]) == 2
    draft.assert_not_awaited()
    saved = state.await_args_list[-2].kwargs
    assert saved['qualified'] == {'qualified'}
    assert [row[1] for row in saved['profiles']] == ['excluded', 'below-threshold', 'qualified']


def test_search_requires_named_employer_even_without_score_threshold():
    job = {'id': uuid4(), 'unipile_account_id': 'acc_example', 'search_keywords': 'Chef de projet',
           'target': 'Chef de projet chez Coppelis', 'search_min_score': None}
    search = AsyncMock(return_value={'items': [
        {'public_identifier': 'wrong-company', 'company': {'name': 'Autre société'},
         'headline': 'Chef de projet chez Coppelis'},
        {'public_identifier': 'unknown-company', 'headline': 'Gestion de projets'},
        {'public_identifier': 'matching-company', 'company': {'name': 'COPPELIS'}},
        {'public_identifier': 'matching-headline', 'headline': 'Chef de projet chez Coppelis | IT'},
    ]})
    state = AsyncMock(return_value=True)
    analysis = AsyncMock(return_value={})
    with patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting_cron, 'analyse_contacts', analysis):
        asyncio.run(prospecting_cron.search_campaign(job))

    expected = {'matching-company', 'matching-headline'}
    assert {slug for slug, _ in analysis.await_args.args[1]} == expected
    assert state.await_args_list[-2].kwargs['qualified'] == expected


def test_append_search_skips_previous_contacts_and_keeps_looking_on_later_pages():
    job = {'id': uuid4(), 'unipile_account_id': 'acc_example', 'search_keywords': 'Chef de projet',
           'search_append': True, 'search_max_profiles': 2, 'search_min_score': None}
    conn = AsyncMock()
    conn.fetch.return_value = [{'profile_slug': 'known-contact'}, {'profile_slug': 'ignored-contact'}]

    @asynccontextmanager
    async def acquire():
        yield conn

    search = AsyncMock(side_effect=[
        {'items': [{'public_identifier': 'KNOWN-contact'}], 'next_cursor': 'page-2'},
        {'items': [{'public_identifier': 'ignored-contact'}], 'next_cursor': 'page-3'},
        {'items': [{'public_identifier': 'known-contact'}], 'next_cursor': 'page-4'},
        {'items': [{'public_identifier': 'new-one'}, {'public_identifier': 'new-two'},
                   {'public_identifier': 'over-cap'}]},
    ])
    state = AsyncMock(return_value=True)
    analysis = AsyncMock(return_value={})
    with patch.object(prospecting_cron, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting_cron, 'analyse_contacts', analysis):
        asyncio.run(prospecting_cron.search_campaign(job))

    assert [call.kwargs['cursor'] for call in search.await_args_list] == [None, 'page-2', 'page-3', 'page-4']
    assert [slug for slug, _ in analysis.await_args.args[1]] == ['new-one', 'new-two']
    assert state.await_args_list[-2].kwargs['qualified'] == {'new-one', 'new-two'}
    assert state.await_args.kwargs == {'status': 'done', 'result': 'matches_ready'}


def test_stopped_search_does_not_save_or_analyze_an_inflight_response():
    job = {'id': uuid4(), 'unipile_account_id': 'acc_example', 'search_keywords': 'mairie'}
    search = AsyncMock(return_value={'data': [{'public_identifier': 'contact'}]})
    state = AsyncMock(side_effect=[True, False])
    analysis = AsyncMock()
    with patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting_cron, 'analyse_contacts', analysis):
        asyncio.run(prospecting_cron.search_campaign(job))

    assert state.await_count == 2
    assert state.await_args.kwargs['stage'] == 'preparation'
    analysis.assert_not_awaited()


def test_linkedin_search_url_is_sent_to_the_provider_with_its_filters():
    url = 'https://www.linkedin.com/search/results/people/?keywords=maire&geoUrn=%5B%22101%22%5D'
    upstream = AsyncMock(return_value={'data': []})
    with patch.object(unipile, 'request', upstream):
        with patch.object(unipile, 'uses_v2', return_value=True):
            asyncio.run(unipile.search_contacts_from_url('acc_example', url, limit=10, offset=20))
            upstream.assert_awaited_with('POST', 'acc_example/linkedin/search',
                                         params={'limit': 10, 'offset': 20}, json={'url': url})
        with patch.object(unipile, 'uses_v2', return_value=False):
            asyncio.run(unipile.search_contacts_from_url('account', url, limit=10, cursor='next'))
            upstream.assert_awaited_with('POST', 'linkedin/search',
                                         params={'account_id': 'account', 'limit': 10, 'cursor': 'next'},
                                         json={'url': url})


def test_search_url_batches_keep_provider_order_and_resume_without_ai():
    job = {'id': uuid4(), 'search_run_id': uuid4(), 'unipile_account_id': 'acc_example',
           'search_url': 'https://www.linkedin.com/search/results/people/?keywords=maire', 'search_max_profiles': 2}
    conn = AsyncMock()
    conn.fetch.side_effect = [[], [{'profile_slug': 'zeta', 'search_position': 1},
                                 {'profile_slug': 'alpha', 'search_position': 2}]]

    @asynccontextmanager
    async def acquire():
        yield conn

    lookup = AsyncMock(side_effect=[
        {'data': [{'public_identifier': 'zeta'}], 'next_cursor': 'next', 'total_count': 3},
        {'data': [{'public_identifier': 'alpha'}], 'total_count': 3},
        {'data': [{'public_identifier': 'middle'}], 'total_count': 3},
    ])
    state = AsyncMock(return_value=True)
    analysis = AsyncMock()
    with patch.object(prospecting_cron, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(prospecting_cron, 'analyse_contacts', analysis), \
         patch.object(unipile, 'search_contacts_from_url', lookup), \
         patch.object(unipile, 'uses_v2', return_value=True):
        asyncio.run(prospecting_cron.search_campaign(job))
        bookmark = state.await_args.kwargs['next_page']
        assert bookmark == {'offset': 2}
        assert state.await_args.kwargs['positions'] == {'alpha': 2}
        asyncio.run(prospecting_cron.search_campaign({**job, 'search_append': True, 'search_next_page': json.dumps(bookmark)}))

    assert [call.kwargs['cursor'] for call in lookup.await_args_list] == [None, 'next', None]
    assert [call.kwargs['offset'] for call in lookup.await_args_list] == [0, 1, 2]
    assert state.await_args_list[1].kwargs['positions'] == {'zeta': 1}
    assert state.await_args.kwargs['positions'] == {'middle': 3}
    assert state.await_args.kwargs['next_page'] is None
    assert state.await_args.kwargs['result'] == 'search_url_ready'
    analysis.assert_not_awaited()


def test_campaign_rejects_profile_urls_and_queues_a_single_search_link():
    cid = uuid4()
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='admin@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.execute.return_value = 'UPDATE 1'
    campaign = {'id': cid, 'target': '', 'search_status': 'idle'}

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    path = f'/app/prospecting/campaigns/{cid}/search'
    url = 'https://www.linkedin.com/search/results/people/?keywords=chef&network=%5B%22S%22%5D'
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting, 'owned_campaign', AsyncMock(return_value=campaign)), \
         patch.object(prospecting, 'connected_account', AsyncMock(return_value={'unipile_account_id': 'acc_example'})):
        invalid = client.post(path, data={'csrf': 'test-csrf', 'search_url': 'https://www.linkedin.com/in/example'},
                              follow_redirects=False)
        spoofed = client.post(path, data={'csrf': 'test-csrf', 'search_url': url.replace('linkedin.com', 'linkedin.com.example')},
                              follow_redirects=False)
        conn.execute.assert_not_awaited()
        queued = client.post(path, data={'csrf': 'test-csrf', 'search_url': url},
                             follow_redirects=False)

    assert 'result=search_url_invalid' in invalid.headers['location']
    assert 'result=search_url_invalid' in spoofed.headers['location']
    assert 'result=search_queued' in queued.headers['location']
    assert conn.execute.await_args.args[-1] == url


def test_empty_automatic_search_retries_individual_job_titles():
    job = {'id': uuid4(), 'target': 'Maire et adjoint et agent municipal',
           'unipile_account_id': 'acc_example', 'search_keywords': ''}
    search = AsyncMock(side_effect=[
        {'data': []}, {'data': []},
        {'data': [{'type': 'individual', 'public_identifier': 'adjoint-exemple'}]},
    ])
    state = AsyncMock(return_value=True)
    with patch.object(prospecting_cron, 'set_search_state', state), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting.ai, 'prospecting_keywords', AsyncMock(return_value='"maire" OR "adjoint au maire"')), \
         patch.object(prospecting_cron, 'analyse_contacts', AsyncMock(return_value={})):
        asyncio.run(prospecting_cron.search_campaign(job))

    assert [call.args[1] for call in search.await_args_list] == ['"maire" OR "adjoint au maire"', 'maire', 'adjoint au maire']
    assert state.await_args.kwargs == {'status': 'done', 'result': 'matches_ready'}


def test_linkedin_followers_use_the_connected_account_and_render_safe_profile_links():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='test@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.fetchrow.return_value = {'unipile_account_id': 'acc_example', 'display_name': 'LinkedIn Test'}

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    upstream = AsyncMock(return_value={'data': [
        {'display_name': 'Camille', 'description': 'Designer', 'profile_url': 'https://linkedin.com/in/camille'},
        {'display_name': 'Alex', 'profile_url': 'https://linkedin.com.example/in/alex'},
    ]})
    with TestClient(app) as client, \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'uses_v2', return_value=True), patch.object(unipile, 'request', upstream):
        response = client.get('/app/prospecting/followers?offset=20', headers={'Accept-Language': 'fr'})

    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert 'Mes abonnés LinkedIn' in response.text
    assert 'https://www.linkedin.com/in/camille' in response.text
    assert 'linkedin.com.example' not in response.text
    assert '?offset=40' in response.text
    assert conn.fetchrow.await_args.args[-2:] == (user.id, user.active_workspace_id)
    upstream.assert_awaited_once_with('GET', 'acc_example/users/me/followers', params={'limit': 20, 'offset': 20})


def test_v2_links_an_existing_linkedin_account_with_the_server_key():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='test@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.fetchval.return_value = 'acc_example'

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user

    def unipile_response(request):
        assert str(request.url) == 'https://api.unipile.com/v2/accounts/acc_example'
        assert request.headers['X-API-KEY'] == 'test-key'
        return httpx.Response(200, json={'id': 'acc_example', 'provider': 'linkedin', 'status': 'running', 'name': 'LinkedIn Test'})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(unipile_response))
    settings = SimpleNamespace(unipile_dsn='', unipile_api_key='test-key')
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'get_settings', return_value=settings), \
         patch.object(unipile.httpx, 'AsyncClient', return_value=upstream):
        response = client.post('/app/prospecting/attach', data={'csrf': 'test-csrf', 'account_id': 'acc_example'},
                               follow_redirects=False)
    assert response.headers['location'] == '/app/prospecting?result=attached'
    assert conn.fetchval.await_args.args[1:] == (user.id, user.active_workspace_id, 'acc_example', 'LinkedIn Test')


def test_prospecting_denies_direct_access_to_non_admins():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='test@example.com',
                    session_id='test-session', request_token='test-token')
    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    with TestClient(app) as client, patch.object(auth, 'require_auth', AsyncMock(return_value=user)), \
         patch.object(prospecting, 'get_pool') as pool:
        assert client.get('/app/prospecting').status_code == 403
        assert client.post('/app/prospecting/campaigns', data={
            'csrf': 'token', 'name': 'Campaign', 'target': 'Marketing',
        }).status_code == 403
        pool.assert_not_called()


def test_unipile_profile_url_is_normalized_without_fetching_the_input_url():
    assert unipile.profile_slug('https://www.linkedin.com/in/jean-test/?trk=example') == 'jean-test'
    for url in ('https://linkedin.com.example.org/in/jean', 'https://linkedin.com/in/jean%2Ftest',
                'https://linkedin.com/company/jean', 'http://linkedin.com/in/jean'):
        try:
            unipile.profile_slug(url)
        except ValueError:
            continue
        raise AssertionError(f'Unexpected valid URL: {url}')


def test_send_is_scoped_to_the_active_account_and_deduplicates_the_same_submission():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='test@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    conn = AsyncMock()
    conn.fetchrow.return_value = {'unipile_account_id': 'account_id', 'display_name': 'Test'}
    conn.fetchval.side_effect = [uuid4(), uuid4(), None, None]
    conn.fetch.return_value = []

    @asynccontextmanager
    async def acquire():
        yield conn

    conn.transaction = acquire
    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    api = AsyncMock()
    enqueue = AsyncMock(side_effect=[2, 0])
    quota = AsyncMock(return_value={'limit': 10, 'remaining': 1, 'timezone': 'Europe/Paris'})
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'api_origin', return_value='https://api1.unipile.com:13111'), \
         patch.object(prospecting.prospecting_queue, 'quota_for', quota), \
         patch.object(prospecting.prospecting_queue, 'enqueue', enqueue), \
         patch.object(unipile, 'request', api):
        data = {'csrf': 'test-csrf', 'submission_id': str(uuid4()),
                'profile_urls': ('https://www.linkedin.com/in/jean-test/\n'
                                 'https://www.linkedin.com/in/marie-test/\n'
                                 'https://www.linkedin.com/in/JEAN-TEST/?trk=test'), 'message': 'Bonjour'}
        invalid = client.post('/app/prospecting/send', data={**data, 'csrf': 'invalid'}, follow_redirects=False)
        assert invalid.status_code == 403
        page = client.get('/app/prospecting?lang=fr')
        assert page.status_code == 200
        assert 'Nouvelle campagne' in page.text
        assert 'value="account_id"' not in page.text
        campaign_id = uuid4()
        conn.fetch.side_effect = [[{'id': campaign_id, 'name': 'IA B2B', 'search_status': 'running',
                                    'search_progress': 50, 'search_result': '', 'found': 12,
                                    'added': 2, 'sent': 1, 'failed': 0, 'review': 0}], []]
        dashboard = client.get('/app/prospecting?lang=fr')
        assert 'data-grid-view="prospecting_campaigns"' in dashboard.text
        assert f'/app/prospecting/campaigns/{campaign_id}' in dashboard.text
        assert 'data-stat="found">12' in dashboard.text
        assert 'data-stat="progress">50%' in dashboard.text
        client.cookies.set(prospecting.get_settings().session_cookie_name, 'test-session-cookie')
        preview = client.post('/app/prospecting/send', data=data, follow_redirects=False)
        confirmed = {**data, 'confirmation': confirmation_token(preview)}
        assert 'Bonjour' in preview.text
        edited = client.post('/app/prospecting/send', data={**confirmed, 'message': 'Different'}, follow_redirects=False)
        assert edited.headers['location'].endswith('result=confirmation_expired')
        missing_spread = client.post('/app/prospecting/send', data=confirmed, follow_redirects=False)
        assert missing_spread.status_code == 200
        enqueue.assert_not_awaited()
        api.assert_not_awaited()
        confirmed['spread'] = 'true'
        response = client.post('/app/prospecting/send', data=confirmed, follow_redirects=False)
        replay = client.post('/app/prospecting/send', data=confirmed, follow_redirects=False)
    assert response.headers['location'] == '/app/prospecting/outreach?result=outreach_queued'
    assert replay.headers['location'] == '/app/prospecting/outreach?result=already_submitted'
    api.assert_not_awaited()
    assert conn.fetchrow.await_args.args[1:] == (user.id, user.active_workspace_id)
    assert enqueue.await_args.args[1:] == (
        'account_id', None, 'message', data['submission_id'], {'jean-test': 'Bonjour', 'marie-test': 'Bonjour'},
    )
    assert enqueue.await_args.kwargs == {'spread': True}


def test_campaign_preflight_excludes_an_already_queued_contact_without_a_draft():
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='test@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    campaign_id = uuid4()
    conn = AsyncMock()
    conn.fetchrow.side_effect = [{'id': campaign_id}, {'unipile_account_id': 'account_id', 'display_name': 'Sender'}]
    conn.fetch.return_value = [
        {'profile_slug': 'marie', 'display_name': 'Marie', 'status': None},
        {'profile_slug': 'alice', 'display_name': 'Alice', 'status': 'queued'},
    ]

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    quota = AsyncMock(return_value={'remaining': 3, 'limit': 10, 'timezone': 'Europe/Paris'})
    enqueue = AsyncMock()
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(prospecting.prospecting_queue, 'quota_for', quota), \
         patch.object(prospecting.prospecting_queue, 'enqueue', enqueue):
        client.cookies.set(prospecting.get_settings().session_cookie_name, 'test-session')
        response = client.post(f'/app/prospecting/campaigns/{campaign_id}/send?lang=fr', data={
            'csrf': 'test-csrf', 'submission_id': str(uuid4()), 'slugs': ['marie', 'alice'],
            'message:marie': 'Bonjour Marie',
        }, follow_redirects=False)

    assert response.status_code == 200 and confirmation_token(response)
    assert 'Alice · En attente' in response.text
    assert 'name="slugs" value="marie"' in response.text
    assert 'name="slugs" value="alice"' not in response.text
    enqueue.assert_not_awaited()


def test_campaign_suggestions_use_real_profiles_and_only_added_contacts_can_be_sent():
    campaign_id = uuid4()
    user = AuthUser(id=str(uuid4()), active_workspace_id=str(uuid4()), email='test@example.com',
                    session_id='test-session', request_token='test-token', is_super_admin=True)
    account = {'unipile_account_id': 'account_id', 'display_name': 'Sender'}
    campaign = {'id': campaign_id, 'name': 'Campaign', 'target': 'SaaS marketing leads',
                'goal': 'Discovery call', 'offer': 'Workflow assessment', 'search_status': 'done',
                'search_progress': 100, 'search_result': 'matches_ready', 'found': 2}
    conn = AsyncMock()
    conn.fetchrow.side_effect = [campaign, account, account, campaign, campaign, account, campaign, campaign, campaign,
                                 account, campaign, account, campaign, account, account, campaign]
    conn.fetchval.return_value = campaign_id
    conn.execute.return_value = 'UPDATE 1'
    prospect = {'profile_slug': 'jean-test', 'display_name': 'Jean Test', 'headline': 'Marketing',
                'location': 'Paris', 'reason': 'Matching role', 'relevance': 90, 'status': None,
                'draft_message': 'A personalized opening', 'photo_url': 'https://media.licdn.com/dms/image/photo'}
    profiles = [{**prospect, 'added_at': None},
                {**prospect, 'profile_slug': 'marie-test', 'display_name': 'Marie Test',
                 'added_at': datetime.now(timezone.utc)}]
    conn.fetch.side_effect = [[campaign], profiles, [], [campaign], profiles, [], [], [{'profile_slug': 'marie-test'}],
                              [{'profile_slug': 'marie-test'}], [{**prospect, 'profile_slug': 'marie-test'}], [], []]

    @asynccontextmanager
    async def acquire():
        yield conn

    app = FastAPI()
    app.include_router(prospecting.router, prefix='/app')
    app.dependency_overrides[prospecting.require_admin] = lambda: user
    search = AsyncMock(return_value={'data': [
        {'type': 'individual', 'profile_url': 'https://www.linkedin.com/in/jean-test',
         'display_name': 'Jean Test', 'description': 'Marketing', 'specifics': {'linkedin': {'location': 'Paris'}}},
        {'type': 'individual', 'profile_url': 'https://example.com/in/fake', 'display_name': 'Untrusted profile'},
    ]})
    ranking = AsyncMock(return_value=[{'index': 0, 'score': 90, 'reason': 'Matching role'},
                                      {'index': 9, 'score': 100, 'reason': 'Invented profile'}])
    send = AsyncMock(return_value=prospecting.notice('batch_processed', campaign_id))
    message_drafts = AsyncMock(return_value=[{'index': 0, 'text': 'Hello Marie, I noticed your experience.'}])
    campaign_draft = AsyncMock(return_value={key: campaign[key] for key in ('name', 'target', 'goal', 'offer')})
    base = f'/app/prospecting/campaigns/{campaign_id}'
    form = {'csrf': 'test-csrf'}
    with TestClient(app) as client, patch.object(prospecting, 'form_token', return_value='test-csrf'), \
         patch.object(prospecting, 'get_pool', return_value=SimpleNamespace(acquire=acquire)), \
         patch.object(unipile, 'api_origin', return_value='https://api1.unipile.com:13111'), \
         patch.object(unipile, 'search_contacts', search), \
         patch.object(prospecting.ai, 'prospecting_keywords', AsyncMock(return_value='Marketing')), \
         patch.object(prospecting.ai, 'rank_prospecting_contacts', ranking), \
         patch.object(prospecting.ai, 'draft_prospecting_campaign', campaign_draft), \
         patch.object(prospecting.ai, 'draft_prospecting_messages', message_drafts), \
         patch.object(unipile, 'get_profile', AsyncMock(return_value={'first_name': 'Marie', 'description': 'B2B strategy'})), \
         patch.object(prospecting.prospecting_queue, 'quota_for', AsyncMock(return_value={
             'limit': 10, 'remaining': 10, 'timezone': 'Europe/Paris'})), \
         patch.object(prospecting, 'send_batch', send):
        created = client.post('/app/prospecting/campaigns', data={**form, 'name': 'Campaign', 'target': campaign['target']}, follow_redirects=False)
        assert 'result=campaign_created' in created.headers['location']
        assert conn.fetchval.await_args.args[-3] == 'idle'
        launched = client.post('/app/prospecting/campaigns', data={
            **form, **{key: campaign[key] for key in ('name', 'target', 'goal', 'offer')},
            'intent': 'launch', 'keywords': 'marketing',
        }, follow_redirects=False)
        assert launched.headers['location'] == f'{base}?result=search_queued'
        assert conn.fetchval.await_args.args[-3] == 'queued'
        assert conn.fetchval.await_args.args[-1] == 'marketing'
        searched = client.post(base + '/search', data=form, follow_redirects=False)
        assert 'result=search_queued' in searched.headers['location']
        page = client.get(f'{base}?lang=en')
        assert page.status_code == 200
        assert all(label in page.text for label in ('Suggested profiles', 'Campaign contacts', 'Jean Test'))
        assert 'name="message:jean-test"' not in page.text
        assert 'A personalized opening' not in page.text
        assert '/draft-messages' not in page.text
        assert f'class="prospectingName" href="{base}/prospects/jean-test">Jean Test</a>' in page.text
        assert page.text.count('popovertarget="prospect-actions-1"') == 1
        assert 'Next step' in page.text and 'Add to campaign' in page.text
        assert f'value="jean-test" formaction="{base}/contacts"' in page.text
        assert 'src="https://media.licdn.com/dms/image/photo"' in page.text
        assert 'name="message:marie-test"' not in page.text
        added = client.post(base + '/contacts', data={**form, 'slugs': 'marie-test', 'message:marie-test': 'Edited when adding'}, follow_redirects=False)
        assert added.headers['location'] == f'{base}?section=contacts&result=contacts_added'
        contacts_page = client.get(added.headers['location'] + '&lang=en')
        assert contacts_page.status_code == 200
        assert 'name="message:marie-test"' in contacts_page.text
        assert '/draft-messages' in contacts_page.text
        assert 'name="message:jean-test"' not in contacts_page.text
        assert 'data-grid-view="prospecting_contacts"' in contacts_page.text
        assert 'data-grid-hidden data-grid-sort="Descending">Date added' in contacts_page.text
        assert 'class="prospectingTable"' not in contacts_page.text
        assert 'id="prospect-actions-1" popover data-prospect-menu' in contacts_page.text
        assert f'value="marie-test" formaction="{base}/send"' in contacts_page.text
        assert 'href="https://www.linkedin.com/in/marie-test"' in contacts_page.text
        assert 'Contact prospect' in contacts_page.text
        assert 'data-message-review' in contacts_page.text
        assert 'data-draft-dialog' in contacts_page.text
        body = 'Hello Marie,\n\nI have a  question for you.\n\nThanks!'
        message = {**form, 'submission_id': str(uuid4()), 'message:jean-test': 'Hello Jean', 'message:marie-test': body}
        rejected = client.post(base + '/send', data={**message, 'slugs': 'jean-test'}, follow_redirects=False)
        assert 'result=pick_contacts' in rejected.headers['location']
        client.cookies.set(prospecting.get_settings().session_cookie_name, 'test-session-cookie')
        selection = {**message, 'slugs': 'marie-test'}
        preview = client.post(base + '/send', data=selection, follow_redirects=False)
        assert f'<textarea hidden name="message:marie-test">\n{body}</textarea>' in preview.text
        send.assert_not_awaited()
        accepted = client.post(base + '/send', data={
            **selection, 'message:marie-test': body.replace('\n', '\r\n'), 'confirmation': confirmation_token(preview),
        }, follow_redirects=False)
        assert 'result=batch_processed' in accepted.headers['location']
        drafted = client.post(base + '/draft-messages', data={**form, 'slugs': 'marie-test'}, follow_redirects=False)
        assert 'result=message_drafts_ready' in drafted.headers['location']
        brief = client.post('/app/prospecting/campaigns/draft', data={**form, 'offer_prompt': 'Consulting for SaaS teams'})
        assert brief.status_code == 200
        assert 'Workflow assessment' in brief.text
        campaign_draft.assert_awaited_once()
        assert campaign_draft.await_args.args[0] == {
            'name': '', 'target': '', 'goal': '', 'offer': '', 'offer_prompt': 'Consulting for SaaS teams',
        }
        saved = client.post(base + '/save-message', data={**form, 'single': 'jean-test', 'message:jean-test': 'Edited opening'},
                            follow_redirects=False)
        assert 'result=message_saved' in saved.headers['location']
    assert any(call.args[1:] == (campaign_id, ['marie-test'], ['Edited when adding']) for call in conn.execute.await_args_list)
    assert conn.execute.await_args.args[1:] == (campaign_id, 'jean-test', 'Edited opening')
    search.assert_not_awaited()
    assert conn.executemany.await_args.args[1] == [(campaign_id, 'marie-test', 'Hello Marie, I noticed your experience.')]
    assert message_drafts.await_args.args[1] == [{'index': 0, 'first_name': 'Marie', 'headline': 'B2B strategy', 'location': 'Paris'}]
    send.assert_awaited_once()
    assert send.await_args.args[-3:] == (['marie-test'], {'marie-test': body}, campaign_id)
