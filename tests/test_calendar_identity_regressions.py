"""Offline regressions for quote calendars, fund-flow windows and history identity."""

import json
import sys
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from data.bounded_adapter import BoundedMarketDataProvider
from data.bounded_transport import BoundedUrllibProvider
from data.data_provider import (
    QUOTE_URL,
    EastmoneyProvider,
    MarketDataError,
    parse_fund_flow_payload,
    parse_quote_payload,
)
from domain.engine import measure
from domain.models import DailyBar, Quote
from domain.symbols import normalize_symbol
from services.fund_flow import fetch_fund_flow_result
from services.workflow import analyze_symbol

SYMBOL = normalize_symbol("600000")


def bars(prices=(10, 11, 12, 13, 14)):
    return [
        DailyBar(
            date=(date(2026, 11, 16) + timedelta(days=i)).isoformat(),
            open=Decimal(str(price)),
            close=Decimal(str(price)),
            high=Decimal(str(price)),
            low=Decimal(str(price)),
            volume=1000,
            amount=10000.0,
            pct_change=0.0,
            turnover_rate=1.0,
        )
        for i, price in enumerate(prices)
    ]


def quote(price, timestamp):
    return Quote(
        symbol=SYMBOL,
        name="测试",
        last=Decimal(str(price)),
        open=Decimal("14"),
        high=max(Decimal("14"), Decimal(str(price))),
        low=min(Decimal("14"), Decimal(str(price))),
        previous_close=Decimal("13"),
        volume=1000,
        amount=14000.0,
        turnover_rate=1.0,
        change_pct=0.0,
        timestamp=timestamp,
    )


def quote_payload(**extra):
    data = {
        "f57": SYMBOL.code,
        "f58": "测试",
        "f43": 1400,
        "f46": 1400,
        "f44": 1400,
        "f45": 1400,
        "f60": 1300,
        "f47": 1000,
        "f48": 14000,
        "f168": 100,
        "f170": 0,
        **extra,
    }
    return json.dumps({"data": data})


def history_payload(**identity):
    return json.dumps(
        {
            "data": {
                **identity,
                "klines": [
                    f"{date(2026, 1, 1) + timedelta(days=i)},20,20,20,20,1000,20000,0,0,0,1"
                    for i in range(40)
                ],
            }
        }
    )


def provider(*payloads):
    responses = iter(payloads)
    return BoundedMarketDataProvider(
        BoundedUrllibProvider(opener=lambda *_: next(responses), clock=lambda: 0.0)
    )


def flow_payload(lines):
    return json.dumps({"data": {"klines": lines}})


class QuoteCalendarTests(unittest.TestCase):
    def test_same_trading_day_replaces_close_without_adding_a_day(self):
        history = bars()
        original = list(history)
        measured = measure(quote("14.1", "2026-11-20 15:00:00"), history)
        self.assertEqual(measured.recent_closes, [10, 11, 12, 13, 14.1])
        self.assertAlmostEqual(measured.indicators.ma5, 12.02)
        self.assertEqual(history, original)

    def test_new_trading_day_is_counted_even_when_price_is_unchanged(self):
        measured = measure(quote(14, "2026-11-23 09:35:00"), bars())
        self.assertEqual(measured.recent_closes, [10, 11, 12, 13, 14, 14])
        self.assertAlmostEqual(measured.indicators.ma5, 12.8)

    def test_timestamp_offset_is_converted_to_exchange_calendar(self):
        measured = measure(quote("14.1", "2026-11-19T17:30:00-05:00"), bars())
        self.assertEqual(measured.recent_closes, [10, 11, 12, 13, 14.1])

    def test_older_quote_cannot_use_later_history(self):
        with self.assertRaisesRegex(ValueError, "日期"):
            measure(quote(14, "2026-11-19 15:00:00"), bars())

    def test_missing_timestamp_keeps_legacy_math_with_visible_uncertainty(self):
        for timestamp in ("", "self-test", "not-a-date"):
            with self.subTest(timestamp=timestamp):
                measured = measure(quote("14.1", timestamp), bars())
                self.assertEqual(measured.recent_closes, [10, 11, 12, 13, 14, 14.1])
                self.assertIn("交易日期", " ".join(measured.risks))

    def test_exchange_timestamp_is_requested_and_uses_fixed_timezone(self):
        epoch = int(datetime(2026, 11, 19, 22, 30, tzinfo=UTC).timestamp())
        parsed = parse_quote_payload(SYMBOL, quote_payload(f86=epoch))
        self.assertIn("f86", QUOTE_URL)
        self.assertEqual(parsed.timestamp, "2026-11-20T06:30:00+08:00")

    def test_missing_or_bad_exchange_timestamp_is_not_acquisition_time(self):
        for value in (None, "-", True, -1, "NaN", 10**100):
            with self.subTest(value=value):
                self.assertEqual(
                    parse_quote_payload(SYMBOL, quote_payload(f86=value)).timestamp, ""
                )

    def test_missing_date_is_degraded_and_visible_in_export_data(self):
        outcome = analyze_symbol(SYMBOL, provider(quote_payload(), history_payload()))
        self.assertTrue(outcome.ok)
        self.assertTrue(outcome.degraded)
        self.assertEqual(outcome.quality.level, "degraded_history")
        self.assertIn("日期对齐不确定", " ".join(outcome.quality.degradations))
        assert outcome.result is not None
        self.assertIn("日期对齐不确定", outcome.result.data_note)

    def test_trusted_date_retains_complete_quality(self):
        epoch = int(datetime(2026, 11, 20, 7, tzinfo=UTC).timestamp())
        outcome = analyze_symbol(SYMBOL, provider(quote_payload(f86=epoch), history_payload()))
        self.assertTrue(outcome.ok)
        self.assertFalse(outcome.degraded)
        self.assertEqual(outcome.quality.level, "complete")


class FundFlowCalendarTests(unittest.TestCase):
    def test_both_providers_request_a_full_window_even_for_a_short_display(self):
        calls = []

        def reply(url):
            parts = urlsplit(url)
            count = int(parse_qs(parts.query)["lmt"][0])
            calls.append((parts.hostname, count))
            if parts.hostname == "push2.eastmoney.com":
                return flow_payload(["2026-11-20,5"])
            return flow_payload([f"2026-11-{16 + i},{i + 1}" for i in range(count)])

        transport = BoundedUrllibProvider(opener=lambda request, *_: reply(request.full_url))
        legacy = EastmoneyProvider()
        with patch.object(legacy, "_request", side_effect=reply):
            for provider in (BoundedMarketDataProvider(transport), legacy):
                with self.subTest(provider=type(provider).__name__):
                    calls.clear()
                    flow = provider.fetch_fund_flow(SYMBOL, limit=2)
                    self.assertEqual(flow.main_5d, 15)
                    self.assertEqual(flow.recent, [("2026-11-19", 4), ("2026-11-20", 5)])
                    self.assertEqual(calls, [("push2his.eastmoney.com", 5)])

    def test_fund_flow_rejects_another_security_before_showing_its_amounts(self):
        for identity in ({"code": "000001"}, {"market": 0}, {"market": True}):
            data = {**identity, "klines": [f"2026-11-{16 + i},1" for i in range(5)]}
            payload = json.dumps({"data": data})
            with self.subTest(identity=identity):

                def opener(*_, payload=payload):
                    return payload

                outcome = BoundedUrllibProvider(opener=opener).fetch_fund_flow(SYMBOL)
                self.assertEqual(outcome.error_class, "parse")
                self.assertIsNone(outcome.data)
                legacy = EastmoneyProvider()
                with patch.object(legacy, "_request", return_value=payload):
                    with self.assertRaisesRegex(MarketDataError, "资金流.*不一致"):
                        legacy.fetch_fund_flow(SYMBOL)

    def test_five_day_total_requires_five_unique_valid_dates(self):
        for count in range(1, 5):
            lines = [f"2026-11-{16 + i},{i + 1}" for i in range(count)]
            # Repeated rows cannot make a short history into five observed dates.
            lines += [lines[-1]] * (5 - count)
            with self.subTest(count=count), self.assertRaisesRegex(MarketDataError, "不足.*5"):
                parse_fund_flow_payload(flow_payload(lines))

    def test_short_flow_reaches_existing_unavailable_result(self):
        payload = flow_payload(["2026-11-19,100000000", "2026-11-20,200000000"])
        transport = BoundedUrllibProvider(opener=lambda *_: payload, clock=lambda: 0.0)
        outcome = transport.fetch_fund_flow(SYMBOL)
        self.assertFalse(outcome.succeeded)
        self.assertEqual(outcome.error_class, "parse")
        result = fetch_fund_flow_result(SYMBOL.code, BoundedMarketDataProvider(transport))
        self.assertFalse(result.ok)
        self.assertIsNone(result.flow)
        self.assertIn("不足", result.error)

    def test_dates_are_sorted_and_identical_duplicates_do_not_change_total(self):
        lines = [f"2026-11-{16 + i},{i + 1},0" for i in range(5)]
        flow = parse_fund_flow_payload(flow_payload(list(reversed(lines)) + [lines[-1]]))
        self.assertIsNotNone(flow)
        assert flow is not None
        self.assertEqual(flow.today_main, 5)
        self.assertEqual(flow.main_5d, 15)
        self.assertEqual(len(flow.recent), 5)
        self.assertEqual(flow.recent, [(f"2026-11-{16 + i}", i + 1) for i in range(5)])

    def test_conflicting_values_for_one_date_are_rejected(self):
        with self.assertRaisesRegex(MarketDataError, "冲突"):
            parse_fund_flow_payload(flow_payload(["2026-11-20,5", "2026-11-20,6"]))

    def test_latest_missing_value_cannot_be_replaced_with_previous_day(self):
        for value in ("-", "NaN", "Infinity"):
            with self.subTest(value=value), self.assertRaisesRegex(MarketDataError, "缺失|无效"):
                parse_fund_flow_payload(flow_payload(["2026-11-19,200", f"2026-11-20,{value}"]))

    def test_dated_line_without_net_amount_cannot_promote_previous_day(self):
        with self.assertRaisesRegex(MarketDataError, "缺失|无效"):
            parse_fund_flow_payload(flow_payload(["2026-11-19,200", "2026-11-20"]))

    def test_missing_value_inside_five_day_window_cannot_shorten_total(self):
        with self.assertRaisesRegex(MarketDataError, "缺失|无效"):
            parse_fund_flow_payload(flow_payload(["2026-11-18,1", "2026-11-19,-", "2026-11-20,5"]))

    def test_invalid_calendar_date_is_not_a_successful_flow(self):
        for day in ("not-a-date", "2026-02-30", "20261120"):
            with self.subTest(day=day), self.assertRaisesRegex(MarketDataError, "日期"):
                parse_fund_flow_payload(flow_payload([f"{day},5"]))

    def test_old_missing_values_outside_five_day_window_do_not_pollute_total(self):
        lines = ["2026-11-15,-"] + [f"2026-11-{16 + i},{i + 1}" for i in range(5)]
        flow = parse_fund_flow_payload(flow_payload(lines))
        assert flow is not None
        self.assertEqual(flow.main_5d, 15)

    def test_aggregate_overflow_is_a_failure_not_infinite_money(self):
        with self.assertRaisesRegex(MarketDataError, "累计|无效"):
            parse_fund_flow_payload(flow_payload([f"2026-11-{16 + i},1e308" for i in range(5)]))


class HistoryIdentityTests(unittest.TestCase):
    def test_explicit_wrong_history_identity_cannot_reach_indicators(self):
        for identity in ({"code": "000001"}, {"code": SYMBOL.code, "market": 0}):
            with self.subTest(identity=identity):
                outcome = provider(history_payload(**identity)).fetch_history_outcome(SYMBOL)
                self.assertFalse(outcome.succeeded)
                self.assertIsNone(outcome.data)
                self.assertEqual(outcome.error_class, "parse")
                self.assertIn("不一致", outcome.message)

    def test_matching_and_missing_history_identity_remain_compatible(self):
        for identity in ({}, {"code": SYMBOL.code, "market": 1}):
            with self.subTest(identity=identity):
                outcome = provider(history_payload(**identity)).fetch_history_outcome(SYMBOL)
                self.assertTrue(outcome.succeeded)
                self.assertEqual(len(outcome.data or []), 40)

    def test_legacy_provider_also_rejects_wrong_history(self):
        legacy = EastmoneyProvider()
        with patch.object(
            legacy,
            "_request",
            side_effect=[history_payload(code="000001"), *[MarketDataError("offline")] * 3],
        ):
            with self.assertRaisesRegex(MarketDataError, "不一致"):
                legacy.fetch_history(SYMBOL)

    def test_wrong_history_can_only_leave_explicit_realtime_degradation(self):
        outcome = analyze_symbol(
            SYMBOL, provider(quote_payload(), history_payload(code="000001", market=0))
        )
        self.assertTrue(outcome.ok)
        self.assertTrue(outcome.degraded)
        self.assertEqual(outcome.history, [])
        assert outcome.measurement is not None
        self.assertIsNone(outcome.measurement.indicators.ma20)
        self.assertEqual(outcome.quality.level, "degraded_history")


if __name__ == "__main__":
    unittest.main()
