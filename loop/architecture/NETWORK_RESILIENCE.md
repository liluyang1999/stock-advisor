# 网络韧性与防御

## 边界

`data/` 是网络边界。生产由 `bounded_adapter.py` 适配 `bounded_transport.py` 的 urllib 传输；`data_provider.py` 保留纯解析函数与兼容 provider。UI、table model、领域计算不得构造 URL 或解析 payload。

目标 Qt 传输遵循 ADR-0003：`NetworkWorker(QObject)` 驻留专用 `QThread` 事件循环，并在线程启动后创建一个 `QNetworkAccessManager`。manager、reply 与 deadline timer 同线程；命令从 controller 经 queued signal 进入。受限响应复制为 bytes 后调用纯解析器，reply 始终 `deleteLater()`。迁移期同步 urllib provider 可由 QThreadPool 有界包装，但只实现同一 port，不进入 GUI 或领域层。

生产有界传输按操作设置默认 deadline 和单次响应上限，合同测试逐项核对 `config.json.network_policy`。应用不读取工程配置文件。单次 socket 超时默认上限 8 秒，多源及翻页共用操作预算。现有 urllib 在阻塞系统调用期间只能等待返回或 socket 超时，无法保证绝对墙钟上限。独立 Qt 原型的回环验证不能代替生产接线。

## 生产默认请求预算

| 操作 | 总 deadline |
|---|---:|
| 实时报价 | 12s |
| 历史日线 | 20s |
| 全市场快照 | 30s |
| 资金流 | 12s |

deadline 覆盖所有重试和备用源，不允许每个源重新获得完整预算。连接和读取分开设限仍是目标。显式传入的 deadline 优先于 provider 默认值。

## 目标重试策略

生产目前使用有限备用源，尚未按状态码实现全部退避、Retry-After 和熔断策略。当前测试要求部分网络错误可换源，TLS 失败也可能转至另一来源，证书校验始终开启。

- 只重试幂等 GET 和明确瞬时错误。
- 最多 3 次，指数/递增退避 + 20% 随机抖动。
- 尊重 `Retry-After`，但不得超过总 deadline。
- 4xx 参数/权限/解析合同错误不盲重试。
- 用户取消或 generation 过期立即停止发新请求。

## 生产响应上限与目标并发、熔断

- 每 host 同时最多 4 个请求，全局最多 8 个；用户主任务优先于预警轮询。
- 同一来源连续 5 次可恢复失败时隔离 30 秒，半开仅放行 1 个探测；资金流通道单独计数，不拖累核心行情。
- 生产 quote/history/market snapshot/fund flow 每次响应上限分别为 2/8/32/4 MiB；超限立即失败，不重试同一内容。
- 只重试 408、425、429、可恢复 5xx 和瞬时连接错误；TLS、校验、解析、内容超限与用户取消不重试。
- 目标数值以 `loop/config.json.network_policy` 为唯一机器配置；当前运行常量仍在传输实现中，两者的未完成差异见上文。

## 验证

生产的两个 urllib 入口使用线程内专属 opener。拒绝跟随重定向，防止降级和跳转前的无界读取。备用报价只接受证券身份一致的单条新浪赋值。

响应必须验证：

- HTTP 状态、Content-Type、最大长度。
- JSON 可解析、顶层结构、必需字段、数值范围。
- source、fetched_at、市场/代码一致性。
- 分页预计总数、实际条数、重复和缺页。
- `"-"`/空/负 PE/非有限的正确语义。

## 数据源策略

- 实时报价：东方财富 → 新浪。
- 历史：东方财富 → 新浪 → 腾讯前复权 → 腾讯普通。
- 全市场：东方财富 clist，对等主机 fallback；市场号以 f13 为准。
- 北交所 `920xxx` 必须有契约测试。
- 资金流优先 push2his 历史主机，按需取至少五条日线，并核对来源提供的证券身份。它是独立、可失败的通道。

## 完整度

统一 envelope：`source, fetched_at, complete, stale, expected_count, received_count, fallback_chain, errors`。

- 核心 quote 不完整：失败。
- history 失败：允许显式保守降级。
- market snapshot 默认拒绝不完整结果。勾选「允许部分市场」重跑后，允许对可用部分排名。两条路径均显示覆盖范围。
- fund flow 失败：显示稍后重试，不污染核心分数。

## 故障矩阵

DNS、TLS、连接/读取超时、429、5xx、断连、空响应、HTML 冒充 JSON、截断 JSON、过大响应、字段漂移、乱序、重复、分页中断、迟到结果、取消。

目标错误分类以 `OBSERVABILITY.md` 的“错误分类（error_class）”为准：连接、TLS、超时与 HTTP 故障属 network；HTML 冒充 JSON、截断 JSON、字段与分页合同问题属 parse。当前传输的异常映射仍应逐个对照测试，不能把一组故障笼统称为同一类别。

PR 测试全部离线；定时 live canary 仅发现上游变化，不作为正确性唯一证据。

## 目标 Qt 传输生命周期故障合同

以下约束针对尚未切入生产的 QNetworkAccessManager；当前 QThreadPool 协作取消与异步排空见 `CONCURRENCY_AND_CANCELLATION.md`，不宣称已经具备 reply.abort 的即时中断能力。

- manager 不得在存在活动 reply 时移动线程。
- abort、timeout、TLS/redirect 拒绝、窗口关闭与应用退出均必须释放 reply/timer。
- shutdown 顺序为拒绝新命令 → 取消/abort → `quit()` → 有限 `wait()`；禁止无限等待或 `terminate()`。
- 大响应解析不在 GUI 线程；迟到回调必须通过 task_id/generation 丢弃。
