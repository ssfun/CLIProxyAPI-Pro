# 通用能力收敛契约

## 基线字段

本表记录通用能力收敛所用的正式版源码。历史验证记录保留原始版本和结果。

| 字段 | Core | Management |
| --- | --- | --- |
| `last_reviewed_upstream_ref` | v8.1.40 / `d7cf8b619c3f817540e4b9ec5761bf1eec1cf7b2` | v1.29.9 / `98adea3111c90721ad458d7c9b547376e2829b9e` |
| `last_validated_upstream_ref` | v8.1.40 / `d7cf8b619c3f817540e4b9ec5761bf1eec1cf7b2` | v1.29.9 / `98adea3111c90721ad458d7c9b547376e2829b9e` |
| `actual_build_upstream_sha` | 读取每次 Core 构建的 `CORE_SHA` / `CLIPROXY_COMMIT` | 读取每次 Management 构建的 `MANAGEMENT_SHA` |

`actual_build_upstream_sha` 是产物属性，不是仓库固定版本。CI 的
`validation-state.json` 保存 `head_sha`、`core_sha`、`management_sha` 及配对的
Management 资产摘要；只有对应验证成功的记录才是 hosted 验证证据。
本地验证必须保存精确输入 SHA、命令、退出码和 E2E receipt；不能据此宣称已经发布。
修改面清单中的版本仅说明清单核对输入；归属表的历史批次版本不是最新构建版本。

## 已收敛的算法和状态

| 能力 / 上游文件与符号 | Pro 剩余差异 | 退役后继续执行的验证 |
| --- | --- | --- |
| `internal/runtime/executor/helps/plugin_executor_usage.go`: `ParsePluginExecutorResponseUsage`, `ObservePluginExecutorStreamUsage` | 保留 `pluginhost/plugin_executor_usage.go` 的转换后发布时点、失败状态、响应头上下文、空流错误和模型观察；不维护协议分派、JSON 提取或字段枚举 | `plugin-responses-usage-scenarios.md`；生成树 `go test ./internal/pluginhost ./internal/runtime/executor/helps`；真实服务器 `e2e/v8-usage-http/run.py` |
| `internal/runtime/executor/helps/usage_helpers.go`: `StreamUsageBuffer.ObserveClaudeStream`, `ObserveMergedStreamUsage`, `MergeStreamUsageDetail` | 删除 Pro `ObserveClaude`；保留 `prepareUsageRecordForPublish` 同步结算和最终请求模型观察 | `go test ./internal/runtime/executor/helps ./internal/runtime/executor`；`e2e/v8-claude-usage-http/run.py`；缓存首事件保留、错误前用量和取消终态断言不能随方法删除 |
| `src/services/api/client.ts` 的 `connectionRevision` 与 `captureConnection` | v1.29.9 原生请求向调用方返回原结果，由上游屏蔽旧会话事件。Pro 请求绑定连接版本，切换时取消，排队写入在发送前拦截。 | `managementClientV8.test.ts`、`legacyBackendProbe.test.ts`、`apiClientConnectionIsolation.test.ts`、`proManagementTransport.test.ts` 覆盖 A→B→A、迟到的成功与 401、主动取消和排队切换 |

非流式 Responses 同时存在两处用量时，选择顺序由上游解析器负责（有效嵌套用量优先）；不再承诺旧 Pro 的顶层优先。结构化字段也由上游识别。无用量请求仍必须完成一次成功或失败发布，不能因解析结果为空跳过同步结算和终态记录。
生产流式适配器此前已直接调用上游 helper，本轮删除的是残留辅助分支；该分支也交付完整 chunk，由上游遍历事件，不再截取第一条 JSON。
TTFT 继续调用原生 `ObservePluginExecutorStreamTTFT`，不得在收敛时覆盖上游直接插件路由的修正。

## 仍保留的通用补丁与退出门槛

下列验证必须先在**不含对应补丁的干净上游**通过，再删除补丁并在 Pro 生成树复验。
“存在同名 API”不构成等价证据。每次退役记录精确 SHA 和 red/green artifact。

| 上游对应位置 / 符号 | Pro 剩余差异 / 无补丁验收条件 | 删除后保留的验证 |
| --- | --- | --- |
| `sdk/cliproxy/usage`: `Manager.Publish`, `RegisterNamed`；helps 用量发布 | 异步分发不替代发布前同步 API key 配额结算；注册者身份和旧 owner 恢复语义须一致 | `quota-retained-usage-patch-scenarios.md`、用量 HTTP receipt 与 API key policy runtime smoke；结算次数和失败记录均检查 |
| `internal/runtime/executor/codex_websockets_errors.go`: Retry-After 错误帧处理 | 连接数限制且含有效 Retry-After 时，header 优先于零秒 fallback；常规 HTTP、图片和握手已交还上游 | executor 包的 `TestCodexRetryAfter*`；有效/无效头、HTTP-date、原生 reset、非 429 |
| helps 请求模型观察与 executor 发出请求边界 | 最终实际 HTTP/帧模型审计，不以别名或响应 model 代替 | executor/helps 模型审计测试、插件模型测试及 HTTP usage receipt |
| `src/components/ui/Modal.tsx`、`ConfirmationModal.tsx`、scroll lock | 覆盖层栈、异步关闭生命周期、确认队列和嵌套锁；上游焦点/Escape 支持不等价 | Management 原生及 Pro modal/confirmation 测试，嵌套关闭、卸载和焦点恢复 |
| `internal/pluginhost/host_test.go`: `reconfigureOnce` 测试局部变量 | `pluginhost_unused_once.patch` 仅移除无用 copylock；v8.1.40 仍需要；上游移除或改正后退役 | `core.sh` 对 candidate/clean baseline 同样应用 fixture，反向检查和 `go vet`；漂移必须失败 |

额度持久化、认证身份隔离、账号/密钥策略、SQLite 统计备份与动态代理控制仍有独立业务语义；本轮不为这些模块声明新的退役完成状态。具体分组继续遵守 `PATCH_MAINTENANCE.md` 和 `v8-capability-ownership.md`。

## 已退役能力禁止重新接管

原生可视化配置核心、凭据基础 API、额度批量加载、完整 transport 构造、Claude 通用失败发布和常规 HTTP Retry-After 均由上游承担。修复新问题时先给出具体失败输入与上游缺口，再添加最小接线；不得重新复制整个算法或函数。

## 当前退役边界（2026-12-29）

- 启动补装调用上游 `pluginstore.discoverCurrentPluginFiles` 和 `validPluginID`。识别根目录与当前平台目录中的普通及带版本文件。宿主不会加载的 CPU 变体目录不再阻止补装，不移动或删除旧文件。保留启用判断、多源冲突处理和超时控制。
- 文件列表复用 `extractCodexIDTokenClaims`。模型观察和中断事件使用上游 `ojson`，保留完整字符串检查。Codex 的通用服务档位表由上游测试覆盖，保留 Chat 的带空格大写 ULTRAFAST 场景。
- 流回调文件恢复为上游原文。旧改写只增加局部变量，对 JSON 和 V2 的编码错误都没有清理作用。本次未注入编码失败，不能据此推断失败路径已被覆盖。
- API 调用沿用 SDK 的账号跟踪重定向策略，目录过滤沿用发布包，流式执行保留原生尝试标记和交付确认。删除旧版 Home 终态测试补丁，原生即时失败与下一次重新分派测试继续执行。
- 管理端沿用原生排序、连接版本和系统版本按钮。Pro 仅追加套餐及配额排序、管理请求取消和独立更新按钮。普通配额卡片保留 Codex/Claude 分支，显示历史 Claude 用量的卡片保留 Claude 专用内容。

### 配置恢复及验证同步（基于 Pro `cdfc3e9`）

- Core v8.1.40 的配置恢复增加 `config_v8.go`，共 100 个修改文件。只处理运行中磁盘配置被改坏的情况。请求体、并发写入、别名、其余文档和修复结果仍需验证。通过 `scripts/validation/e2e/v8-config-http/run.py` 重放真实配置文件和管理 HTTP 请求。
- Management v1.29.9 增加保存预览和配置通知两处接线，共 42 个修改文件。新场景走重置、编辑、差异生成、字段级请求和回读，禁止在视觉编辑中回退到全文件覆盖。
- 对上游和候选树对称应用取消及清理测试补丁。流测试等待首个有效载荷，插件测试等待清理完成钩子，不降低失败、冷却、卸载次数和忙碌状态断言。

### 前次本地验证（2026-12-29）

工作区以 Pro `5bb8e4d` 为基础，包含本轮未提交变更。以下版本字段只记录本地验证。未更新远端验证状态。

- `bash scripts/validation/repo.sh` 启用必需工具后通过 230 项测试及静态检查。
- Core 使用 Go 1.26.10，在干净源码上运行 `VALIDATION_STATICCHECK=1 VALIDATION_RACE=1 VALIDATION_INSPECTION_E2E=1 bash scripts/validation/core.sh <checkout> <models.json>`。99 个上游文件符合清单，候选测试、两种构建、历史用量、额度恢复及巡检 HTTP 验证通过。最终生成器重新执行预检、回放、依赖整理和测试补丁后，源码与上述验证树逐文件相同。使用该树另行构建并运行 `scripts/validation/e2e/v8-usage-http` 和 `v8-claude-usage-http`，分别通过 5 和 10 个场景。
- Management 使用 `bash cliproxyapi-pro-management/e2e/connection-revision/run.sh <checkout> <artifact-dir>`。40 个上游文件符合清单，重放哈希一致。Bun 通过 2,993 项，跳过 17 项，强制 signal 回退通过 15 项。类型检查、零警告 lint 和生产构建通过。模型发现清理、YAML 复杂键、Vite 配置、Bun 样式模块及登录地址探测五处诊断已消除，额外验证了 Vite 原生配置加载。另含 6 项 YAML 锚点、别名和复杂键回归，覆盖无效规则拦截与修正后重新加载。本轮未运行浏览器验收。

## 历史验证证据（2026-11-05）

变更基于 Pro `66717c08191dd2246fde7b0dfb1ba0cfbd7eddee` 的未提交工作区；不能仅凭该提交号复现本轮变更，需同时保留工作区 diff / 文件摘要。

- 仓库：`bash scripts/validation/repo.sh`，189 项检查通过；本地日志 `/private/tmp/pro-convergence-repo-validation.log`。
- Management：精确 v1.27.2 重放，41 个原生文件修改面与重复应用 diff hash 一致；124 项 Python、2,268 项 Bun、18 项传输/元数据和 7 项 signal fallback 测试通过，lint、类型检查与构建通过。复现入口 `cliproxyapi-pro-management/e2e/connection-revision/run.sh`；本地日志和 SHA256SUMS 在 `/private/tmp/management-connection-revision-artifacts`。这是传输集成验证，不是浏览器 E2E。生成树 `add -N` 后暴露的 `maskSensitiveText.ts` 末尾空行是既有 overlay 内容，本轮未改动。
- Core 完整验证：`VALIDATION_STATICCHECK=1 VALIDATION_RACE=1 VALIDATION_INSPECTION_E2E=1 VALIDATION_RELEASE_HTTP_GATES=1 bash scripts/validation/core.sh <clean-upstream> <models.json>` 返回 0；补丁失败原子性、101 文件修改面、重复应用保护、staticcheck、vet、CGO/non-CGO 构建、积分恢复与 20 步巡检 E2E 通过。candidate 与独立 clean baseline 各 6 个相同失败事件（OAuth 测试清理 race、Claude allocation 阈值），新增失败为 0；没有降低阈值或跳过测试。models SHA `26f77650ca9f30630f244989ad47962c2ef02b33`。精确命令/源码摘要在 `/private/tmp/pro-core-parser-convergence/inputs.json`，完整摘要在 `final-validation/summary.md`。
- Core 实际服务器：`e2e/v8-usage-http/run.py` 5/5 和 `e2e/v8-claude-usage-http/run.py` 10/10；receipt、SQLite 行、请求响应及配置位于 `/private/tmp/pro-core-parser-convergence/{usage-http,claude-http}`，二进制 SHA256 为 `05f74d90bb83c2f07fa94a8d9870b1cdeef51a8220a09af6592489e8c0469731`。

本地临时目录是本次证据位置，不是版本库持久资产；复验使用仓库中的运行入口生成新的产物目录。本轮没有推送或发布，不推进 hosted validation-state。


## 监听器与复验来源收尾（2026-11-05）

基于已推送的 `77b82eb1ccb3eba2e0497b7b8abf70cbdedc58d3`，本轮只修复 Management signal fallback 清理与独立 runner 来源记录。fallback 在任一来源 abort 时同步解绑，在每个请求自己的 `finally` 中幂等清理，覆盖成功、Axios 错误、普通 adapter/transform 错误以及无 config 的排队拒绝。连接 revision 与旧响应保护继续保留。

旧实现先复现 7 个清理失败；修复后强制 fallback 15/15，通过常规 `management.sh` 和独立 runner 中的共享 preload 持续验证。精确 Management v1.27.2 重放及幂等通过，常规 Bun 2,268 项通过（8 个 fallback 专项在普通运行中跳过、在强制运行中执行），lint、类型检查和构建通过；仓库检查 189 项通过。Core 未改动，本轮未重跑 Core，也不将之前的基线比较表述为零失败。

完整 runner 返回 0，产物在 `/private/tmp/management-cleanup-final2-artifacts`，包含 `inputs.json`、二进制差异快照、untracked 定制文件、命令日志及 SHA256SUMS。来源哈希范围显式限制为 Management 和 validation 输入；dirty 标记覆盖整个 Pro 工作区。产物目录必须为空且不能覆盖 Git 跟踪的输入目录。临时 Git 集成验证覆盖 clean/staged/unstaged/untracked、忽略文件、参数转义及不安全产物目录拒绝。以上为本地传输集成和构建证据，不是浏览器 E2E 或新的 hosted 验证；本轮未提交、推送或发布。
