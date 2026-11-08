"""Qt 应用装配与架构边界（REQ-011 / WI-023 / TEST-ARCH-002 / AC-001 / AC-002）。

两件事：
1. **装配**：生产入口把 provider→四个控制器→四个功能页→导航装进主窗，关闭时排空线程池。
2. **边界（TEST-ARCH-002）**：生产源零 tkinter import（AST 静态扫描，不受注释/文档串干扰）；
   核心不 import Qt 的另一半由 G-CORE（check_core_boundaries 的 manifest）逐次门禁强制，
   这里做一次同向复核，两边一致才算迁移干净。
"""

import ast
import sys
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from qt_test_helpers import QtWidgets, qt_app, requires_qt
from test_engine import FakeProvider

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"

if True:
    try:
        from qt_app.app import AppWindow, build_app
    except ImportError:  # pragma: no cover
        AppWindow = build_app = None


def _imported_roots(path: Path) -> set[str]:
    """该文件 import 的顶级包名集合（AST，不看注释/字符串）。"""
    roots: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


@requires_qt
class AppAssemblyTests(unittest.TestCase):
    """装配契约：五页导航齐备、控制器接上、关键功能部件真的挂上了、关闭即排空。"""

    def setUp(self):
        self.app = qt_app()

    def _window(self):
        _app, window = build_app([], provider=FakeProvider())
        self.addCleanup(window.deleteLater)
        return window

    def test_every_feature_page_is_navigable(self):
        window = self._window()
        labels = [window.tabs.tabText(i) for i in range(window.tabs.count())]
        self.assertEqual(
            labels, ["个股分析", "全市场选股", "自选 / 持仓", "条件预警", "个股资金流"]
        )

    def test_sorted_headers_remain_readable_with_shipping_theme(self):
        from qt_app.pages.portfolio_page import COMPARISON_COLUMNS

        window = self._window()
        self.addCleanup(window.close)
        window.resize(1000, 680)
        window.tabs.setCurrentWidget(window.portfolio_page)
        window.show()
        self.app.processEvents()
        table = window.portfolio_page.comparison_table
        header = table.horizontalHeader()
        for index, column in enumerate(COMPARISON_COLUMNS):
            header.sectionClicked.emit(index)
            self.app.processEvents()
            with self.subTest(column=column.title):
                self.assertGreaterEqual(table.columnWidth(index), header.sectionSizeHint(index))

    def test_the_shipped_provider_is_bounded_and_reports_completeness(self):
        """出货 provider 必须是有界传输，并能如实报告全市场分页完整度（REQ-025/026 · WI-033）。

        老 `EastmoneyProvider` 没有 `market_completeness`，而 `workflow._provider_completeness`
        取不到它就默认「完整」——于是后续页失败时，半个市场被当作完整市场拿去排序，REQ-026
        那条「非全市场结果」的警告在出货版里永远不会触发。这条断言把出货合同钉死。
        """
        from ports import Completeness
        from qt_app.app import default_provider

        provider = default_provider()
        for method in ("fetch_quote", "fetch_history", "fetch_market_snapshot", "fetch_fund_flow"):
            self.assertTrue(callable(getattr(provider, method, None)), f"缺少 {method}")
        self.assertTrue(
            callable(getattr(provider, "market_completeness", None)),
            "出货 provider 不报告完整度：REQ-026 的警告将永远不会触发",
        )
        self.assertIsInstance(provider.market_completeness(), Completeness)
        self.assertTrue(callable(getattr(provider, "set_cancel_token", None)), "无法协作取消")

    def test_every_page_has_its_controller_wired(self):
        window = self._window()
        self.assertEqual(len(window.controllers()), len(set(window.controllers())))
        self.assertEqual(len(window.controllers()), 5)
        for controller in window.controllers():
            self.assertFalse(controller.is_running())  # 装配后处于空闲态

    def test_every_delivered_feature_widget_is_actually_reachable(self):
        """部件存在且有测试 ≠ 用户点得到。

        这条守的是一类真实发生过的缺陷：TierSelector / FactorBars / DetailView /
        ComparisonView 四个部件写好了、单测齐全、却从没被挂进任何页面——于是"五档决策强度""证据""
        仓位计算器""横向对比"在交付物里根本不存在，而需求和变更日志都声称它们已交付。单元测试
        直接构造部件，永远发现不了这件事；只有从装好的主窗往下找才能。
        """
        from qt_app.widgets.candlestick_chart import CandlestickChart
        from qt_app.widgets.detail_view import DetailView
        from qt_app.widgets.factor_bars import FactorBars
        from qt_app.widgets.spectrum_strip import SpectrumStrip
        from qt_app.widgets.tier_selector import TierSelector

        window = self._window()
        for widget_type, feature in (
            (TierSelector, "五档决策强度切换（REQ-003）"),
            (FactorBars, "因子拆解证据（REQ-004）"),
            (DetailView, "理由/风险与仓位风控计算器（REQ-004）"),
            (SpectrumStrip, "决策强度光谱对照（REQ-003/REQ-015）"),
            (CandlestickChart, "K 线（REQ-004）"),
        ):
            with self.subTest(feature=feature):
                self.assertTrue(
                    window.findChildren(widget_type),
                    f"{widget_type.__name__} 没有挂进任何页面——{feature} 用户根本点不到",
                )

        # 横向对比不再是一个独立部件：WI-035 把 ComparisonView 并回自选页的十一列对比表，与老
        # Tkinter 版同形。保证不变（用户点得到横向对比），落点从"部件类"换成"那张表的可访问名"。
        named_tables = {
            table.accessibleName() for table in window.findChildren(QtWidgets.QTableView)
        }
        with self.subTest(feature="自选/持仓横向对比（REQ-005）"):
            self.assertIn(
                "自选持仓横向对比表",
                named_tables,
                "横向对比表没有挂进任何页面——自选/持仓横向对比（REQ-005）用户根本点不到",
            )

    def test_disclaimer_is_resident_in_the_shell(self):
        window = self._window()
        self.assertIn("不构成投资建议", window.statusBar().currentMessage())  # REQ-031

    def test_closing_drains_every_controller(self):
        window = self._window()
        window.show()
        window.close()  # closeEvent → 逐个 shutdown（ADR-0003 生命周期）
        for controller in window.controllers():
            self.assertFalse(controller.is_running())

    def test_pending_shutdown_keeps_event_loop_responsive(self):
        from PySide6 import QtCore

        window = self._window()
        window.show()
        controllers = [Mock() for _ in range(5)]
        for controller in controllers:
            controller.shutdown.return_value = False
        heartbeat = []
        with patch.object(window, "controllers", return_value=controllers):
            self.assertFalse(window.close())
            self.assertTrue(window.isVisible())
            self.assertFalse(window.tabs.isEnabled())
            for controller in controllers:
                controller.shutdown.assert_called_once_with(0)
            QtCore.QTimer.singleShot(0, lambda: heartbeat.append(True))
            self.app.processEvents()
            self.assertEqual(heartbeat, [True])
            for controller in controllers:
                controller.shutdown.return_value = True
            self.assertTrue(window.close())
            self.assertFalse(window.isVisible())

    def test_close_finishes_after_real_worker_released_by_gui_event(self):
        from PySide6 import QtCore

        started, released = Event(), Event()

        class HeldWorker(QtCore.QRunnable):
            def run(self):
                started.set()
                released.wait(10)  # Failure guard; the GUI callback normally releases it.

        window = self._window()
        window.show()
        worker = HeldWorker()
        window.analysis._pool.start(worker)
        try:
            self.assertTrue(started.wait(2))
            self.assertFalse(window.close())
            self.assertTrue(window.isVisible())
            loop = QtCore.QEventLoop()
            poll = QtCore.QTimer()
            poll.setInterval(10)
            poll.timeout.connect(lambda: loop.quit() if not window.isVisible() else None)
            guard = QtCore.QTimer()
            guard.setSingleShot(True)
            guard.timeout.connect(loop.quit)
            QtCore.QTimer.singleShot(0, released.set)
            poll.start()
            guard.start(3000)
            loop.exec()
            poll.stop()
            guard.stop()
            self.assertTrue(released.is_set())
            self.assertFalse(window.isVisible())
            self.assertTrue(window.analysis.shutdown(0))
        finally:
            released.set()
            window.analysis.shutdown(1000)
            window.close()

    def test_help_menu_survives_the_assembly(self):
        window = self._window()
        self.assertFalse(window.help_action.shortcut().isEmpty())  # F1 仍可用


class ArchitectureBoundaryTests(unittest.TestCase):
    """TEST-ARCH-002：静态 import 扫描——生产零 tkinter，核心零 Qt。"""

    def test_production_source_imports_no_tkinter(self):
        offenders = sorted(
            str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if "tkinter" in _imported_roots(p)
        )
        self.assertEqual(offenders, [], f"生产源仍 import tkinter：{offenders}")

    def test_entry_points_import_no_tkinter(self):
        for entry in ("main.py", "scripts/build_exe.py"):
            path = PROJECT_ROOT / entry
            if path.exists():
                with self.subTest(entry=entry):
                    self.assertNotIn("tkinter", _imported_roots(path))

    def test_core_domain_imports_no_qt(self):
        # 与 G-CORE 同向复核：领域核心不得依赖任何 GUI 框架。
        core = SRC / "domain"
        offenders = sorted(
            str(p.relative_to(SRC))
            for p in core.rglob("*.py")
            if {"PySide6", "shiboken6", "tkinter"} & _imported_roots(p)
        )
        self.assertEqual(offenders, [], f"核心域引入了 GUI 框架：{offenders}")


if __name__ == "__main__":
    unittest.main()
