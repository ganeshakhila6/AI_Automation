import unittest

import backend.main as main


class ApplicationPortalStateTests(unittest.TestCase):
    def test_detects_visible_portal_outage_notices(self):
        self.assertTrue(
            main._portal_reports_outage(
                "RingTrunk is temporarily down. We'll be back soon."
            )
        )
        self.assertTrue(
            main._portal_reports_outage(
                "This careers site is under maintenance."
            )
        )
        self.assertFalse(
            main._portal_reports_outage(
                "Apply for AI Engineer. Applications are open."
            )
        )

    def test_failed_playwright_errors_always_have_visible_diagnostics(self):
        details = main._application_failure_detail(RuntimeError())

        self.assertIn("RuntimeError", details)
        self.assertIn("did not include an error message", details)
