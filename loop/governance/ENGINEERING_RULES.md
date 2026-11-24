# 工程规则

## 规格与范围

1. 每项实现必须关联 `REQ-*`、`AC-*` 和 `WI-*`。
2. 高成本或难回滚选择先写 ADR。
3. 变更只解决当前工作项，不顺手重构无关模块。
4. 按当前用户授权和工作项范围修改；初始化时仅写 `loop/` 的限制是历史范围，不代表当前仍禁止已授权的产品维护。

## 代码与架构

1. 领域对象优先不可变、精确类型、纯函数。
2. Qt 只允许进入 bootstrap、presentation、controller、worker adapter 和 widgets。
3. `data/` 是网络边界；生产由 `bounded_adapter.py` / `bounded_transport.py` 接入，`data_provider.py` 保留解析与兼容 provider。解析保持纯函数。
4. `store.py` 保持原子写入和测试配置隔离。
5. 不能把旧 `app.py` 逐行翻译成单个巨大 Qt 类。
6. 后台任务使用显式 signals、取消令牌和 generation id；过期结果丢弃。
7. 捕获异常时保留上下文；不得静默吞错。

## 数值与数据

1. 外部输入在边界验证；NaN/Inf 不得穿透到用户输出。
2. 中间计算保留精度，展示层才舍入。
3. 每个指标有单位、范围、样本要求和缺失语义。
4. 排序必须确定；重复运行结果一致。
5. 资金流独立失败，不进入核心决策。

## UI

1. `QApplication` 统一设置 Microsoft YaHei；禁止局部任意字体。
2. 原生标题栏只保留一次图标和“股市锦囊”，内容区不重复身份。
3. 决策强度五档和摘要整体居中；控件尺寸、间距和对齐使用 token。
4. 红绿同时配文字/符号，不仅依赖颜色。
5. 所有主操作有可见焦点、tooltip 和 accessibleName。

## 测试与证据

1. Bug 修复先有复现测试。
2. 禁止删除、跳过或放宽测试只为变绿；唯一例外是已批准豁免——见下条与 `governance/DEFINITION_OF_DONE.md`"验证"一节"0 未批准 skip"的精确定义，两处对同一机制的表述必须保持一致，不得各自漂移。
3. **豁免（waiver）机制**：需要跳过某个必需测试或门禁时，必须先在 `registers/waivers.jsonl` 登记一行豁免记录（schema：`schemas/waiver.schema.json`；字段模板：`templates/waiver-record.json`），至少包含 `gate_or_requirement`（跳过对象）、`reason`（原因）、`risk`（跳过后的风险）、`owner`（负责跟踪/复核者）、`approved_by`（批准者，反映 `SCOPE_AND_AUTHORITY.md` 的人工门禁要求）、`expires_at`（到期日）与 `status`。到期（`expires_at` 已过）或 `status` 不为 `active` 的记录不再构成"已批准"，对应的 skip 自动退回"未批准"状态，必须先修复或重新走批准流程续期，不能靠一次批准无限期免检。未登记豁免的任何 skip 一律视为违反本条第 2 款。
4. PR 不访问公网；使用 FakeProvider 和固定载荷。
5. PySide6 迁移需替代每个 Tk 行为合同，不能只追求测试总数。
6. 命令、退出码、环境和产物路径进入证据索引。
7. 实现者不能独立批准自己的变更。

## 依赖与发布

1. 运行、开发、构建依赖分类并精确锁定。
2. 新依赖先评估许可证、体积、维护性、安全和回滚。
3. 发布只从干净、锁定环境构建。
4. 任何发布、推送、合并或外部写入都要人工门禁。

