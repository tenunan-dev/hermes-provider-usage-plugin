"""Offline coverage of provider metadata, partial payloads, and safe errors."""
import json
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import plugin_api as pb


FIELDS = ("plan", "renewal_at", "next_reset_at", "weekly_reset_at")
DATE = "2026-09-14T00:00:00Z"
EPOCH = 1789344000
FIXTURE_VALUE = "fixture-value-for-tests-only"
AUTH = json.dumps({
    "apiKey": FIXTURE_VALUE,
    "tokens": {"access_token": FIXTURE_VALUE},
    "claudeAiOauth": {"accessToken": FIXTURE_VALUE, "subscriptionType": "max"},
})


class MetadataTests(unittest.TestCase):
    def setUp(self):
        pb._cache.clear()
        for mocker in (
            patch.object(pb, "_key", return_value=FIXTURE_VALUE),
            patch.object(pb.Path, "read_text", return_value=AUTH),
            patch.object(pb, "_auth_json", return_value={"providers": {"nous": {"access_token": FIXTURE_VALUE}}}),
        ):
            mocker.start()
            self.addCleanup(mocker.stop)

    def adapter(self, provider, payload):
        with patch.object(pb, "_cached", return_value=payload):
            result = pb.ADAPTERS[provider]()
        encoded = json.dumps(result, allow_nan=False)
        self.assertNotIn(FIXTURE_VALUE, encoded)
        self.assertTrue(all(field in result for field in FIELDS))
        return result

    def test_dates(self):
        for value in (DATE, "2026-09-14T08:00:00+08:00", "2026-09-14T00:00:00",
                      EPOCH, EPOCH * 1000, str(EPOCH), datetime(2026, 9, 14, tzinfo=timezone.utc)):
            with self.subTest(value=value):
                self.assertEqual(pb._iso_date(value), DATE)
        self.assertEqual(pb._iso_date(date(2026, 9, 14)), "2026-09-14")
        self.assertEqual(pb._iso_date("2026-09-14"), "2026-09-14")
        for value in (None, True, [], {}, "", "no date", "2026-02-30", float("nan"), float("inf"), 1e100):
            with self.subTest(value=value):
                self.assertIsNone(pb._iso_date(value))

    def test_provider_windows(self):
        fixtures = {
            "codex": {"plan_type": "pro", "rate_limit": {
                "primary_window": {"used_percent": 12, "reset_at": EPOCH},
                "secondary_window": {"used_percent": 95, "reset_at": EPOCH * 1000}}},
            "claude": {"plan": "max", "five_hour": {"utilization": 12, "resets_at": DATE},
                       "seven_day": {"utilization": 95, "resets_at": DATE}},
            "opencode": {"plan": {"name": "Go", "apiKey": FIXTURE_VALUE}, "usage": {
                "rolling": {"percent": 12, "resetsAt": DATE},
                "weekly": {"percent": 95, "resetsAt": DATE}}},
            "commandcode": {"plan": "Pro", "credits": {"monthlyCredits": 20}, "windowLimits": {
                "fiveHour": {"used": 12, "cap": 100, "resetAt": EPOCH * 1000},
                "weekly": {"used": 95, "cap": 100, "resetAt": EPOCH * 1000}}},
        }
        for provider, payload in fixtures.items():
            with self.subTest(provider=provider):
                result = self.adapter(provider, payload)
                self.assertTrue(result["ok"])
                self.assertEqual(result["next_reset_at"], DATE)
                self.assertEqual(result["weekly_reset_at"], DATE)
                self.assertEqual(result["primary_usage_percent"], 12)
                self.assertEqual(result["weekly_usage_percent"], 95)
                self.assertIsNotNone(result["plan"])
                self.assertTrue(result["detail"])

    def test_renewal_and_no_reset_providers(self):
        result = self.adapter("nous", {"paid_service_access": {"total_usable_credits": 42},
            "subscription": {"plan": "Hermes", "current_period_end": "2026-09-14", "token": FIXTURE_VALUE}})
        self.assertEqual(result["plan"], "Hermes")
        self.assertEqual(result["renewal_at"], "2026-09-14")
        self.assertIsNone(result["next_reset_at"])
        for provider, payload in (
            ("deepseek", {"balance_infos": [{"total_balance": "42", "currency": "USD"}]}),
            ("openrouter", {"data": {"limit": 50, "usage": 8}}),
        ):
            result = self.adapter(provider, payload)
            self.assertEqual(result["value"], 42)
            self.assertTrue(all(result[field] is None for field in FIELDS))

    def test_missing_and_malformed_payloads(self):
        for provider in pb.ORDER:
            for payload in (None, [], {}, {"error": FIXTURE_VALUE}, {
                "rate_limit": {"primary_window": [], "secondary_window": "bad"},
                "five_hour": {"utilization": "nan", "resets_at": []}, "seven_day": [],
                "usage": {"rolling": {"percent": float("inf"), "resetsAt": FIXTURE_VALUE}, "weekly": True},
                "credits": {"monthlyCredits": "nan"}, "windowLimits": {"fiveHour": {"used": 1, "cap": 0}},
                "paid_service_access": [], "subscription": [], "balance_infos": [], "data": [],
            }):
                with self.subTest(provider=provider, payload=payload):
                    result = self.adapter(provider, payload)
                    self.assertTrue(all(result[field] is None for field in FIELDS))

    def test_partial_windows_and_active_limit(self):
        result = self.adapter("claude", {"seven_day": {"utilization": 0.5, "resets_at": DATE}})
        self.assertIsNone(result["value"])
        self.assertEqual(result["weekly_usage_percent"], 0.5)
        self.assertEqual(result["weekly_reset_at"], DATE)
        result = self.adapter("opencode", {"usage": {
            "weekly": {"percent": 10, "resetsAt": DATE}, "monthly": {"status": "rate-limited"}}})
        self.assertTrue(result["limit_reached"])
        self.assertIsNone(result["next_reset_at"])
        self.assertEqual(result["weekly_reset_at"], DATE)

    def test_claude_plan_from_credentials(self):
        with patch.object(pb, "_key", return_value=None):
            self.assertEqual(self.adapter("claude", {"five_hour": None})["plan"], "max")

    def test_relative_reset_does_not_drift_with_cache(self):
        pb._cache["codex"] = (EPOCH - 60, {})
        payload = {"rate_limit": {"primary_window": {"reset_after_seconds": 60}}}
        with patch.object(pb.time, "time", return_value=EPOCH + 30):
            self.assertEqual(self.adapter("codex", payload)["next_reset_at"], DATE)

    def test_errors_never_echo_payloads(self):
        def fail():
            raise RuntimeError(FIXTURE_VALUE)
        result = pb._cached("failure", fail)
        self.assertNotIn(FIXTURE_VALUE, json.dumps(result))
        with patch.dict(pb.ADAPTERS, {"codex": fail}), patch.object(pb, "_cached", return_value={}):
            self.assertNotIn(FIXTURE_VALUE, json.dumps(pb.summary()))


if __name__ == "__main__":
    unittest.main()
