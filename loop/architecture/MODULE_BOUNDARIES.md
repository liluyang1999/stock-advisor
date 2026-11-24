# 模块边界

纯核心的机器权威清单为 `core-module-manifest.json`；Markdown 只解释原则，不能另建一份容易漂移的模块列表。

ADR-0007 建立 `domain/`、`data/`、`services/`、`ui/` 四层；当前另有 `qt_app/` 和 `observability/`，ADR-0015 已移除 `stock_advisor/` 包根，各层直接位于 `src/`。`core-module-manifest.json` 须覆盖整个 `domain/`，包含包入口；清单遗漏的新 Python 文件也会使门禁失败。扫平后跨层导入是绝对导入，层名同时列入 `forbidden_import_roots`。`baseline/module-map.json` 是带提交号的迁移快照；当前源码地图见仓库 README。

## 允许依赖

```text
qt_app -> application/workflow -> domain
qt_app -> infrastructure ports/adapters
infrastructure -> domain models
domain -> Python 标准库 only
```

## 禁止依赖

- domain → PySide6/tkinter/urllib/file dialog。
- data_provider → QWidget/session state。
- table model → provider 网络调用。
- worker → QWidget 方法。
- store parser → QSettings/Qt 类型。
- chart geometry → QPainter。

## 端口

下列是架构角色；当前实现通过 `services/workflow.py` 的 provider Protocol 与 `ports.py` 的传输合同隔离取数，配置由 `services/store.py` 和 `qt_app/settings.py` 管理。它们不表示源码中已经存在同名的 ConfigStore、Clock、TaskScheduler 或集中 SessionState 类。

- `MarketDataProvider`：quote/history/market_snapshot/fund_flow。
- `ConfigStore`：load/save，返回结构化错误而非弹窗。
- `Clock`：当前时间/交易日判断，测试可替换。
- `TaskScheduler`：提交、取消、进度和完成信号。
- `NotificationSink`：UI 横幅/声音；领域预警只返回事件。

## 跨边界数据

- 使用 frozen dataclass、tuple、Mapping 或明确 DTO。
- 不跨线程传递 QWidget、QPixmap、QPainter 或可变共享容器。
- 仅有 `@dataclass(frozen=True)` 不代表深度不可变；内部 list/dict 必须在边界冻结或防御性复制。
- 大历史数据可只读共享或复制摘要；所有权必须记录。

## 架构检查

- 依据机器清单静态扫描核心模块，不得出现 `PySide6`、`tkinter`、`urllib`、文件系统或进程 API。
- 测试中 provider 使用 FakeProvider，不访问公网。
- UI 层网络调用计数必须为 0。
- QAbstractItemModel 只读数据来自 SessionState/presenter。
