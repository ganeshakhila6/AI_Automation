import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import backend.main as main


class BrowserSessionCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_released_session_cleanup_is_tracked_and_closes_resources(self):
        application_id = "cleanup-test"
        playwright = SimpleNamespace(stop=AsyncMock())
        browser = SimpleNamespace(
            is_connected=Mock(return_value=True),
            close=AsyncMock(),
        )
        page = SimpleNamespace(
            is_closed=Mock(return_value=False),
            close=AsyncMock(),
        )
        existing_tasks = set(main.browser_cleanup_tasks)
        main.browser_sessions[application_id] = (playwright, browser, page)

        main._release_browser_session(application_id)

        self.assertNotIn(application_id, main.browser_sessions)
        tasks = tuple(main.browser_cleanup_tasks - existing_tasks)
        self.assertEqual(len(tasks), 1)
        await asyncio.gather(*tasks)

        page.close.assert_awaited_once()
        browser.close.assert_awaited_once()
        playwright.stop.assert_awaited_once()
