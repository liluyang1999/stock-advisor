"""真实装配的共享状态、持久化边界与异步结果身份回归。"""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from qt_test_helpers import qt_app, requires_qt, temp_settings, wait_for
from test_engine import FakeProvider

from data.sample_data import _sample_quote_history
from domain.models import AlertRule, WatchItem
from domain.presets import PRESETS, get_preset
from domain.symbols import normalize_symbol
from qt_app.app import build_app
from qt_app.dialogs import HelpDialog, SelfCheckDialog, StrategyDialog
from qt_app.dialogs.self_check_dialog import result_to_html
from qt_app.theme import fonts, qss
from qt_app.theme.tokens import load_tokens
from services import store
from services.batch import BatchProgress, BatchReport, run_batch_analysis
from services.self_check import CheckItem, SelfCheckResult, screen_candidates
from services.tier_switch import redecide_at_level
from services.workflow import ScreenReport, analyze_symbol


class _Provider(FakeProvider):
    def fetch_market_snapshot(self, *args):
        return [rec.snapshot for rec in screen_candidates()]

    def fetch_quote(self, symbol):
        self.calls.append(symbol.normalized)
        return replace(_sample_quote_history()[0], symbol=symbol)

    def fetch_history(self, symbol):
        return _sample_quote_history()[1]


@requires_qt
class SharedStateRegressionTests(unittest.TestCase):
    def test_initial_window_and_each_dialog_center_their_actual_frames(self):
        window = self.window
        window.move(11, 13)
        window.show()
        self.app.processEvents()
        screen = window.screen().availableGeometry()
        offset = window.frameGeometry().center() - screen.center()
        self.assertLessEqual(max(abs(offset.x()), abs(offset.y())), 2)
        for opener in (window.open_help, window.open_strategy, window.open_self_check):
            dialog = opener()
            self.app.processEvents()
            delta = dialog.frameGeometry().center() - window.frameGeometry().center()
            self.assertLessEqual(max(abs(delta.x()), abs(delta.y())), 2)
            dialog.close()
        window.move(23, 24)
        window.hide()
        window.show()
        self.assertEqual((window.x(), window.y()), (23, 24))

    def test_stop_gives_immediate_feedback_until_the_worker_finishes(self):
        for page, controller, action in (
            (self.window.individual_page, self.window.analysis, "_on_analyze"),
            (self.window.screener_page, self.window.screener, "_on_screen"),
        ):
            with self.subTest(action=action), patch.object(controller, "start"):
                getattr(page, action)()
                with patch.object(controller, "cancel") as cancel:
                    page.stop_button.click()
                    self.assertFalse(page.stop_button.isEnabled())
                    page.stop_button.click()
                    cancel.assert_called_once()
                self.assertIn("停止中", page.run_status.text())
                if page is self.window.individual_page:
                    result = analyze_symbol(normalize_symbol("600000"), self.provider, 3)
                    page._on_progress(BatchProgress(1, 2, result))
                    self.assertIn("停止中", page.run_status.text())
                    page._on_finished(BatchReport(cancelled=True))
                else:
                    page._on_finished(ScreenReport(0, 0, cancelled=True))
                self.assertIn("已停止", page.run_status.text())

    def test_arriving_results_do_not_rebuild_earlier_rows(self):
        page = self.window.individual_page
        with patch.object(self.window.analysis, "start"):
            page._on_analyze()
        with patch.object(page, "_refresh_rows", wraps=page._refresh_rows) as refresh:
            for code in ("600000", "600001", "600002"):
                page._append_row(analyze_symbol(normalize_symbol(code), self.provider, 3))
            refresh.assert_not_called()
            page.tier.set_level(5)
            refresh.assert_called_once()
        self.assertEqual(len(page._results), 3)
        self.assertEqual(
            page._results, [redecide_at_level(m, 5) for m in page._measurements.values()]
        )

    def test_information_dialogs_have_a_localized_working_close_action(self):
        from PySide6.QtWidgets import QDialogButtonBox

        for kind in (HelpDialog, StrategyDialog, SelfCheckDialog):
            with self.subTest(kind=kind):
                dialog = kind(self.window)
                self.addCleanup(dialog.deleteLater)
                buttons = dialog.findChild(QDialogButtonBox)
                close = buttons.button(QDialogButtonBox.StandardButton.Close)
                self.assertEqual(close.text(), "关闭")
                rejected = []
                dialog.rejected.connect(lambda rejected=rejected: rejected.append(True))
                close.click()
                self.assertEqual(rejected, [True])

    def setUp(self):
        self.app = qt_app()
        self.settings = temp_settings(self)
        self.provider = _Provider()
        _, self.window = build_app([], provider=self.provider, settings=self.settings)
        self.addCleanup(self._close)

    def _close(self):
        for controller in self.window.controllers():
            self.assertTrue(controller.shutdown())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _individual_result(self):
        outcome = analyze_symbol(normalize_symbol("600000"), self.provider)
        page = self.window.individual_page
        with patch.object(self.window.analysis.backtests, "request", return_value=None):
            page._append_row(outcome)
            page._on_finished(BatchReport(total=1, outcomes=[outcome]))
        return outcome

    def test_initial_assembly_does_not_write_the_configuration(self):
        other = temp_settings(self)
        with patch("services.store.save_config") as save:
            _, window = build_app([], provider=FakeProvider(), settings=other)
            window.close()
            window.deleteLater()
        save.assert_not_called()

    def test_add_from_analysis_immediately_refreshes_the_watchlist_page(self):
        self._individual_result()
        self.window.individual_page.watch_button.click()
        self.assertEqual(self.window.portfolio_page.model.rowCount(), 1)
        self.assertEqual(self.window.portfolio_page.watch_stats._values["自选"].text(), "1")

    def test_watchlist_refresh_accepts_31_but_individual_input_remains_limited(self):
        watch = tuple(WatchItem(f"sh{600000 + i}") for i in range(31))
        self.settings.update(watchlist=watch)
        page = self.window.portfolio_page
        page.refresh_button.click()
        completed = wait_for(self.window.portfolio.batch_finished)
        self.assertTrue(completed)
        self.assertEqual(completed[0][0].success_count, 31)
        self.assertEqual(page.comparison_model.rowCount(), 31)
        self.assertTrue(
            run_batch_analysis(" ".join(w.code for w in watch), self.provider).input_error
        )

    def test_all_result_pages_use_current_tier_and_redecide_without_network(self):
        self.settings.update(watchlist=(WatchItem("sh600000"),))
        self.window.individual_page.tier.set_level(5)
        screener = self.window.screener_page
        screener.screen_button.click()
        self.assertTrue(wait_for(self.window.screener.screen_finished))
        portfolio = self.window.portfolio_page
        portfolio.refresh_button.click()
        self.assertTrue(wait_for(self.window.portfolio.batch_finished))
        for result, measurement in (
            (screener._recommendations[0].result, screener._recommendations[0].measurement),
            (portfolio._outcomes["sh600000"].result, portfolio._outcomes["sh600000"].measurement),
        ):
            self.assertEqual(result, redecide_at_level(measurement, 5))
        calls = list(self.provider.calls)
        self.window.individual_page.tier.set_level(1)
        for result, measurement in (
            (screener._recommendations[0].result, screener._recommendations[0].measurement),
            (portfolio._outcomes["sh600000"].result, portfolio._outcomes["sh600000"].measurement),
        ):
            self.assertEqual(result, redecide_at_level(measurement, 1))
        self.assertEqual(self.provider.calls, calls)

    def test_inflight_results_use_the_latest_tier(self):
        page = self.window.individual_page
        with patch.object(self.window.analysis, "start"):
            page._on_analyze()
        outcome = analyze_symbol(normalize_symbol("600000"), self.provider, 3)
        page._append_row(outcome)
        page.tier.set_level(5)
        self.assertEqual(page._results[0], redecide_at_level(outcome.measurement, 5))
        later = analyze_symbol(normalize_symbol("600001"), self.provider, 3)
        page._append_row(later)
        self.assertEqual(page._results[-1], redecide_at_level(later.measurement, 5))
        page._on_finished(BatchReport(total=2, outcomes=[outcome, later]))
        self.assertEqual(page._results[-1], redecide_at_level(later.measurement, 5))

    def test_capacity_is_rejected_without_silently_losing_saved_items(self):
        watch = tuple(WatchItem(f"sh{600000 + i}") for i in range(100))
        rules = tuple(AlertRule("sh600000", "price", ">=", i + 1) for i in range(100))
        self.settings.update(watchlist=watch, alerts=rules)
        page = self.window.portfolio_page
        page.code_input.setText("600100")
        page.add_button.click()
        alerts = self.window.alerts_page
        alerts.rule_code.setText("600100")
        alerts.rule_threshold.setText("99")
        alerts.add_rule_button.click()
        self.assertEqual(len(self.settings.config.watchlist), 100)
        self.assertEqual(len(self.settings.config.alerts), 100)
        self.assertEqual(store.load_config(self.settings._path), self.settings.config)
        self.assertIn("100", page.status.text())
        self.assertIn("100", alerts.status.text())
        self.assertEqual(page.code_input.text(), "600100")

    def test_batch_watchlist_add_at_capacity_is_not_reported_as_saved(self):
        watch = tuple(WatchItem(f"sh{600001 + i}") for i in range(100))
        self.settings.update(watchlist=watch)
        self._individual_result()
        page = self.window.individual_page
        self.assertEqual(page.add_all_to_watchlist(), 0)
        self.assertEqual(len(self.settings.config.watchlist), 100)
        self.assertIn("100", page.run_status.text())

    def test_failed_save_stays_visible_until_a_later_successful_save(self):
        self.settings.update(watchlist=(WatchItem("sh600000", Decimal("10.00"), 100),))
        page = self.window.portfolio_page
        page._reload_table()
        page.table.setCurrentIndex(page.model.index(0, 0))
        page.cost_input.setText("20")
        with patch("services.store.save_config", return_value=False):
            page.save_button.click()
            self.assertIn("保存失败", page.status.text())
            self.assertNotIn("持仓已更新", page.status.text())
            page._render_comparison()
            self.assertIn("保存失败", page.status.text())
            page.table.setCurrentIndex(page.model.index(0, 0))
            page.remove_button.click()
            self.assertIn("保存失败", page.status.text())
        self.assertEqual(len(store.load_config(self.settings._path).watchlist), 1)
        self.settings.update(capital=Decimal("200000.00"))
        self.assertNotIn("保存失败", page.status.text())
        self.assertEqual(len(store.load_config(self.settings._path).watchlist), 0)

    def test_invalid_nonempty_holding_inputs_preserve_existing_position(self):
        holding = WatchItem("sh600000", Decimal("10.00"), 100)
        page = self.window.portfolio_page
        for action in ("save", "add"):
            for field, invalid in (
                ("cost", "abc"),
                ("cost", "-1"),
                ("cost", "inf"),
                ("shares", "abc"),
                ("shares", "-1"),
                ("shares", "1.5"),
                ("shares", "inf"),
            ):
                with self.subTest(action=action, field=field, invalid=invalid):
                    self.settings.update(watchlist=(holding,))
                    page._reload_table()
                    page.table.setCurrentIndex(page.model.index(0, 0))
                    page.code_input.setText("600000")
                    page.cost_input.setText("10.00")
                    page.shares_input.setText("100")
                    input_widget = getattr(page, f"{field}_input")
                    input_widget.setText(invalid)
                    getattr(page, f"{action}_button").click()
                    self.assertEqual(self.settings.config.watchlist, (holding,))
                    self.assertEqual(store.load_config(self.settings._path).watchlist, (holding,))
                    self.assertEqual(input_widget.text(), invalid)
                    self.assertIn("有效", page.status.text())

    def test_empty_holding_inputs_still_clear_cost_and_shares(self):
        self.settings.update(watchlist=(WatchItem("sh600000", Decimal("10.00"), 100),))
        page = self.window.portfolio_page
        page.table.setCurrentIndex(page.model.index(0, 0))
        page.cost_input.clear()
        page.shares_input.clear()
        page.save_button.click()
        self.assertEqual(self.settings.config.watchlist, (WatchItem("sh600000"),))
        self.assertEqual(store.load_config(self.settings._path).watchlist, (WatchItem("sh600000"),))

    def test_portfolio_reports_input_failure_and_cancelled_completion(self):
        page = self.window.portfolio_page
        page._on_finished(BatchReport(input_error="输入被拒绝"))
        self.assertIn("输入被拒绝", page.status.text())
        page._on_finished(BatchReport(total=3, cancelled=True))
        self.assertIn("停止", page.status.text())
        self.assertIn("0/3", page.status.text())

    def test_removed_watchlist_item_cannot_return_via_a_late_worker_signal(self):
        self.settings.update(watchlist=(WatchItem("sh600000"),))
        page = self.window.portfolio_page
        page._reload_table()
        with patch.object(self.window.portfolio, "start"):
            page.refresh_button.click()
        page.table.setCurrentIndex(page.model.index(0, 0))
        page.remove_button.click()
        outcome = analyze_symbol(normalize_symbol("600000"), self.provider)
        page._on_symbol(outcome)
        page._on_finished(BatchReport(total=1, outcomes=[outcome]))
        self.assertEqual(page.model.rowCount(), 0)
        self.assertEqual(page.comparison_model.rowCount(), 0)

    def test_finished_screener_keeps_the_submitted_strategy_name(self):
        page = self.window.screener_page
        original = get_preset(page.preset_combo.currentData())
        with patch.object(self.window.screener, "start"):
            page.screen_button.click()
        changed = next(i for i, preset in enumerate(PRESETS) if preset.key != original.key)
        page.preset_combo.setCurrentIndex(changed)
        page._on_finished(ScreenReport(total=3, matched=3, recommendations=screen_candidates()))
        self.assertIn(original.name, page.overview.text())
        self.assertNotIn(PRESETS[changed].name, page.overview.text())

    def test_tidy_failure_is_shown_without_escaping_the_action(self):
        page = self.window.individual_page
        page.input.setPlainText("not-a-symbol")
        page.tidy_symbols()
        self.assertEqual(page.input.toPlainText(), "not-a-symbol")
        self.assertIn("输入", page.run_status.text())

    def test_export_failure_is_shown_without_escaping_the_action(self):
        page = self.window.individual_page
        self._individual_result()
        self.assertFalse(page.export_csv_to(self.settings._path.parent))
        self.assertIn("导出失败", page.run_status.text())

    def test_fonts_use_the_token_family_and_fractional_point_size(self):
        tokens = load_tokens()
        self.assertEqual(fonts.resolve_ui_font().font.pointSizeF(), tokens.font_points["body"])
        self.assertNotIn("Consolas", qss.build_qss(tokens))

    def test_self_check_colours_come_from_current_tokens(self):
        tokens = load_tokens()
        html = result_to_html(
            SelfCheckResult(checks=[CheckItem("通过", True, "明细"), CheckItem("失败", False)])
        )
        for key in ("down_green", "up_red", "ink"):
            self.assertIn(tokens.colour(key), html)

    def test_real_app_preserves_the_font_fallback_notice(self):
        fallback = fonts.resolve_ui_font(requested="An Unavailable Review Font")
        with patch("qt_app.main_window.fonts.apply_app_font", return_value=fallback):
            _, window = build_app([], provider=FakeProvider(), settings=temp_settings(self))
        try:
            self.assertIn(fallback.fallback_note, window.statusBar().currentMessage())
        finally:
            window.close()
            window.deleteLater()


if __name__ == "__main__":
    unittest.main()
