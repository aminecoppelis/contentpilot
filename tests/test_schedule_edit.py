import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from app.routers import publish


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user = SimpleNamespace(active_workspace_id=str(uuid4()), id=str(uuid4()))
        now = datetime.now(timezone.utc)
        self.edit = publish.ScheduleEdit(account_id=uuid4(), revision=now, scheduled_at=now+timedelta(days=2))
        self.job = uuid4()
        self.conn = MagicMock()
        self.conn.fetchrow = AsyncMock(return_value=dict(platform='instagram', publication_type='story',
            response='{"social_account_id":"old"}', media_id='image', media_type='image', media_url_snapshot='url'))
        self.conn.execute = AsyncMock()
        pool = MagicMock()
        pool.acquire.return_value.__aenter__.return_value = self.conn
        self.enterContext(patch.object(publish, 'get_pool', return_value=pool))
        self.account = self.enterContext(patch.object(publish, 'fetch_accessible_account',
            AsyncMock(return_value=dict(provider='buffer', metadata={'service':'linkedinpage'}))))

    async def test_switch_network_and_time(self):
        await publish.edit_schedule(self.job, self.edit, self.user)
        self.account.assert_awaited_once_with(self.conn, str(self.edit.account_id),
                                             self.user.active_workspace_id, active_only=True)
        sql, job, workspace, date, platform, kind, payload = self.conn.execute.await_args_list[0].args
        self.assertIn('UPDATE public.post_publications', sql)
        self.assertNotIn('post_text_snapshot', sql)
        self.assertEqual((job, workspace, date, platform, kind),
                         (self.job, self.user.active_workspace_id, self.edit.scheduled_at, 'linkedin', 'standard'))
        self.assertEqual(json.loads(payload)['social_account_id'], str(self.edit.account_id))

    async def test_stale_or_already_claimed(self):
        self.conn.fetchrow.return_value = None
        with self.assertRaises(HTTPException) as error:
            await publish.edit_schedule(self.job, self.edit, self.user)
        self.assertEqual(error.exception.status_code, 409)
        self.conn.execute.assert_not_awaited()

    async def test_inaccessible_account(self):
        self.account.return_value = None
        with self.assertRaises(HTTPException):
            await publish.edit_schedule(self.job, self.edit, self.user)
        self.conn.execute.assert_not_awaited()

    async def test_incompatible_media(self):
        self.account.return_value = dict(provider='youtube', metadata={})
        with self.assertRaisesRegex(HTTPException, 'vidéo'):
            await publish.edit_schedule(self.job, self.edit, self.user)
        self.conn.execute.assert_not_awaited()
