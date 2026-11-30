import asyncio
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import networks
from app.services import buffer


def buffer_response(data):
    return httpx.Response(200, json=data, request=httpx.Request('POST', buffer.BUFFER_GRAPHQL_URL))


def test_buffer_discovery_reads_all_organizations_and_returns_no_credentials():
    async def graphql(key, query):
        assert key == 'example-key'
        if 'GetOrganizations' in query:
            return buffer_response({'data': {'account': {'organizations': [
                {'id': 'org-one', 'name': 'Organization one'}, {'id': 'org-two', 'name': 'Organization two'},
            ]}}})
        if 'org-one' in query:
            return buffer_response({'data': {'channels': [
                {'id': 'channel-one', 'displayName': 'Team LinkedIn', 'service': 'linkedin'},
            ]}})
        assert 'org-two' in query
        return buffer_response({'errors': [{'message': 'Upstream details should stay private'}]})

    app = FastAPI()
    app.include_router(networks.router, prefix='/app')
    app.dependency_overrides[networks.require_auth] = lambda: object()
    with TestClient(app) as client, patch.object(buffer, 'buffer_graphql_request', side_effect=graphql) as upstream:
        response = client.post('/app/networks/buffer/channels', json={'api_key': 'example-key'})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert response.json() == {'success': True, 'partial': True, 'channels': [
        {'id': 'channel-one', 'name': 'Team LinkedIn', 'service': 'linkedin', 'organization': 'Organization one'},
    ]}
    assert upstream.await_count == 3


def test_buffer_discovery_can_return_an_empty_channel_list():
    with patch.object(buffer, 'buffer_graphql_request', return_value=buffer_response({
        'data': {'account': {'organizations': []}},
    })):
        assert asyncio.run(buffer.discover_channels('example-key')) == ([], False)
