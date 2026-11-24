# 质量门禁

## 当前门禁与证据

机器定义以 `quality-gates.json` 为准。`python loop/scripts/run_gates.py --strict` 默认执行八项开发门禁：G-LOOP、G-FORMAT、G-LINT、G-TYPE、G-CORE、G-COVERAGE、G-SECURITY、G-SURFACE；工具缺失导致的 SKIP 在严格模式下算失败。

测试数量与覆盖率取本次实跑证据及 `state/current.json`、`state/metrics.json`、`quality/convergence.json` 中带日期的记录。449 tests / 45.052s 是 2026-07-10 的迁移起点，保留在 `baseline/test-baseline.json`，不能用作当前结果。工具接入史见 `TOOLCHAIN_BASELINE.md`。

开发门禁全绿不等于完整发布门禁通过。G-TRACE 默认排除，需显式执行发布追溯；禁用或没有执行命令的发布门禁、Windows 人工验收及签署仍须补齐，见 `RELEASE_READINESS.md`。

## 门禁顺序

1. **G-LOOP**：loop JSON/schema、追溯、精确状态渲染、backlog 投影、核心边界与控制脚本一致。
2. **G-FORMAT**：Ruff format 0 差异。
3. **G-LINT**：Ruff 0 错误、0 未批准 warning。
4. **G-TYPE**：pyright（basic）0 错误；可分阶段但发布全包。
5. **G-CORE**：纯逻辑/现有全量测试 100% 通过。
6. **G-COVERAGE**：由 unittest 收集全生产源码覆盖率、输出 `build/coverage.json`，再由 `check_coverage.py` 逐项检查整体、核心与 Qt controller 的语句/分支六个阈值；真源为 `quality/convergence.json.coverage`，合并覆盖率不能代替逐维度门槛。
7. **G-NUMERIC**：黄金向量、性质、前视、确定性。
8. **G-NETWORK**：parser、deadline、fault matrix、无伪造 fallback。
9. **G-WORKFLOW**：FakeProvider 集成、部分失败/停止。
10. **G-QT-MODEL**：QAbstractItemModelTester、排序/过滤/增量。
11. **G-QT-GUI**：offscreen 交互、signals、取消/迟到/销毁。
12. **G-VISUAL**：Windows DPI/字体/视觉状态矩阵（offscreen 证据不能替代真实 Windows 视觉验证）。
13. **G-PERF**：启动、RSS、event P95、5000 行表格、图表。
14. **G-SECURITY**：当前自动执行 CSV/剪贴板导出注入与披露测试；依赖漏洞、路径与日志脱敏仍按各自审查合同核验，不能由这两个测试套件的通过推断。
15. **G-LICENSE**：PySide6/Qt/PyInstaller/SBOM/NOTICE 人工复核。
16. **G-BUILD**：clean PyInstaller、dist 清单、插件/资源。
17. **G-EXE**：EXE self-test + Windows 冒烟。
18. **G-TRACE**：REQ/AC/WI/TEST/EVD 100% 追溯。
19. **G-RELEASE**：连续 5 次全绿 + HG-RELEASE。
20. **G-SURFACE**：需求能力面分类完整，声明的用户能力从装配后的主窗口可达。

每个门禁对象在 `quality-gates.json` 中携带 `owning_work_item`。G-FORMAT/G-LINT/G-TYPE/G-COVERAGE 已启用，归属 WI-000；工具配置统一在根 `pyproject.toml`。上表列出全部门禁合同，不表示默认运行器已经执行了每一项；实际选择以 `enabled` 和运行器的发布阶段过滤为准。CI 另有隔离打包和无源码消费端 job，仍不替代人工发布批准。

门禁子进程使用运行器自身的 Python 解释器。显式 `--gate` 选择即使对象默认禁用也执行并计入失败；未知 ID 或空选择是调用错误。只有明确的 `--report-only` 才将所选门禁结果作为信息报告，不能拿它作验收绿灯。

unittest 即使退出 0，若最终报告 `OK (skipped=N)` 且 N 非零，门禁仍判为失败；经 coverage 运行的 unittest 也遵循同一零跳过合同。

## 硬指标

- 必需测试：100% pass，0 failure/error，0 未批准 skip。
- 全生产代码行覆盖 ≥90%、分支 ≥85%。
- 核心模块行覆盖 ≥95%、分支 ≥90%。
- Qt controller/model/presenter 目标为行 ≥90%、分支 ≥85%；当前机器覆盖率门禁单独统计 controllers，尚未独立统计 model/presenter。
- P0/P1/P2 开放缺陷 = 0。
- `fabricated_fallbacks = 0`、`late_result_overwrites = 0`。
- 需求追溯和证据覆盖 = 100%。
- 免责声明在关键结果/导出覆盖 = 100%。

## 证据规则

每次运行保存 command、cwd、environment、commit、dirty、start/end、exit_code、summary、artifact hash、verifier。未保存原始报告时不得声称达到覆盖率或性能。

完整机器定义见 `quality-gates.json`。
