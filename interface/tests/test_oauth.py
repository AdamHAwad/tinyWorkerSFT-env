import time
import unittest

import httpx

from tests.fakes import CLIENT, TOKEN
from workbench.common import Problem
from workbench.oauth import Consent


class ConsentTest(unittest.IsolatedAsyncioTestCase):
    def attempt(self):
        consent = Consent("http://127.0.0.1:8192/", {"tasks": "read"}, **CLIENT["installed"])
        consent.start(consent.ticket)
        return consent

    async def test_callback_must_match_browser_state_and_deadline(self):
        calls = []

        def reject(request):
            calls.append(request)
            return httpx.Response(403)

        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            c = self.attempt()
            for state, cookie in ((c.state, ""), ("wrong", c.binding), (c.state, "wrong")):
                with self.assertRaises(Problem):
                    await c.exchange(client, state, cookie, "fake")
            c.expires = time.monotonic() - 10
            with self.assertRaises(Problem):
                await c.exchange(client, c.state, c.binding, "fake")
            self.assertFalse(calls)

    async def test_partial_grant_token_error_and_redirect_are_rejected(self):
        for status in (200, 303, 400):
            c = self.attempt()
            calls = []

            def reply(request, reply_status=status, calls=calls):
                calls.append(request)
                return httpx.Response(
                    reply_status,
                    headers={"Location": "https://example.invalid"},
                    json={
                        "scope": "unrelated",
                        "access_token": TOKEN,
                        "expires_in": 3600,
                        "token_type": "Bearer",
                        "refresh_token": "never-retain",
                    },
                )

            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                for _ in range(2):
                    with self.assertRaises(Problem) as err:
                        await c.exchange(client, c.state, c.binding, "fake")
                    self.assertNotIn(TOKEN, str(err.exception))
                self.assertEqual(len(calls), 1)
                self.assertNotIn("never-retain", repr(c))
