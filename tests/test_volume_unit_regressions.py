"""Equivalent A-share observations must survive every quote/history source combination."""

import json
import sys
import unittest
from decimal import MAX_EMAX, localcontext
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from data.bounded_transport import BoundedUrllibProvider
from data.data_provider import (
    EastmoneyProvider,
    MarketDataError,
    parse_clist_payload,
    parse_clist_response,
    parse_fund_flow_payload,
    parse_history_payload,
    parse_history_response,
    parse_quote_payload,
    parse_sina_history_payload,
    parse_sina_history_response,
    parse_sina_quote_payload,
    parse_tencent_history_payload,
    parse_tencent_history_response,
)
from domain.engine import measure
from domain.symbols import normalize_symbol

SYMBOL = normalize_symbol("600000")


def extreme_history(volume="1e308"):
    return json.dumps({"data": {"klines": [f"2026-11-20,10,10,10,10,{volume},1000,0,0,0,1"]}})


def sina_history(volume="1000"):
    return json.dumps(
        [
            {
                "day": "2026-11-20",
                "open": "10",
                "close": "10",
                "high": "10",
                "low": "10",
                "volume": volume,
            }
        ]
    )


def quantity_payload(data, quantity, *, numeric=False):
    """Keep the wire number's decimal spelling without a test-side float conversion."""
    token = quantity if numeric else json.dumps(quantity)
    return json.dumps(data).replace('"__quantity__"', token)


def tencent_history(volume, *, numeric=False):
    return quantity_payload(
        {
            "data": {
                SYMBOL.normalized: {
                    "qfqday": [
                        ["2026-11-20", "10", "10", "10", "10", "__quantity__"],
                    ]
                }
            }
        },
        volume,
        numeric=numeric,
    )


def source_volumes(lots, shares, *, numeric=False):
    quote = {
        "data": {
            "f57": SYMBOL.code,
            "f43": 1000,
            "f46": 1000,
            "f44": 1000,
            "f45": 1000,
            "f60": 1000,
            "f47": "__quantity__",
            "f48": 1000,
            "f168": 0,
            "f170": 0,
        }
    }
    snapshot = {
        "data": {
            "total": 1,
            "diff": [
                {
                    "f12": SYMBOL.code,
                    "f13": 1,
                    "f2": 10,
                    "f3": 0,
                    "f4": 0,
                    "f5": "__quantity__",
                    "f6": 1000,
                    "f7": 0,
                    "f8": 1,
                }
            ],
        }
    }
    sina = [
        {
            "day": "2026-11-20",
            "open": "10",
            "close": "10",
            "high": "10",
            "low": "10",
            "volume": "__quantity__",
        }
    ]
    return {
        "eastmoney_quote": parse_quote_payload(
            SYMBOL, quantity_payload(quote, lots, numeric=numeric)
        ).volume,
        "sina_quote": parse_sina_quote_payload(
            SYMBOL, f'var hq_str_sh600000="测试,10,10,10,10,10,0,0,{shares},1000";'
        ).volume,
        "eastmoney_history": parse_history_payload(extreme_history(lots))[0].volume,
        "tencent_history": parse_tencent_history_payload(
            SYMBOL, tencent_history(lots, numeric=numeric)
        )[0].volume,
        "sina_history": parse_sina_history_payload(quantity_payload(sina, shares, numeric=numeric))[
            0
        ].volume,
        "eastmoney_snapshot": parse_clist_payload(
            quantity_payload(snapshot, lots, numeric=numeric)
        )[0].volume,
    }


class VolumePrecisionTests(unittest.TestCase):
    def test_zero_with_extreme_exponent_remains_zero_for_every_source(self):
        for numeric in (False, True):
            with self.subTest(numeric=numeric):
                observations = source_volumes(f"0e{MAX_EMAX}", "0", numeric=numeric)
                self.assertEqual(set(observations.values()), {0})

    def test_fractional_lots_keep_exact_whole_shares_for_every_source(self):
        for lots, expected in (("1.15", 115), ("1.01", 101), ("2.03", 203)):
            for numeric in (False, True):
                for source, actual in source_volumes(lots, str(expected), numeric=numeric).items():
                    with self.subTest(lots=lots, numeric=numeric, source=source):
                        self.assertEqual(actual, expected)

    def test_large_share_counts_do_not_round_through_float_or_decimal_context(self):
        for expected in (2**53 + 1, 10**40 + 1):
            whole, fractional = divmod(expected, 100)
            lots = f"{whole}.{fractional:02d}"
            for precision in (28, 6):
                with localcontext() as context:
                    context.prec = precision
                    for numeric in (False, True):
                        observations = source_volumes(lots, str(expected), numeric=numeric)
                        for source, actual in observations.items():
                            with self.subTest(
                                shares=expected, precision=precision, numeric=numeric, source=source
                            ):
                                self.assertEqual(actual, expected)

    def test_exact_lot_conversion_is_not_reported_as_a_numeric_repair(self):
        for lots in ("1.15", "1.01"):
            for source, response in (
                ("eastmoney", parse_history_response(extreme_history(lots))),
                ("tencent", parse_tencent_history_response(SYMBOL, tencent_history(lots))),
            ):
                with self.subTest(lots=lots, source=source):
                    self.assertEqual(response.notes, ())

    def test_fractional_shares_are_still_truncated_with_a_cleaning_note(self):
        for source, response in (
            ("eastmoney", parse_history_response(extreme_history("1.159"))),
            ("tencent", parse_tencent_history_response(SYMBOL, tencent_history("1.159"))),
            ("sina", parse_sina_history_response(sina_history("115.9"))),
        ):
            with self.subTest(source=source):
                self.assertEqual(response.rows[0].volume, 115)
                self.assertIn("修正 1 条", " ".join(response.notes))


class NumericMetadataTests(unittest.TestCase):
    def test_decimal_json_metadata_keeps_market_and_window_contracts(self):
        payload = json.dumps(
            {
                "data": {
                    "total": 1.0,
                    "diff": [
                        {
                            "f12": SYMBOL.code,
                            "f13": 1.0,
                            "f2": 10.0,
                            "f3": 0.0,
                            "f4": 0.0,
                            "f5": 1.0,
                            "f6": 1000.0,
                            "f7": 0.0,
                            "f8": 1.0,
                        }
                    ],
                }
            }
        )
        outcome = BoundedUrllibProvider(
            opener=lambda *_: payload, clock=lambda: 0.0
        ).fetch_market_snapshot()
        self.assertTrue(outcome.succeeded)
        self.assertTrue(outcome.completeness.is_complete)
        self.assertEqual(outcome.completeness.expected, 1)
        self.assertEqual(outcome.data[0].market_id, "1")
        history = json.loads(extreme_history("1"))
        history["data"].update(code=SYMBOL.code, market=1.0)
        self.assertEqual(len(parse_history_response(json.dumps(history), symbol=SYMBOL).rows), 1)
        self.assertEqual(parse_sina_history_payload(sina_history(115.0))[0].volume, 115)

    def test_huge_market_identity_and_total_do_not_escape_numeric_boundary(self):
        item = {
            "f12": SYMBOL.code,
            "f13": 1,
            "f2": 10,
            "f3": 0,
            "f4": 0,
            "f5": 1,
            "f6": 1000,
            "f7": 0,
            "f8": 1,
        }
        with self.subTest(field="market_id"):
            payload = json.dumps({"data": {"diff": [{**item, "f13": 10**400}]}})
            self.assertEqual(parse_clist_payload(payload), [])
        with self.subTest(field="history_market"):
            history = json.loads(extreme_history("1"))
            history["data"].update(code=SYMBOL.code, market=10**400)
            with self.assertRaises(MarketDataError):
                parse_history_response(json.dumps(history), symbol=SYMBOL)
        with self.subTest(field="total"):
            payload = json.dumps({"data": {"total": 10**400, "diff": [item]}})
            outcome = BoundedUrllibProvider(
                opener=lambda *_: payload, clock=lambda: 0.0
            ).fetch_market_snapshot(max_pages=1)
            self.assertTrue(outcome.succeeded)
            self.assertIsNone(outcome.completeness.expected)
            self.assertFalse(outcome.completeness.is_complete)

    def test_huge_recent_window_uses_existing_default(self):
        payload = json.dumps({"data": {"klines": [f"2026-11-{16 + i},{i + 1}" for i in range(5)]}})
        flow = parse_fund_flow_payload(payload, limit=10**400)
        self.assertEqual(len(flow.recent), 5)
        self.assertEqual(flow.main_5d, 15)


class VolumeOverflowTests(unittest.TestCase):
    def test_eastmoney_history_drops_unrepresentable_scaled_volume_with_note(self):
        response = parse_history_response(extreme_history())
        self.assertEqual(response.rows, [])
        self.assertIn("丢弃 1 条", " ".join(response.notes))

    def test_snapshot_drops_extreme_volume_without_losing_valid_rows(self):
        item = {
            "f12": SYMBOL.code,
            "f13": 1,
            "f2": 10,
            "f3": 0,
            "f4": 0,
            "f5": 1e308,
            "f6": 1000,
            "f7": 0,
            "f8": 1,
        }
        payload = json.dumps(
            {"data": {"total": 2, "diff": [item, {**item, "f12": "600001", "f5": 10}]}}
        )
        page = parse_clist_response(payload)
        self.assertEqual([row.code for row in page.rows], ["600001"])
        self.assertEqual((page.raw_count, page.dropped_count), (2, 1))
        outcome = BoundedUrllibProvider(
            opener=lambda *_: payload, clock=lambda: 0.0
        ).fetch_market_snapshot()
        self.assertTrue(outcome.succeeded)
        self.assertFalse(outcome.completeness.is_complete)
        self.assertIn("丢弃 1 条", " ".join(outcome.notes))

    def test_all_invalid_primary_history_can_use_valid_sina_fallback(self):
        responses = iter([extreme_history(), sina_history()])
        outcome = BoundedUrllibProvider(
            opener=lambda *_: next(responses), clock=lambda: 0.0
        ).fetch_history(SYMBOL)
        self.assertTrue(outcome.succeeded)
        self.assertEqual(outcome.attempts, ("eastmoney", "sina"))
        self.assertEqual(outcome.data[0].volume, 1000)

    def test_legacy_history_does_not_escape_before_fallback(self):
        provider = EastmoneyProvider()
        with patch.object(
            provider, "_request", side_effect=[extreme_history(), sina_history()]
        ) as request:
            rows = provider.fetch_history(SYMBOL)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(rows[0].volume, 1000)

    def test_quote_rejects_volume_that_cannot_enter_the_numeric_engine(self):
        payload = json.dumps(
            {
                "data": {
                    "f57": SYMBOL.code,
                    "f43": 1000,
                    "f46": 1000,
                    "f44": 1000,
                    "f45": 1000,
                    "f60": 1000,
                    "f47": 1e308,
                    "f48": 1000,
                    "f168": 0,
                    "f170": 0,
                }
            }
        )
        with self.assertRaisesRegex(MarketDataError, "成交量"):
            parse_quote_payload(SYMBOL, payload)
        outcome = BoundedUrllibProvider(opener=lambda *_: payload, clock=lambda: 0.0).fetch_quote(
            SYMBOL
        )
        self.assertFalse(outcome.succeeded)
        self.assertEqual(outcome.error_class, "parse")

    def test_fallback_volume_multiplier_and_amount_overflow_are_cleaned(self):
        tencent = json.dumps(
            {
                "data": {
                    SYMBOL.normalized: {
                        "qfqday": [
                            ["2026-11-20", "10", "10", "10", "10", "1e308"],
                        ]
                    }
                }
            }
        )
        responses = [
            parse_tencent_history_response(SYMBOL, tencent),
            parse_sina_history_response(sina_history("1e308")),
        ]
        for response in responses:
            self.assertEqual(response.rows, [])
            self.assertIn("丢弃 1 条", " ".join(response.notes))

    def test_huge_json_integer_is_missing_numeric_data_not_overflow(self):
        response = parse_sina_history_response(sina_history(10**400))
        self.assertEqual(response.rows, [])
        self.assertIn("丢弃 1 条", " ".join(response.notes))


class VolumeUnitTests(unittest.TestCase):
    def test_equal_observations_have_equal_shares_and_volume_factor_for_every_source(self):
        # 20 preceding days: 1,000 lots = 100,000 shares; current volume is twice that.
        # Source mappings: AKShare stock/quote/stock_ask_bid_em.py (f47 -> 总手),
        # stock_hist_em.py (kline field f56 -> 成交量, raw lots), stock_hist_tx.py
        # (volume * _tx_volume_multiplier) and its documented shares output.
        eastmoney_quote = parse_quote_payload(
            SYMBOL,
            json.dumps(
                {
                    "data": {
                        "f57": SYMBOL.code,
                        "f43": 1020,
                        "f46": 1000,
                        "f44": 1020,
                        "f45": 1000,
                        "f60": 1000,
                        "f47": 2000,
                        "f48": 2040000,
                        "f168": 100,
                        "f170": 200,
                    }
                }
            ),
        )
        sina_quote = parse_sina_quote_payload(
            SYMBOL,
            'var hq_str_sh600000="测试,10,10,10.2,10.2,10,0,0,200000,2040000";',
        )
        dates = [f"2026-11-{i + 1:02d}" for i in range(20)]
        histories = {
            "eastmoney": parse_history_payload(
                json.dumps(
                    {
                        "data": {
                            "klines": [
                                f"{day},10,10,10.1,9.9,1000,1000000,2,0,0,1" for day in dates
                            ]
                        }
                    }
                )
            ),
            "sina": parse_sina_history_payload(
                json.dumps(
                    [
                        {
                            "day": day,
                            "open": "10",
                            "close": "10",
                            "high": "10.1",
                            "low": "9.9",
                            "volume": "100000",
                        }
                        for day in dates
                    ]
                )
            ),
            "tencent": parse_tencent_history_payload(
                SYMBOL,
                json.dumps(
                    {
                        "data": {
                            SYMBOL.normalized: {
                                "qfqday": [
                                    [day, "10", "10", "10.1", "9.9", "1000"] for day in dates
                                ]
                            }
                        }
                    }
                ),
            ),
        }
        for quote_source, current in (("eastmoney", eastmoney_quote), ("sina", sina_quote)):
            for history_source, history in histories.items():
                with self.subTest(quote=quote_source, history=history_source):
                    measured = measure(current, history)
                    self.assertEqual(current.volume, 200000)
                    self.assertEqual(history[-1].volume, 100000)
                    self.assertAlmostEqual(measured.indicators.volume_ratio, 2.0)
                    self.assertEqual(
                        next(f.score for f in measured.factors if f.name == "量能确认"), 14
                    )

    def test_market_snapshot_uses_the_same_share_unit(self):
        rows = parse_clist_payload(
            json.dumps(
                {
                    "data": {
                        "diff": [
                            {
                                "f12": SYMBOL.code,
                                "f13": 1,
                                "f2": 10,
                                "f3": 0,
                                "f4": 0,
                                "f5": 2000,
                                "f6": 2000000,
                                "f7": 2,
                                "f8": 1,
                            }
                        ]
                    }
                }
            )
        )
        self.assertEqual(rows[0].volume, 200000)


if __name__ == "__main__":
    unittest.main()
