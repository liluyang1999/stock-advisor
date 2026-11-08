# 发布就绪检查

本页区分“本地功能可验证”和“已准备好正式分发”，不以历史勾选代替当前证据。2026-11-09 本轮从 `7529c2d` 继续复核；源码验收证据见 EVD-LOOP-021，成品身份以 dist 清单及相同提交的远程运行记录为准。

## 当前核对结果

- PySide6 生产界面、后台计算及离线故障合同已落地；本轮测试结果以 EVD-LOOP-021 为准。
- 当前实现为 onedir；完整交付是应用目录、说明书、清单、SBOM、第三方声明及许可证；应用目录内另有 Python/bootloader 许可和原生二进制清单。
- GPL-3.0 与 LGPL-3.0 正文已经存在，不再把“补正文”列为未完成项。
- 1.1 清单覆盖许可和元数据，拒绝根目录杂文件；本轮补上验收结束前的源码检查，验证期间发生变化也会恢复旧成品。
- `docs/` 保存教材、图片与设计参考，`loop/` 保存工程真源和必要历史证据。历史归档不是当前完成证明。

## 正式发布仍未完成

| 条件 | 当前边界与下一步 |
| --- | --- |
| HG-LICENSE / HG-PACKAGING / HG-RELEASE | 未发现已签署记录；需人确认许可方案、onedir 交付合同和发布决定。 |
| WI-032 / WI-033 / WI-035 | 仍为 verifying；按工作项完成既定合同、传输与视觉人工复核，不能代签。 |
| 需求发布追溯与连续五次全绿 | 普通开发门禁不包含全部发布门禁；`check_traceability.py --release` 必须单独检查，不用历史开发绿灯凑五次。 |
| 依赖完整性与安全复核 | Windows 完整 wheel 哈希锁及原生文件清点已补齐；29 个发行包核对是 2026-10-21 历史证据。本轮重新核对两项运行发行包及 Qt 公告，见下文。静态嵌入第三方组件仍待上游完整 SBOM 审查；现有 CycloneDX 明确仅覆盖两个 Python 运行发行包。 |
| 签名与目标机演练 | 当前 EXE 未签名；本机原生冒烟不是干净目标机升级/回滚验收。 |
| 行情外部依赖 | 历史 2026-10-21 访问结果不作为当前可用性承诺；本轮受控访问另记 EVD-LOOP-021，故障合同通过也不能保证外部服务未来可用。 |

结论：可以继续本地验证和维护，**不能据此宣布正式发布条件已全部满足**。本轮按用户明确授权整合到 main 并同步远程；这不代表代签人工发布条件。

## 如何重跑与理解结果

`python loop/scripts/run_gates.py --strict` 检查八项已启用开发门禁；`python loop/scripts/check_traceability.py --release` 检查发布追溯。构建后在同一环境生成并验证清单，再运行 EXE 自检和原生 GUI。完整步骤见 `architecture/PACKAGING_AND_DEPLOYMENT.md`。

`license_compliance.complete` 当前只反映许可正文是否随附，不是法律审查结论；哈希一致不代表来源可信或已经签名。历史 2026-07-20 勾选快照可用 `git show 57e3d9c:loop/quality/RELEASE_READINESS.md` 查阅，已由本页取代。

## 2026-11-09 运行依赖公告核对

[Qt 官方公告](https://wiki.qt.io/List_of_known_vulnerabilities_in_Qt_products)列出影响 6.12.0 的 CVE-2026-105924（QCborValue 转 JSON）、CVE-2026-111487（Qt3D assimp）、CVE-2026-100140（Qt5Compat XML），修复列为 6.12.1。
当日 [PySide6-Essentials](https://pypi.org/pypi/PySide6-Essentials/json) 与 [shiboken6](https://pypi.org/pypi/shiboken6/json) 的最新可用发行版本仍是 6.12.0，不能把尚未取得的 wheel 写进已验证锁。

应用使用标准库 JSON，不解析 CBOR；源码未使用 QCborValue、Qt3D 或 Qt5Compat，当前交付清单也不含后两者。由此判断目前没有上述公开触发路径；这是基于调用面及打包清单的评估，不是“Qt 没有漏洞”的保证。修复 wheel 可用后仍需更新哈希锁并重跑完整构建、原生验收。完整静态组件 SBOM 与许可签署仍待完成。
