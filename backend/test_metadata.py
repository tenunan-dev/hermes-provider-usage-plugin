"""Offline coverage of provider metadata, partial payloads, and safe errors."""
import email.message
import json
import pathlib
import unittest
import urllib.error
from datetime import date, datetime, timezone
from types import SimpleNamespace
from urllib.error import URLError as Urlerror
from unittest.mock import patch

import plugin_api as pb


FIELDS = ("plan", "renewal_at", "next_reset_at", "weekly_reset_at", "monthly_reset_at")
PERCENT_FIELDS = ("primary_usage_percent", "weekly_usage_percent", "monthly_usage_percent")
DATE = "2026-09-14T00:00:00Z"
EPOCH = 1789344000
FIXTURE_VALUE = "fixture-value-for-tests-only"
# Captured before any test patch runs: the suite mocks Path.read_text globally, so a
# test that needs real file reading must use this reference, not the attribute.
_REAL_READ_TEXT = pathlib.Path.read_text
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
            # Hermetic: never let a test read the developer's real login keychain.
            patch.object(pb.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="")),
        ):
            mocker.start()
            self.addCleanup(mocker.stop)

    def adapter(self, provider, payload):
        # Claude wraps the payload with its credential-derived plan; OpenCode wraps it
        # with the credential outcome, because both resolve credentials inside the
        # cached step rather than being handed a bare provider payload.
        if provider == "claude":
            cached = {"ok": True, "plan": payload.get("plan") if isinstance(payload, dict) else None,
                      "data": payload}
        elif provider == "opencode":
            cached = {"ok": True, "payload": payload}
        else:
            cached = payload
        with patch.object(pb, "_cached", return_value=cached):
            result = pb.ADAPTERS[provider]()
        encoded = json.dumps(result, allow_nan=False)
        self.assertNotIn(FIXTURE_VALUE, encoded)
        self.assertTrue(all(field in result for field in FIELDS))
        return result

    def test_future_dating(self):
        """`_future` must survive every shape `_iso_date` can hand it, including the
        date-only form that would otherwise compare naive against aware."""
        clock = datetime(2026, 9, 15, tzinfo=timezone.utc)
        with patch.object(pb, "_now", return_value=clock):
            for value, expected in ((DATE, False), ("2026-10-01", True), ("2026-10-01T00:00:00Z", True),
                                    ("2026-09-01", False), ("2026-09-15T00:00:01", True),
                                    ("2026-09-15T00:00:00", False),  # equal to now is not ahead of it
                                    ("2026-09-14T23:59:59+08:00", False),
                                    (None, False), ("", False), (True, False), ("junk", False),
                                    (12345, False), ([], False)):
                with self.subTest(value=value):
                    self.assertIs(pb._future(value), expected)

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
                "weekly": {"percent": 95, "resetsAt": DATE},
                "monthly": {"percent": 40, "resetsAt": DATE}}},
            "commandcode": {"credits": {"plan": "Pro", "credits": {"monthlyCredits": 20}, "windowLimits": {
                "fiveHour": {"used": 12, "cap": 100, "resetAt": EPOCH * 1000},
                "weekly": {"used": 95, "cap": 100, "resetAt": EPOCH * 1000}}},
                # The credits payload's "plan" above is not read: the subscriptions
                # route's planId is the plan's only source (verified live).
                "subscription": {"data": {"planId": "individual-goat", "currentPeriodEnd": DATE}}},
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
        # Only OpenCode publishes a monthly window here; the rest must not invent one.
        monthly = self.adapter("opencode", fixtures["opencode"])
        self.assertEqual(monthly["monthly_usage_percent"], 40)
        self.assertEqual(monthly["monthly_reset_at"], DATE)
        for provider, payload in (("opencode", fixtures["opencode"]),
                                  # CommandCode derives its monthly gauge from the
                                  # billing period when the period end is live.
                                  ("commandcode", fixtures["commandcode"])):
            result = self.adapter(provider, payload)
            self.assertEqual(result["monthly_reset_at"], DATE)
        # Fixtures without a live billing period must not invent one.
        for provider in ("codex", "claude"):
            with self.subTest(provider=provider):
                result = self.adapter(provider, fixtures[provider])
                self.assertIsNone(result["monthly_usage_percent"])
                self.assertIsNone(result["monthly_reset_at"])

    def test_renewal_and_no_reset_providers(self):
        result = self.adapter("nous", {"paid_service_access": {"total_usable_credits": 42},
            "subscription": {"plan": "Hermes", "current_period_end": "2026-09-14", "token": FIXTURE_VALUE}})
        self.assertEqual(result["plan"], "Hermes")
        self.assertEqual(result["renewal_at"], "2026-09-14")
        self.assertIsNone(result["next_reset_at"])
        for provider, payload in (
            ("deepseek", {"balance_infos": [{"total_balance": "42", "currency": "USD"}]}),
        ):
            result = self.adapter(provider, payload)
            self.assertEqual(result["value"], 42)
            self.assertTrue(all(result[field] is None for field in FIELDS))
            self.assertTrue(all(result[field] is None for field in PERCENT_FIELDS))

    def test_openrouter_credits_are_the_remaining_wallet_balance(self):
        credits = {"data": {"total_credits": 10, "total_usage": 10.17}}
        key = {"data": {"usage": 10.17, "limit": None, "usage_daily": 0,
                         "usage_weekly": 0, "usage_monthly": 0}}
        with patch.object(pb, "_cached", return_value={
            "credits": {"ok": True, "data": credits}, "key": {"ok": True, "data": key},
        }):
            result = pb.openrouter()
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["value"], -0.17)
        self.assertIn("used $10.17", result["detail"])
        self.assertIn("key 24h $0.00 · 7d $0.00 · 30d $0.00", result["detail"])

        topped_up = {"data": {"total_credits": 25, "total_usage": 10.17}}
        with patch.object(pb, "_cached", return_value={
            "credits": {"ok": True, "data": topped_up}, "key": {"ok": True, "data": key},
        }):
            result = pb.openrouter()
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["value"], 14.83)

    def test_openrouter_keeps_key_spend_when_credits_are_unavailable(self):
        key = {"data": {"usage": 10.17, "limit": 20}}
        with patch.object(pb, "_get", side_effect=[Urlerror("offline"), key]) as get:
            result = pb.openrouter()
        self.assertEqual(get.call_count, 2)
        self.assertTrue(result["ok"])
        self.assertIsNone(result["value"])
        self.assertIn("credit unavailable - key spend $10.17", result["detail"])

    def test_openrouter_credit_failure_cannot_claim_an_unlimited_wallet(self):
        key = {"data": {"usage": 10.17, "limit": None}}
        with patch.object(pb, "_get", side_effect=[urllib.error.HTTPError(
                "https://openrouter.ai/api/v1/credits", 403, "Forbidden", {}, None), key]):
            result = pb.openrouter()
        self.assertTrue(result["ok"])
        self.assertIsNone(result["value"])
        self.assertFalse(result["unlimited"])
        self.assertIn("credit unavailable", result["detail"])

    def test_openrouter_key_limit_can_block_a_funded_wallet(self):
        credits = {"data": {"total_credits": 100, "total_usage": 10}}
        key = {"data": {"usage": 5, "limit": 5, "limit_remaining": 0}}
        with patch.object(pb, "_cached", return_value={
            "credits": {"ok": True, "data": credits}, "key": {"ok": True, "data": key},
        }):
            result = pb.openrouter()
        self.assertTrue(result["ok"])
        self.assertEqual(result["value"], 90)
        self.assertTrue(result["limit_reached"])
        self.assertIn("key limit $5.00, $0.00 left", result["detail"])

    def test_zai_coding_plan_and_payg_states(self):
        plan = {"code": 200, "success": True, "data": {"limits": [
            {"type": "TOKENS_LIMIT", "unit": 3, "percentage": 12,
             "nextResetTime": EPOCH * 1000},
            {"type": "TOKENS_LIMIT", "unit": 6, "percentage": 95,
             "nextResetTime": EPOCH * 1000},
        ]}}
        with patch.object(pb, "_get", return_value=plan), patch.object(pb, "_post") as post:
            result = pb.ADAPTERS["zai"]()
        post.assert_not_called()
        self.assertEqual(result["plan"], "GLM Coding Plan")
        self.assertEqual(result["primary_usage_percent"], 12)
        self.assertEqual(result["weekly_usage_percent"], 95)
        self.assertEqual(result["next_reset_at"], DATE)
        self.assertEqual(result["weekly_reset_at"], DATE)

        no_plan = {"code": 500, "success": False, "msg": "当前用户不存在coding plan"}
        with patch.object(pb, "_get", return_value=no_plan), \
             patch.object(pb, "_post", return_value={"id": "safe-fixture"}):
            pb._cache.clear()
            result = pb.ADAPTERS["zai"]()
        self.assertTrue(result["ok"])
        self.assertEqual(result["plan"], pb.ZAI_NO_PLAN)
        self.assertIsNone(result["value"])
        self.assertIn("PAYG", result["detail"])

        with patch.object(pb, "_get", return_value=no_plan), \
             patch.object(pb, "_post", return_value={"error": {"code": 1113,
                                                                "message": "insufficient balance"}}):
            pb._cache.clear()
            result = pb.ADAPTERS["zai"]()
        self.assertTrue(result["ok"])
        self.assertEqual(result["value"], 0.0)
        self.assertEqual(result["plan"], pb.ZAI_NO_PLAN)
        self.assertIn("balance empty", result["detail"])

        for reply in ({}, {"code": 1301, "success": False}):
            with self.subTest(reply=reply), patch.object(pb, "_get", return_value=no_plan), \
                 patch.object(pb, "_post", return_value=reply):
                pb._cache.clear()
                result = pb.ADAPTERS["zai"]()
            self.assertFalse(result["ok"])
            self.assertIsNone(result["value"])
            # Unreadable account: no plan claim either way.
            self.assertIsNone(result["plan"])
            self.assertEqual(result["error"], "provider data unavailable")

        with patch.object(pb, "_get", return_value=no_plan), \
             patch.object(pb, "_post", return_value={"choices": [{"message": {"content": "hi"}}]}):
            pb._cache.clear()
            result = pb.ADAPTERS["zai"]()
        self.assertTrue(result["ok"])
        self.assertIn("Funded (PAYG)", result["detail"])
        self.assertEqual(result["plan"], pb.ZAI_NO_PLAN)

    def test_zai_credit_limit_windows(self):
        """Z.ai renamed the plan windows' type to CREDIT_LIMIT; the live payload must
        still publish both windows, and a payload carrying neither type is unavailable."""
        live = {"code": 200, "msg": "Operation successful", "success": True,
                "data": {"level": "lite", "limits": [
                    {"type": "CREDIT_LIMIT", "unit": 3, "number": 5, "usage": 2000,
                     "currentValue": 24, "remaining": 1975, "percentage": 1,
                     "nextResetTime": 1790440922711},
                    {"type": "CREDIT_LIMIT", "unit": 6, "number": 1, "usage": 10000,
                     "currentValue": 24, "remaining": 9975, "percentage": 1,
                     "nextResetTime": 1791026883984}]}}
        with patch.object(pb, "_get", return_value=live), patch.object(pb, "_post") as post:
            result = pb.ADAPTERS["zai"]()
        post.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertIsNone(result["value"])
        self.assertEqual(result["kind"], "balance")
        self.assertEqual(result["plan"], "GLM Coding Plan")
        self.assertEqual(result["primary_usage_percent"], 1.0)
        self.assertEqual(result["weekly_usage_percent"], 1.0)
        self.assertEqual(result["next_reset_at"], "2026-09-26T16:42:02.711000Z")
        self.assertEqual(result["weekly_reset_at"], "2026-10-03T11:28:03.984000Z")

        unrelated = {"code": 200, "success": True, "data": {"limits": [
            {"type": "CONCURRENCY_LIMIT", "unit": 3, "percentage": 12}]}}
        with patch.object(pb, "_get", return_value=unrelated):
            pb._cache.clear()
            result = pb.ADAPTERS["zai"]()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "provider data unavailable")

    def test_zai_conflicting_window_types_publish_no_number(self):
        """One unit reported under both accepted types is ambiguous: that window is published as
        absent instead of letting list order decide which percentage the card shows."""
        both = {"code": 200, "success": True, "data": {"limits": [
            {"type": "TOKENS_LIMIT", "unit": 3, "percentage": 40, "nextResetTime": 1790440922711},
            {"type": "CREDIT_LIMIT", "unit": 3, "percentage": 1, "nextResetTime": 1790440922711},
            {"type": "CREDIT_LIMIT", "unit": 6, "percentage": 3, "nextResetTime": 1791026883984}]}}
        with patch.object(pb, "_get", return_value=both):
            pb._cache.clear()
            result = pb.ADAPTERS["zai"]()
        self.assertTrue(result["ok"])
        self.assertIsNone(result["primary_usage_percent"])
        self.assertIsNone(result["next_reset_at"])
        self.assertEqual(result["weekly_usage_percent"], 3.0)

        only_conflict = {"code": 200, "success": True, "data": {"limits": [
            {"type": "TOKENS_LIMIT", "unit": 3, "percentage": 40, "nextResetTime": 1790440922711},
            {"type": "CREDIT_LIMIT", "unit": 3, "percentage": 1, "nextResetTime": 1790440922711}]}}
        with patch.object(pb, "_get", return_value=only_conflict):
            pb._cache.clear()
            result = pb.ADAPTERS["zai"]()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "provider data unavailable")

    def test_refresh_preserves_the_payg_probe_cache(self):
        no_plan = {"code": 500, "success": False, "msg": "当前用户不存在coding plan"}
        calls = 0

        def post(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            return {"choices": [{"message": {"content": "hi"}}]}

        # Limit the summary to Z.ai so this verifies the refresh path without
        # exercising unrelated adapters.
        with patch.object(pb, "ORDER", ["zai"]), \
             patch.object(pb, "_get", return_value=no_plan), \
             patch.object(pb, "_post", side_effect=post):
            pb.summary()
            self.assertEqual(calls, 1)
            probe = pb._cache["zai:probe"]
            for _ in range(2):
                pb.refresh()
                self.assertEqual(calls, 1)
                self.assertEqual(pb._cache["zai:probe"], probe)

    def test_monthly_cycle_sources(self):
        """Monthly gauges come from what each provider publishes — never invented."""
        # Nous: credits granted for the period versus what is left of them.
        result = self.adapter("nous", {"paid_service_access": {"total_usable_credits": 1},
            "subscription": {"plan": "Hermes", "monthly_credits": 100, "credits_remaining": 25,
                             "current_period_end": DATE}})
        self.assertEqual(result["monthly_usage_percent"], 75.0)
        self.assertEqual(result["monthly_reset_at"], DATE)
        self.assertEqual(result["renewal_at"], DATE)
        # Rollover can leave more credits than the grant: never report negative use.
        result = self.adapter("nous", {"paid_service_access": {"total_usable_credits": 1},
            "subscription": {"monthly_credits": 100, "credits_remaining": 140}})
        self.assertEqual(result["monthly_usage_percent"], 0.0)
        # A free plan grants no monthly credits, so it has no monthly gauge — but the
        # published period end is still a real date and is reported.
        result = self.adapter("nous", {"paid_service_access": {"total_usable_credits": 0},
            "subscription": {"plan": "Free", "monthly_credits": 0, "credits_remaining": 0,
                             "current_period_end": DATE}})
        self.assertIsNone(result["monthly_usage_percent"])
        self.assertEqual(result["monthly_reset_at"], DATE)
        self.assertEqual(result["renewal_at"], DATE)

    def test_commandcode_monthly_gauge_is_derived_and_guarded(self):
        """CommandCode publishes no monthly cap: the period grant is remaining plus
        consumed for that period. Every guard is pinned, because a silently missing
        gauge is this design's failure mode."""
        PERIOD_END = "2026-10-01T00:00:00Z"
        CLOCK = "2026-09-15T00:00:00Z"
        balance = {"credits": {"monthlyCredits": 0.2}, "windowLimits": {"fiveHour": {"used": 0, "cap": 14}}}
        period = {"data": {"currentPeriodEnd": PERIOD_END, "status": "active"}}
        usage = {"periodBasis": "billing-period", "totalMonthlyCredits": 69.8}

        def bundle(**overrides):
            parts = {"credits": balance, "subscription": period, "usage": usage}
            parts.update(overrides)
            return parts

        def adapter(parts, now=CLOCK):
            with patch.object(pb, "_cached", return_value=parts), \
                 patch.object(pb, "_now", return_value=datetime.fromisoformat(now.replace("Z", "+00:00"))):
                return pb.ADAPTERS["commandcode"]()

        result = adapter(bundle())
        self.assertEqual(result["monthly_usage_percent"], 99.7)
        self.assertEqual(result["monthly_reset_at"], PERIOD_END)
        self.assertEqual(result["renewal_at"], PERIOD_END)
        self.assertFalse(result["limit_reached"])
        self.assertNotIn(FIXTURE_VALUE, json.dumps(result))
        # The basis match tolerates case and padding rather than silently dropping out.
        tolerant = adapter(bundle(usage={"periodBasis": " Billing-Period ", "totalMonthlyCredits": 69.8}))
        self.assertEqual(tolerant["monthly_usage_percent"], 99.7)
        for label, parts in {
            "no subscription": bundle(subscription={"ok": False}),
            "malformed period end": bundle(subscription={"data": {"currentPeriodEnd": "not-a-date"}}),
            "period already ended": bundle(subscription={"data": {"currentPeriodEnd": "2026-09-01T00:00:00Z"}}),
            "non-billing period": bundle(usage={"periodBasis": "lifetime", "totalMonthlyCredits": 69.8}),
            "consumption missing": bundle(usage={"periodBasis": "billing-period"}),
            "usage route failed": bundle(usage=[]),
        }.items():
            with self.subTest(case=label):
                self.assertIsNone(adapter(parts)["monthly_usage_percent"])
        # A published period end survives even when no gauge can be derived — but a date
        # that is not a date is not a date, and must not be published as one.
        self.assertEqual(adapter(bundle(usage=[]))["monthly_reset_at"], PERIOD_END)
        self.assertIsNone(adapter(bundle(subscription={"data": {"currentPeriodEnd": "not-a-date"}}))["monthly_reset_at"])
        # An over-consumed period (negative remaining) must not publish above 100.
        over = adapter(bundle(credits={"credits": {"monthlyCredits": -5}, "windowLimits": {}}))
        self.assertEqual(over["monthly_usage_percent"], 100.0)
        # The extra routes failing must not disturb the balance row.
        broken = adapter(bundle(subscription={"ok": False}, usage=[]))
        self.assertTrue(broken["ok"])
        self.assertEqual(broken["value"], 0.2)
        self.assertIsNone(broken["monthly_reset_at"])

    def test_commandcode_samples_its_routes_together(self):
        """The monthly gauge mixes numbers from two routes, so they must arrive from a
        single cache entry: separate TTLs could pair a fresh grant with last period's
        consumption across a rollover."""
        keys = []

        def fake_cached(key, fn):
            keys.append(key)
            return {}

        with patch.object(pb, "_cached", side_effect=fake_cached):
            pb.ADAPTERS["commandcode"]()
        self.assertEqual(keys, ["commandcode"])

    def test_commandcode_route_failures_are_local(self):
        """An unreachable decoration route must not cost the balance row, and its
        failure text must never travel to the client."""
        def fake_get(url, headers, timeout=10):
            if url.endswith("billing/credits"):
                return {"credits": {"monthlyCredits": 1, "purchasedCredits": 0, "freeCredits": 0}}
            raise Urlerror("boom-fixture")

        with patch.object(pb, "_get", side_effect=fake_get):
            result = pb.ADAPTERS["commandcode"]()
        self.assertTrue(result["ok"])
        self.assertEqual(result["value"], 1)
        self.assertIsNone(result["monthly_usage_percent"])
        self.assertIsNone(result["monthly_reset_at"])
        self.assertNotIn("boom-fixture", json.dumps(result))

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
                    self.assertTrue(all(result[field] is None for field in PERCENT_FIELDS))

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
        # A status with no reported percent invents no gauge and no reset.
        self.assertIsNone(result["monthly_usage_percent"])
        self.assertIsNone(result["monthly_reset_at"])

    def test_configured_limits_are_not_a_rate_limit(self):
        """`windowLimits.limited` reports that the account HAS limits, not that they
        were hit — a healthy CommandCode account must not render as rate limited."""
        cases = {
            "configured, exceeded false": (
                {"limited": True, "fiveHour": {"used": 0, "cap": 14, "exceeded": False},
                 "weekly": {"used": 0.02, "cap": 35, "exceeded": False}}, False),
            "configured, no exceeded keys": (
                {"limited": True, "fiveHour": {"used": 0, "cap": 14},
                 "weekly": {"used": 0.02, "cap": 35}}, False),
            "limited, five-hour fully spent": (
                {"limited": True, "fiveHour": {"used": 14, "cap": 14}}, True),
            "weekly exceeded": (
                {"weekly": {"used": 35, "cap": 35, "exceeded": True}}, True),
            "top-level exceeded": (
                {"exceeded": True, "fiveHour": {"used": 0, "cap": 14}}, True),
            "five-hour exceeded, limited absent": (
                {"fiveHour": {"used": 1, "cap": 14, "exceeded": True}}, True),
            "truthy but not True": (
                {"limited": True, "weekly": {"used": 0.02, "cap": 35, "exceeded": 1}}, False),
        }
        for name, (windows, expected) in cases.items():
            with self.subTest(case=name):
                payload = {"credits": {"credits": {"monthlyCredits": 1}, "windowLimits": windows}}
                self.assertIs(self.adapter("commandcode", payload)["limit_reached"], expected)

    def test_detail_text_stays_readable(self):
        """Detail strings must not leak floats-as-None into the card."""
        live = {"credits": {"credits": {"monthlyCredits": 20}, "windowLimits": {
            "limited": True, "fiveHour": {"used": 0.069031, "cap": 14},
            "weekly": {"used": 0.0245, "cap": 35}}}}
        self.assertEqual(self.adapter("commandcode", live)["detail"],
                         "5h 0.07/14 credits, weekly cap 35 credits")
        empty = {"credits": {"credits": {"monthlyCredits": 20}, "windowLimits": {}}}
        self.assertEqual(self.adapter("commandcode", empty)["detail"],
                         "5h ?/? credits, weekly cap ? credits")
        self.assertEqual(self.adapter("deepseek", {"balance_infos": [{"total_balance": "42"}]})["detail"],
                         "avail ?, pending ?")

    def test_claude_plan_from_credentials(self):
        # The plan travels with the cached sample, which is where credentials are read.
        result = self.adapter("claude", {"ok": True, "plan": "max", "data": {"five_hour": None}})
        self.assertEqual(result["plan"], "max")
        self.assertIsNone(result["weekly_usage_percent"])

    def test_claude_credentials_prefer_the_freshest_source(self):
        """Claude Code's keychain copy and its credentials file disagree; the live one
        wins, so a stale file cannot report a working account as expired."""
        def keychain(expires):
            return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"claudeAiOauth": {
                "accessToken": "keychain-token", "expiresAt": expires, "subscriptionType": "max"}}))

        def file(expires, subscription="pro"):
            return json.dumps({"claudeAiOauth": {
                "accessToken": "file-token", "expiresAt": expires, "subscriptionType": subscription}})

        with patch.object(pb.subprocess, "run", return_value=keychain(2_000_000_000_000)), \
             patch.object(pb.Path, "read_text", return_value=file(1_000_000_000_000)):
            self.assertEqual(pb._claude_credentials(), ("keychain-token", 2_000_000_000_000.0, "max"))
        with patch.object(pb.subprocess, "run", return_value=keychain(1_000_000_000_000)), \
             patch.object(pb.Path, "read_text", return_value=file(3_000_000_000_000)):
            self.assertEqual(pb._claude_credentials(), ("file-token", 3_000_000_000_000.0, "pro"))
        # Keychain present, file unreadable: the keychain copy still stands.
        with patch.object(pb.subprocess, "run", return_value=keychain(2_000_000_000_000)), \
             patch.object(pb.Path, "read_text", side_effect=OSError):
            self.assertEqual(pb._claude_credentials(), ("keychain-token", 2_000_000_000_000.0, "max"))
        # No keychain entry and an unreadable file: nothing, not a crash.
        with patch.object(pb.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="")), \
             patch.object(pb.Path, "read_text", side_effect=OSError):
            self.assertEqual(pb._claude_credentials(), (None, None, None))
        # A keychain blob that is not JSON is ignored, not raised.
        with patch.object(pb.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr="", stdout="not json")), \
             patch.object(pb.Path, "read_text", side_effect=OSError):
            self.assertEqual(pb._claude_credentials(), (None, None, None))

    def test_claude_rejected_token_reads_as_expired(self):
        """An expired or revoked token (401) gets actionable copy; every other transport
        failure keeps its own reason. Exercises the real sample step, not a mock."""
        def http(code, reason):
            return urllib.error.HTTPError("https://api.anthropic.com/api/oauth/usage", code, reason,
                                         email.message.Message(), None)

        with patch.object(pb, "_key", return_value=None):
            for label, raised, expected in (("401", http(401, "Unauthorized"), "token expired"),
                                            ("403", http(403, "Forbidden"), "HTTP 403"),
                                            ("429", http(429, "Too Many Requests"), "HTTP 429"),
                                            ("timeout", TimeoutError(), "timed out"),
                                            ("offline", Urlerror("no route"), "unreachable")):
                with self.subTest(case=label), patch.object(pb, "_get", side_effect=raised):
                    pb._cache.clear()
                    result = pb.ADAPTERS["claude"]()
                    self.assertIn(expected, result["error"])
                    self.assertEqual(result["plan"], "max")  # credentials still describe the plan

    def test_claude_credentials_are_cached_with_the_result(self):
        """A cache hit must not re-read the file or shell out to the keychain."""
        live = {"five_hour": {"utilization": 7}}
        with patch.object(pb, "_key", return_value=None), \
             patch.object(pb, "_get", return_value=live), \
             patch.object(pb, "_claude_credentials") as creds:
            creds.return_value = ("token-fixture", None, "max")
            pb._cache.clear()
            first, second = pb.ADAPTERS["claude"](), pb.ADAPTERS["claude"]()
        self.assertEqual(first["value"], 7)
        self.assertEqual(second["value"], 7)
        self.assertEqual(creds.call_count, 1)

    def test_only_authored_reasons_reach_the_client(self):
        """A provider payload that carries its own `error` key must not be able to speak
        through the plugin, and reasons an adapter authors must survive intact."""
        for foreign in ("OpenCode Go subscription required.", "invalid_api_key for acct_123",
                        {"nested": "dict"}, ["list"], None, 42, ""):
            with self.subTest(foreign=foreign):
                self.assertEqual(pb._safe_reason(foreign), "provider data unavailable")
        self.assertEqual(pb._safe_reason("provider request failed (HTTP 418)"),
                         "provider request failed (HTTP 418)")
        for malformed in ("provider request failed (HTTP 4180)", "provider request failed (HTTP x)",
                          "provider request failed (HTTP 418) ", "prefix provider request timed out"):
            with self.subTest(malformed=malformed):
                self.assertEqual(pb._safe_reason(malformed), "provider data unavailable")

    def test_claude_credentials_skip_the_keychain_when_the_file_is_live(self):
        """Shelling out to the keychain on every request is what would make a prompt or a
        delay possible, so a live file must answer on its own."""
        live_file = json.dumps({"claudeAiOauth": {
            "accessToken": "file-token", "expiresAt": 4_000_000_000_000, "subscriptionType": "pro"}})
        with patch.object(pb.subprocess, "run") as runner, \
             patch.object(pb.Path, "read_text", return_value=live_file):
            self.assertEqual(pb._claude_credentials(), ("file-token", 4_000_000_000_000.0, "pro"))
            runner.assert_not_called()

    def test_claude_unknown_expiry_beats_a_known_expired_token(self):
        """An absent expiry is unknown, not expired: a stale file must not win over a
        keychain token that states no expiry at all."""
        stale_file = json.dumps({"claudeAiOauth": {
            "accessToken": "file-token", "expiresAt": 1_000_000_000_000, "subscriptionType": "pro"}})
        no_expiry = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"claudeAiOauth": {
            "accessToken": "keychain-token", "subscriptionType": "max"}}))
        with patch.object(pb.subprocess, "run", return_value=no_expiry), \
             patch.object(pb.Path, "read_text", return_value=stale_file):
            self.assertEqual(pb._claude_credentials(), ("keychain-token", None, "max"))
        # Both expired: the later expiry still wins.
        later = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"claudeAiOauth": {
            "accessToken": "keychain-token", "expiresAt": 1_500_000_000_000}}))
        with patch.object(pb.subprocess, "run", return_value=later), \
             patch.object(pb.Path, "read_text", return_value=stale_file):
            self.assertEqual(pb._claude_credentials()[0], "keychain-token")

    def test_transport_failures_reach_the_client(self):
        """A 403, timeout or unreachable host must not arrive as the generic shape
        message: that collapse is why the card could never say why a provider failed."""
        for provider in pb.ORDER:
            for error in ("provider request failed (HTTP 403)", "provider request timed out",
                          "provider unreachable"):
                with self.subTest(provider=provider, error=error):
                    with patch.object(pb, "_cached", return_value={"ok": False, "error": error}):
                        result = pb.ADAPTERS[provider]()
                    self.assertFalse(result["ok"])
                    # Only an authentication failure is relabelled (see the claude test).
                    self.assertIn(error, result["error"])
                    self.assertNotEqual(result["error"], "provider data unavailable")

    def test_opencode_uses_a_refused_credential_only_as_a_last_word(self):
        """A 401/403 refuses one credential, not the account: the next configured key
        must be tried, and only when every key is refused does the 403 surface."""
        live = {"usage": {"rolling": {"percent": 10, "resetsAt": DATE},
                          "weekly": {"percent": 15, "resetsAt": DATE}}}
        calls = []

        def fetch(url, headers, timeout=10.0):
            calls.append(headers["Authorization"])
            if "dead" in headers["Authorization"]:
                raise urllib.error.HTTPError(url, 403, "Forbidden", email.message.Message(), None)
            return live

        with patch.object(pb, "_key_candidates", return_value=["dead-key", "good-key"]), \
             patch.object(pb, "_get", side_effect=fetch), \
             patch.object(pb, "_cached", side_effect=lambda key, fn, ttl=None: fn()):
            result = pb.ADAPTERS["opencode"]()
        self.assertTrue(result["ok"])
        self.assertEqual(result["primary_usage_percent"], 10)
        self.assertEqual(len(calls), 2, "the refused key must not end the attempt")
        self.assertIsNone(result["error"])

        # Every key refused: the reason survives instead of a generic failure.
        with patch.object(pb, "_key_candidates", return_value=["dead", "also-dead"]), \
             patch.object(pb, "_get", side_effect=urllib.error.HTTPError("https://opencode.ai/zen/go/v1/usage", 403, "Forbidden",
                                        email.message.Message(), None)), \
             patch.object(pb, "_cached", side_effect=lambda key, fn, ttl=None: fn()):
            result = pb.ADAPTERS["opencode"]()
        self.assertFalse(result["ok"])
        self.assertIn("HTTP 403", result["error"])

    def test_opencode_stops_at_a_non_authentication_failure(self):
        """A timeout is the endpoint's answer, not a credential's: do not spray the
        remaining keys at a host that is already failing."""
        calls = []

        def fetch(url, headers, timeout=10.0):
            calls.append(headers["Authorization"])
            raise TimeoutError()

        with patch.object(pb, "_key_candidates", return_value=["one", "two", "three"]), \
             patch.object(pb, "_get", side_effect=fetch), \
             patch.object(pb, "_cached", side_effect=lambda key, fn, ttl=None: fn()):
            result = pb.ADAPTERS["opencode"]()
        self.assertFalse(result["ok"])
        self.assertIn("timed out", result["error"])
        self.assertEqual(len(calls), 1, "a non-auth failure must not retry every key")

    def test_env_refreshes_when_the_file_changes(self):
        """A key rotated after the server started must become visible without a
        restart: this is what left a subscribed account reporting 403.

        Exercises `_refresh_env` directly — `_key` itself is mocked away for the whole
        suite, so the one-line call from `_key` into this path is not reachable here.
        """
        import tempfile
        from pathlib import Path as RealPath
        with tempfile.TemporaryDirectory() as tmp:
            env_file = pb.Path(tmp) / ".env"
            env_file.write_text("OPENCODE_GO_API_KEY=first\n")
            # `_REAL_READ_TEXT` is captured at import: the suite-wide mock replaces
            # Path.read_text, so re-reading the attribute here would return the mock.
            with patch.object(pb, "_HOMES", (pb.Path(tmp),)), \
                 patch.object(RealPath, "read_text", new=_REAL_READ_TEXT):
                pb._ENV_STATE = ()                      # pretend the server started fresh
                pb._refresh_env()
                self.assertEqual(pb._ENV.get("OPENCODE_GO_API_KEY"), "first")
                env_file.write_text("OPENCODE_GO_API_KEY=second\n")
                pb._refresh_env()
                self.assertEqual(pb._ENV.get("OPENCODE_GO_API_KEY"), "second",
                                 "a changed .env must be re-read")
                # No change on disk: the reload must be skipped, not merely harmless.
                with patch.object(pb, "_load_env", side_effect=AssertionError("reloaded anyway")):
                    pb._refresh_env()

    def test_key_candidates_offers_every_home_once(self):
        """The refused-credential path depends on this ordering, and a duplicate
        would spend a request re-trying a key already refused."""
        with patch.object(pb, "_refresh_env"), \
             patch.object(pb, "_key", return_value="primary"), \
             patch.object(pb, "_read_env", side_effect=[
                 {"OPENCODE_GO_API_KEY": "primary"},          # most specific home
                 {"OPENCODE_GO_API_KEY": "fallback", "OTHER": "x"}]):
            candidates = pb._key_candidates("OPENCODE_GO_API_KEY")
        self.assertEqual(candidates[0], "primary")
        self.assertEqual(candidates, ["primary", "fallback"])

    def test_crashed_adapter_keeps_its_identity(self):
        """The summary fallback must not relabel a usage-only provider as a balance one."""
        def boom():
            raise RuntimeError(FIXTURE_VALUE)
        with patch.dict(pb.ADAPTERS, {"codex": boom, "deepseek": boom}):
            result = pb.summary()
        by_id = {p["id"]: p for p in result["providers"]}
        self.assertEqual(by_id["codex"]["kind"], "usage")
        self.assertEqual(by_id["codex"]["unit"], "%")
        self.assertEqual(by_id["codex"]["label"], "Codex")
        self.assertEqual(by_id["deepseek"]["kind"], "balance")
        self.assertNotIn(FIXTURE_VALUE, json.dumps(result))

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
