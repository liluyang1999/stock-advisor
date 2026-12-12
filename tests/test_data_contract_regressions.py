"""Offline regressions for pagination, identity, cleaning and adjustment metadata."""

import json
import sys
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bounded_transport import _clist_payload, _Opener, _quote_payload, _sina_quote_payload
from test_engine import FakeProvider

from data.bounded_adapter import BoundedMarketDataProvider
from data.bounded_transport import BoundedUrllibProvider
from data.data_provider import (
    HistoryResponse,
    MarketDataError,
    parse_clist_payload,
    parse_history_response,
    parse_quote_payload,
    parse_sina_history_response,
    parse_sina_quote_payload,
    parse_tencent_history_response,
)
from domain.models import FilterCriteria
from domain.symbols import normalize_symbol
from ports import Completeness, ManualCancel, TransportOutcome
from services.workflow import analyze_symbol, screen_and_recommend

SYMBOL = normalize_symbol("600000")


def provider(*payloads):
    return BoundedMarketDataProvider(
        BoundedUrllibProvider(opener=_Opener(*payloads), clock=lambda: 0.0)
    )


def dated_quote_payload():
    root = json.loads(_quote_payload())
    # A source timestamp after the fixture's latest history day, independent of wall clock.
    root["data"]["f86"] = int(datetime(2026, 7, 13, 7, tzinfo=UTC).timestamp())
    return json.dumps(root)


def market(codes, total=None):
    root = json.loads(_clist_payload(codes, total=len(codes)))
    if total is None:
        del root["data"]["total"]
    else:
        root["data"]["total"] = total
    return root


def history_rows(count=40):
    return [
        [(date(2026, 6, 1) + timedelta(days=i)).isoformat(), "10", "10", "10.1", "9.9", "100"]
        for i in range(count)
    ]


def history_payload(rows):
    return json.dumps(
        {"data": {"klines": [",".join(row + ["100000", "2", "0", "0", "1"]) for row in rows]}}
    )


class PaginationMetadataTests(unittest.TestCase):
    def test_known_total_raw_count_stops_at_filtered_last_page(self):
        one_page = market(["600000", "600001"], 2)
        one_page["data"]["diff"][1]["f2"] = "-"
        filtered_last = market(["600001"], 2)
        filtered_last["data"]["diff"][0]["f2"] = "-"
        for pages in ([one_page], [market(["600000"], 2), filtered_last]):
            with self.subTest(pages=len(pages)):
                opener = _Opener(*(json.dumps(page) for page in pages), '{"data": null}')
                outcome = BoundedUrllibProvider(
                    opener=opener, clock=lambda: 0.0
                ).fetch_market_snapshot(page_size=2, max_pages=5)
                self.assertTrue(outcome.succeeded)
                self.assertEqual(len(opener.calls), len(pages))
                self.assertEqual(outcome.completeness.expected, 2)
                self.assertEqual(outcome.completeness.received, 1)
                self.assertFalse(outcome.completeness.is_complete)
                self.assertFalse(outcome.completeness.truncated)
                self.assertEqual([row.code for row in outcome.data or []], ["600000"])
                self.assertIn("丢弃 1 条", " ".join(outcome.notes))

    def test_known_total_raw_duplicates_stop_without_claiming_complete(self):
        for pages in (
            [market(["600000", "600000"], 2)],
            [market(["600000"], 2), market(["600000"], 2)],
        ):
            with self.subTest(pages=len(pages)):
                opener = _Opener(*(json.dumps(page) for page in pages), '{"data": null}')
                outcome = BoundedUrllibProvider(
                    opener=opener, clock=lambda: 0.0
                ).fetch_market_snapshot(page_size=2, max_pages=5)
                self.assertTrue(outcome.succeeded)
                self.assertEqual(len(opener.calls), len(pages))
                self.assertEqual(outcome.completeness.expected, 2)
                self.assertEqual(outcome.completeness.received, 1)
                self.assertFalse(outcome.completeness.is_complete)
                self.assertFalse(outcome.completeness.truncated)
                self.assertEqual(len(outcome.data or []), 1)

    def test_known_total_valid_pages_stop_without_requesting_null_tail(self):
        opener = _Opener(
            json.dumps(market(["600000", "600001"], 3)),
            json.dumps(market(["600002"], 3)),
            '{"data": null}',
        )
        outcome = BoundedUrllibProvider(opener=opener, clock=lambda: 0.0).fetch_market_snapshot(
            page_size=2, max_pages=5
        )
        self.assertTrue(outcome.succeeded)
        self.assertTrue(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 3)
        self.assertEqual(len(opener.calls), 2)

    def test_filtered_middle_page_continues_and_remains_partial(self):
        filtered = market(["600001"])
        filtered["data"]["diff"][0]["f2"] = "-"
        opener = _Opener(
            *(
                json.dumps(page)
                for page in (market(["600000"]), filtered, market(["600002"]), market([]))
            )
        )
        outcome = BoundedUrllibProvider(opener=opener, clock=lambda: 0.0).fetch_market_snapshot(
            page_size=1, max_pages=4
        )
        self.assertTrue(outcome.succeeded)
        self.assertFalse(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 2)
        self.assertEqual([row.code for row in outcome.data or []], ["600000", "600002"])
        self.assertEqual(len(opener.calls), 4)
        self.assertIn("丢弃 1 条", " ".join(outcome.notes))

    def test_filtered_pages_respect_page_cap(self):
        filtered = market(["600001"])
        filtered["data"]["diff"][0]["f2"] = "-"
        opener = _Opener(json.dumps(market(["600000"])), *([json.dumps(filtered)] * 3))
        outcome = BoundedUrllibProvider(opener=opener, clock=lambda: 0.0).fetch_market_snapshot(
            page_size=1, max_pages=3
        )
        self.assertTrue(outcome.succeeded)
        self.assertFalse(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 1)
        self.assertEqual(len(opener.calls), 3)
        self.assertTrue(outcome.completeness.truncated)
        self.assertIn("丢弃 2 条", " ".join(outcome.notes))

    def test_malformed_middle_page_is_parse_failure_not_terminal(self):
        for bad in ({"data": {"diff": {"unexpected": "shape"}}}, {"data": {}}, {"data": None}):
            with self.subTest(bad=bad):
                opener = _Opener(
                    json.dumps(market(["600000"])), json.dumps(bad), json.dumps(market([]))
                )
                outcome = BoundedUrllibProvider(
                    opener=opener, clock=lambda: 0.0
                ).fetch_market_snapshot(max_pages=3)
                self.assertFalse(outcome.succeeded)
                self.assertEqual(outcome.error_class, "parse")
                self.assertIsNone(outcome.data)
                self.assertEqual(len(opener.calls), 2)

    def test_filtered_page_preserves_cancel_and_deadline_checks(self):
        for terminal in ("cancel", "deadline"):
            with self.subTest(terminal=terminal):
                cancel = ManualCancel()
                now = [0.0]
                calls = []
                filtered = market(["600001"])
                filtered["data"]["diff"][0]["f2"] = "-"

                def opener(
                    request,
                    timeout,
                    encoding,
                    *,
                    calls=calls,
                    terminal=terminal,
                    cancel=cancel,
                    now=now,
                    filtered=filtered,
                ):
                    calls.append(request.full_url)
                    if len(calls) == 1:
                        return json.dumps(market(["600000"]))
                    if terminal == "cancel":
                        cancel.cancel()
                    else:
                        now[0] = 20.0
                    return json.dumps(filtered)

                outcome = BoundedUrllibProvider(
                    opener=opener, clock=lambda now=now: now[0], budget_seconds=20.0
                ).fetch_market_snapshot(max_pages=4, cancel_token=cancel)
                self.assertFalse(outcome.succeeded)
                self.assertIsNone(outcome.data)
                self.assertEqual(outcome.cancelled, terminal == "cancel")
                self.assertEqual(len(calls), 2)

    def test_unknown_total_at_cap_is_partial_with_received_count(self):
        outcome = provider(json.dumps(market(["600000", "600001"]))).fetch_market_snapshot_outcome(
            page_size=2, max_pages=1
        )
        self.assertTrue(outcome.succeeded)
        self.assertFalse(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 2)
        self.assertIsNone(outcome.completeness.expected)

    def test_unknown_total_empty_terminal_page_is_complete(self):
        outcome = provider(
            json.dumps(market(["600000"])), json.dumps(market([]))
        ).fetch_market_snapshot_outcome(page_size=1, max_pages=2)
        self.assertTrue(outcome.succeeded)
        self.assertTrue(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 1)

    def test_unknown_total_failed_later_page_keeps_received(self):
        outcome = provider(
            json.dumps(market(["600000"])), OSError("offline failure")
        ).fetch_market_snapshot_outcome(page_size=1, max_pages=3)
        self.assertTrue(outcome.succeeded)
        self.assertFalse(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 1)
        self.assertEqual(outcome.completeness.missing_pages, (2,))

    def test_known_total_reached_on_cap_is_complete(self):
        outcome = provider(json.dumps(market(["600000"], 1))).fetch_market_snapshot_outcome(
            max_pages=1
        )
        self.assertTrue(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.received, 1)

    def test_default_completeness_stays_compatible(self):
        self.assertTrue(Completeness().is_complete)


class QuoteIdentityTests(unittest.TestCase):
    def test_mismatched_code_cannot_reach_analysis(self):
        payload = json.loads(_quote_payload())
        payload["data"]["f57"] = "000001"
        result = analyze_symbol(
            SYMBOL, provider(json.dumps(payload), history_payload(history_rows()))
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.quality.level, "invalid")
        self.assertIn("代码", result.error)

    def test_matching_and_legacy_missing_identity_remain_valid(self):
        for code in (SYMBOL.code, None):
            with self.subTest(code=code):
                root = json.loads(_quote_payload())
                if code is None:
                    del root["data"]["f57"]
                quote = parse_quote_payload(SYMBOL, json.dumps(root))
                self.assertEqual(quote.symbol, SYMBOL)
                self.assertEqual(quote.last, Decimal("10.50"))

    def test_sina_explicit_mismatch_is_rejected(self):
        with self.assertRaises(MarketDataError):
            parse_sina_quote_payload(SYMBOL, _sina_quote_payload().replace("sh600000", "sz000001"))
        self.assertEqual(parse_sina_quote_payload(SYMBOL, _sina_quote_payload()).symbol, SYMBOL)


class SnapshotConflictTests(unittest.TestCase):
    def test_cross_page_market_identity_conflict_is_rejected(self):
        first = market(["600000", "600001"], 3)
        second = market(["600001", "600002"], 3)
        second["data"]["diff"][0]["f13"] = 0
        opener = _Opener(json.dumps(first), json.dumps(second))
        outcome = BoundedUrllibProvider(opener=opener, clock=lambda: 0.0).fetch_market_snapshot(
            page_size=2, max_pages=2
        )
        self.assertFalse(outcome.succeeded)
        self.assertEqual(outcome.error_class, "parse")
        self.assertIsNone(outcome.data)
        self.assertIn("市场", outcome.message)
        self.assertEqual(len(opener.calls), 2)

    def test_conflicting_price_or_market_in_same_page_is_rejected(self):
        for changed in ({"f2": 100.0}, {"f13": 0}):
            with self.subTest(changed=changed):
                root = market(["600000", "600001"], 2)
                root["data"]["diff"].append({**root["data"]["diff"][0], **changed})
                payload = json.dumps(root)
                with self.assertRaises(MarketDataError):
                    parse_clist_payload(payload)
                outcome = provider(payload).fetch_market_snapshot_outcome()
                self.assertFalse(outcome.succeeded)
                self.assertEqual(outcome.error_class, "parse")
                self.assertIsNone(outcome.data)

    def test_identical_same_page_rows_are_deduplicated(self):
        root = market(["600000"], 1)
        root["data"]["diff"].append(dict(root["data"]["diff"][0]))
        self.assertEqual(len(parse_clist_payload(json.dumps(root))), 1)

    def test_cross_page_change_keeps_first_and_explains_to_workflow(self):
        first = market(["600000", "600001"], 3)
        second = market(["600001", "600002"], 3)
        second["data"]["diff"][0]["f2"] = 100.0
        report = screen_and_recommend(
            provider(json.dumps(first), json.dumps(second)),
            FilterCriteria(),
            "momentum",
            deep=False,
        )
        self.assertTrue(report.ok)
        self.assertTrue(report.completeness.is_complete)
        rows = {r.snapshot.code: r.snapshot for r in report.recommendations}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["600001"].price, Decimal("10.50"))
        notes = " ".join(report.notes)
        self.assertIn("跨页", notes)
        self.assertIn("保留首次", notes)
        self.assertIn("变化 1 条", notes)


class HistoryCleaningTests(unittest.TestCase):
    def test_all_sources_report_drop_and_ohlc_repair_counts(self):
        rows = history_rows(3)
        rows[1][2] = "NaN"
        rows[2][3:5] = ["9", "11"]
        sina = [
            dict(zip(("day", "open", "close", "high", "low", "volume"), row, strict=True))
            for row in rows
        ]
        responses = [
            parse_history_response(history_payload(rows)),
            parse_sina_history_response(json.dumps(sina)),
            parse_tencent_history_response(
                SYMBOL, json.dumps({"data": {SYMBOL.normalized: {"qfqday": rows}}})
            ),
        ]
        for response in responses:
            with self.subTest(response=response):
                self.assertEqual(len(response.rows), 2)
                self.assertEqual(response.rows[-1].high, Decimal("10"))
                self.assertEqual(response.rows[-1].low, Decimal("10"))
                self.assertIn("丢弃 1 条", " ".join(response.notes))
                self.assertIn("修正 1 条", " ".join(response.notes))

    def test_cleaning_notes_survive_adapter_and_workflow(self):
        rows = history_rows()
        rows[20][2] = "NaN"
        result = analyze_symbol(SYMBOL, provider(_quote_payload(), history_payload(rows)))
        self.assertTrue(result.ok)
        assert result.measurement is not None and result.result is not None
        self.assertEqual(len(result.history), 39)
        self.assertIn("丢弃 1 条", " ".join(result.quality.degradations))
        self.assertIn("丢弃 1 条", " ".join(result.measurement.risks))
        self.assertIn("丢弃 1 条", result.result.data_note)

    def test_sort_and_duplicate_notes_survive_alongside_drop_counts(self):
        rows = history_rows(3)
        rows[1][2] = "NaN"
        response = parse_history_response(history_payload(rows[::-1] + [rows[0]]))
        self.assertEqual(len(response.rows), 2)
        self.assertIn("丢弃 1 条", " ".join(response.notes))
        self.assertIn("重复", " ".join(response.notes))

    def test_valid_history_does_not_gain_cleaning_warning(self):
        result = analyze_symbol(
            SYMBOL, provider(dated_quote_payload(), history_payload(history_rows()))
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.quality.level, "complete")
        self.assertEqual(result.quality.degradations, ())


class ActualAdjustmentTests(unittest.TestCase):
    def test_actual_tencent_key_reaches_quality_and_data_note(self):
        for key, adjustment, degraded in (("qfqday", "前复权", False), ("day", "不复权", True)):
            with self.subTest(key=key):
                payload = json.dumps({"data": {SYMBOL.normalized: {key: history_rows()}}})
                parsed = parse_tencent_history_response(SYMBOL, payload)
                self.assertEqual(parsed.adjustment, adjustment)
                result = analyze_symbol(
                    SYMBOL,
                    provider(dated_quote_payload(), OSError("primary"), OSError("sina"), payload),
                )
                self.assertTrue(result.ok)
                assert result.result is not None
                self.assertEqual(result.quality.provenance[-1].adjustment, adjustment)
                self.assertEqual(result.degraded, degraded)
                self.assertEqual(
                    result.quality.level, "degraded_history" if degraded else "complete"
                )
                self.assertIn(adjustment, result.result.data_note)
                if degraded:
                    self.assertIn("不复权", " ".join(result.quality.degradations))
                    self.assertIn("不复权", " ".join(result.result.risks))

    def test_empty_qfqday_falls_back_to_actual_day(self):
        response = parse_tencent_history_response(
            SYMBOL, json.dumps({"data": {SYMBOL.normalized: {"qfqday": [], "day": history_rows()}}})
        )
        self.assertEqual(response.adjustment, "不复权")

    def test_metadata_defaults_preserve_old_providers_with_date_uncertainty(self):
        class LegacyProvider(FakeProvider):
            def fetch_history(self, symbol):
                return parse_history_response(history_payload(history_rows())).rows

        self.assertEqual(HistoryResponse([]).adjustment, "")
        self.assertEqual(TransportOutcome.ok([]).adjustment, "")
        result = analyze_symbol(SYMBOL, LegacyProvider())
        self.assertTrue(result.ok)
        self.assertEqual(result.quality.level, "degraded_history")
        self.assertIn("日期对齐不确定", " ".join(result.quality.degradations))


if __name__ == "__main__":
    unittest.main()
