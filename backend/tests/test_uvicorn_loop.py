import asyncio
import sys
import unittest

from playwright.async_api import async_playwright
from uvicorn.config import Config

from backend.uvicorn_loop import supports_playwright_subprocesses


class UvicornPlaywrightLoopTests(unittest.TestCase):
    def test_reload_loop_can_start_playwright_subprocess(self):
        config = Config(
            "backend.main:app",
            loop="backend.uvicorn_loop:playwright_loop_factory",
            reload=True,
        )
        loop_factory = config.get_loop_factory()
        loop = loop_factory()
        try:
            if sys.platform == "win32":
                self.assertIsInstance(loop, asyncio.ProactorEventLoop)
            self.assertTrue(supports_playwright_subprocesses(loop))

            async def start_playwright():
                async with async_playwright() as playwright:
                    return playwright.chromium is not None

            self.assertTrue(loop.run_until_complete(start_playwright()))
        finally:
            loop.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows selector compatibility check")
    def test_selector_loop_is_not_reported_as_playwright_ready(self):
        loop = asyncio.SelectorEventLoop()
        try:
            self.assertFalse(supports_playwright_subprocesses(loop))
        finally:
            loop.close()
