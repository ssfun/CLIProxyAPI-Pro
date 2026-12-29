# Pro 定制维护边界

维护来源是 Core `patches/sources`、独立补丁文件，以及 Management `overlay`。生成后的 upstream 树仅用于验证。静态业务模块保留在当前进程中；不为目录拆分引入新的插件协议。

## 上游版本范围

Core 和 Management 生成器各自只适配最新正式发布的源码布局。新版本到达时，在精确提交上替换旧锚点、重放定制并核对修改清单。遇到未知结构应在写盘前报错。历史构建复现使用对应时期的 Pro 提交及其上游输入。此约定只约束构建输入，现有管理 API、配置、插件数据及备份的运行时兼容性继续保留。

## 基线与验证证据

当前维护契约见 [`upstream-convergence-contract.md`](scripts/validation/upstream-convergence-contract.md)。分别记录 `last_reviewed_upstream_ref`、`last_validated_upstream_ref` 和 `actual_build_upstream_sha`；清单注释仅表示修改面审查输入，不代表构建或发布状态。以下带版本的小节是历史记录，不覆盖当前契约。只有完成规定验证并保存证据后才推进 validated 字段；构建 SHA 从该次构建输入读取，不能由最新 release 推断。

## 补丁用途与退出条件

精确文件清单由 `scripts/validation/contracts/*-upstream-modified-files.txt` 维护。以下分组覆盖该清单中的宿主注入职责；同一宿主文件可能承载多个分组。

| 分组 | 维护入口 | 保留原因 | 删除或缩小条件 |
| --- | --- | --- | --- |
| 启动、配置、管理 API | Core generator；`pro/app`、`pro_management_runtime.go` | 组合 Pro 生命周期并复用管理认证 | upstream 提供等价生命周期和管理路由注册点后，保留模块实现，只替换注入 |
| 请求执行、协议转换 | generator；`runtime/executor`、`translator` sources | 错误语义、取消、用量与协议兼容 | upstream 同一执行路径已包含等价行为，完整 executor / translator 测试证明可删 |
| 账号、调度和请求策略 | `auth_runtime_state.go`、`auth_account_policy.go`、`pro/apikeypolicy` | 状态恢复、请求授权及调度约束 | upstream 能覆盖请求、模型列表、热更新全部入口，并保持已有数据语义 |
| 配额与账号巡检 | `account_inspection_*.go`、`plugin_quota_*.go`、`pro/quota` | 内建账号操作和历史配额适配 | 新宿主钩子覆盖刷新、删除、状态更新和账号绑定 HTTP 后逐条迁移 |
| 存储、统计与备份 | `pro/observability`、`pro/storage`、`pro/backup`、`pro/state` | SQLite、NDJSON 和运行状态一致性 | 兼容读取、恢复事务和在途请求一致性通过验证后，才删除旧适配；不自动删除历史数据 |
| 插件宿主扩展 | generator；`pluginhost`、`pluginstore`、SDK ABI/API | 已有外部插件使用的通用宿主能力 | upstream ABI/API 提供等价能力且现有调用者验证通过 |
| 管理界面集成 | `apply_customizations.py`、模块 manifest、`overlay` | 路由、导航、认证卡片和原生 UI 扩展 | upstream 原生提供同等扩展点或功能后，删除对应定制与过期结构断言 |
| 产物与发布 | Dockerfile、entrypoint、workflows | 可重复构建、平台产物和面板更新 | 上游产物覆盖 Pro 功能及发布契约后逐项简化 |

## 修改与验证要求

1. 每项新补丁在提交说明中写明对应分组、具体触发问题和退出条件。业务逻辑优先进入现有模块，generator 只保留确有必要的注入；避免另建补丁注册框架。
2. 在最新 upstream release 的精确 SHA 上回放。更新文件清单的基线注释；范围变化必须逐文件解释，不能靠扩大白名单绕过漂移。
3. `scripts/validation/repo.sh` 检查结构契约；Management 完成测试、lint、类型检查、构建及重复应用验证；Core 完成受影响包测试、race、补丁失败原子性与构建。
4. Core executor 验证运行整个包。源码字符串断言只守护注入点，不能代替取消、错误、慢响应和恢复行为测试。
5. 前端后台轮询从请求完成后计时；旧响应不得覆盖新连接、手动刷新或成功写入后的状态。保留旧数据时显示更新时间和刷新失败状态。
6. 监控全历史/近期概览在当前连接内缓存最多 60 秒，显示独立更新时间；手动刷新、数据 generation 变化和跨日会重新查询。趋势保留短周期增量触发刷新。继续使用 SQLite，先测量查询成本再增加存储设施。
7. 账号策略内部消费版本化 `quota.PlanEvidence`；历史卡片缓存只在读取适配边界解码。现有缓存选择优先级、SQLite 内容与备份格式不变，新增业务字段须验证 legacy 与标准化证据得到相同套餐判定。

### 额度保护恢复

巡检额度限制由 `pro/routing/quota_protection.go` 定义；`auth/pro_quota_protection.go` 负责 SQLite 状态和按来源版本校验，Management `quota_recovery.go` 负责定向复查。`routing_policy.go` 合成上游冷却和巡检保护，并提供定向检查与按来源、模型、版本解除的恢复入口；不写入 `routing:` 平行保护或接管 `disabled`。固定账号检查复用 upstream 结果处理，`pinned_execution.go` 的结果身份保护防止旧探测覆盖替换账号。复用 upstream selector/scheduler 的阻塞评估、冷却到期重新选择以及现有账号策略刷新入口，不修改优先级、权重或轮询算法。退出条件是 upstream 提供带来源隔离、持久化、阈值复查及凭据版本保护的等价接口；届时迁移状态后删除对应接入点。旧的无归属禁用状态不得批量自动启用。

巡检错误仅作为观测保存，不写入原生调度错误；行政启用不解除额度保护或已有不可用状态。手动解除只更新限制字段，健康结论必须来自新探测。后台恢复失败推进退避，持久化失败时用按保护版本绑定的临时退避避免队列饥饿。管理端检查共享 55 秒总时限，返回阶段结果和最新限制；前端无论成功、失败或超时都重新读取看板。定向真实请求携带管理层观察的账号身份，并在准备和发送前复核，继续保留结果回写的身份与限制指纹保护。

Core 验证对 candidate 和 clean baseline 同样应用 `codex_live_media_loopback.patch`：仅将同进程 WebRTC 桥接测试的四个节点限制到回环 ICE 候选，保留真实音频、文本和二进制通道断言；不修改生产网络配置、不跳过测试。上游测试自行隔离主机网络接口后移除该 fixture；补丁漂移必须显式失败。

### Core v8.1.40 and Management v1.29.9 replacement repair

For a running server with an invalid on-disk replacement, the native v8
projection fails before the update is decoded. Expose the original YAML to
the authenticated editor. Only a root PATCH supplying the complete replacement
list or a DELETE of that list may use a temporary empty-list baseline. Keep
the normal request validation, CAS, file encoding, and stream suffix.
Archive an unsupported standalone top-level operand anchor as a YAML comment.
A still-referenced anchor or invalid suffix prevents a write. Startup stays strict.

The editor compares a malformed old list as a nonmatching list and validates
the corrected draft through the upstream JSON converter. Only unchanged,
unreferenced external anchor definitions can be omitted from the comparison.
Retire the adapters when the upstream editor passes `visualConfigRepairSave`
and the server passes `v8_replace_repair` unaided.

Apply the same test fixtures to clean and candidate Core trees. Retire
`issue7720_midstream_cancel` once upstream waits for the first delivered chunk,
and `pluginhost_late_cleanup` once both late-load tests await token removal.

### Management v1.29.9 diagnostics

Retire each workaround when the corresponding upstream check passes unaided.
Model discovery invalidates the live request revision on cleanup without setting state.
Vite resolves package metadata and the source alias from `import.meta.dirname`.
The visual editor keeps the native v8 layout and validates the original AST.
When a payload replacement uses a collection key, resolve YAML aliases with
`mapAsMap` before building the editor view. Preserve the original AST and its
anchors for validation. Keep the invalid-rule save guard and the load, repair
and alias cases in `visualConfigReplacementAliases.test.ts` until upstream
passes them without this adapter.
Bun tests load SCSS modules as empty class maps to keep string methods out
of SSR props. Vite still compiles the real styles. Session checks skip location discovery when
logged out or missing the key. Both validation entry points require zero ESLint warnings.

### Management v1.25.0 compatibility (historical)

This compatibility change was introduced against v1.25.0
`b87b9487f63e08ad97b1fb4e7c17b4adb811b922`.
Retire the legacy visual-layout adapter: upstream now edits v8 paths natively.
`src/hooks/useVisualConfig.ts` stays byte-for-byte upstream, including recovered
payload AST lineage and concurrent-list conflict checks. The historical
`e2e/v8-visual-config` harness has been removed; its legacy/mixed-layout scenarios
are not the current contract;
upstream `visualConfigV8`, `visualConfigRebase`, `visualConfigPayloadAst`, and
`visualConfigConcurrency` tests validate the native behavior. In particular, do
not promise legacy fallback or byte-identical no-op serialization.

Keep native credential operations and normalization on upstream `/credentials`
endpoints. Pro connection tests and identity-aware connection-test model lookups
live in `pro/authFiles/connectionTestApi.ts`. Attach cancellation to the native
connection revision increment without replacing its ABA guard. Inspection WebSocket URLs accept a bare base or
an explicit v0/v8 prefix and use the Pro v0 route described below.

The cooldown hint test fixture compares HTML-escaped translated text, preserving
its assertion. Clean upstream's full test suite also fails on the unescaped
English apostrophe; remove this fixture when upstream escapes the expectation.
The reviewed patch surface removes `src/hooks/useVisualConfig.ts` and adds only
`tests/authFileCooldowns.test.ts`; all other modified upstream paths are unchanged.
Credential exports reuse upstream `authFilesApi.download`, avoiding a second
hard-coded route that can drift independently of the API client.

Native Management requests retain `/v8/management`. Pro extensions use the
explicit `proApiClient` namespace on the same authenticated API client, selecting
`/v0/management` only at dispatch. This includes legacy configuration reads used
by Pro features, quota cache, data management, policy, inspection, model catalog,
and panel update routes. Do not globally downgrade the native client or depend on
new Core aliases: management.html updates independently of the released Core.
Pro SSE/WebSocket URLs use the same v0 URL helper, preserving reverse-proxy path
prefixes and accepting bare, v0-suffixed, or v8-suffixed server addresses.
Route regression tests must exercise the real HTTP transport, not only mocked
apiClient methods. The release contract harness additionally checks the existing
Core binary and quota persistence across a process restart.

### 第一批补丁收敛

Core v8.0.4 上的纯新增声明保留在原 Go 包的 Pro 文件中：插件自动安装配置访问器、布尔标量保存辅助函数、LRU `Purge` 和插件 executor provider 查询。保留原签名、私有字段访问及锁/回调语义，不增加包装层。`config_yaml.go`、`config_normalization.go`、`bounded_lru.go`、`executor_route.go` 恢复为原生文件；布尔保存函数直接生成最终实现，删除先插入再替换的流程。原生修改文件数由 101 降至 97。

Management v1.25.0 的 `maskSensitiveText` 进入 `pro/shared`，继续复用原生 `maskApiKey`，脱敏规则不变；`utils/format.ts` 恢复为原生文件，原生修改文件数由 41 降至 40。登出复用上游已有连接清空，保留 Pro 请求取消和缓存清理；移除未使用的旧 Gemini payload 类型，保留实际配额状态类型。此前 cooldown 成功后刷新凭据缓存的修复继续保留。

本批仅调整声明归属和清理冗余。凭据 TTL 缓存、Pro API 提取、配额时间戳和共享 transport 进一步收敛需要单独的行为验证，不在本批扩大改动。

### 第二批补丁收敛

Management 的凭据列表使用原生无 TTL 缓存实现；删除全局 2 秒缓存和七类写操作失效包装，`services/api/authFiles.ts` 恢复上游原文。成功 cooldown reset 后的读取直接请求当前凭据，不再依赖第一批失效修复。移除缓存解决热缓存跨服务器复用和外部写入后刷新仍返回旧状态的问题；代价是重复读取恢复到每次一次 HTTP 请求，局部测试不代表生产网络延迟。

连接测试 DTO 和 API 位于 `pro/authFiles/connectionTestApi.ts`。测试执行仍经共享认证 transport 使用 Pro v0 路径；模型查询保留原生 v8 凭据路径、`auth_index` 身份和 `purpose=connection-test` 静态回退。原生普通模型查询、上传、导出、刷新和批量删除继续直接复用上游实现。

配额成功时间戳统一在已有 adapter registry 装饰 `buildSuccessState`；复用 `withQuotaCachedAt`，已有数字时间戳保留，未提供时才记录当前时间。`useQuotaActions.ts` 和 `useQuotaBatchLoader.ts` 恢复上游原文；单卡、批量、Devin 自动读取及账号卡片使用同一入口，不装饰 loading/error 或 SQLite hydration，也不改变 store、generation/revision 和连接隔离。原生修改文件数由 40 降至 37，Core 保持第一批的 97。

### 第三批补丁收敛

Core 的 13 处代理/transport 整函数替换改为局部锚点，仅修改有效代理解析、代际 cache key 和构造接入点。五份同包 Pro 文件承接已有 key 类型和解析一次的薄封装；上游 TLS、HTTP/1.1、超时、压缩、fallback 与连接池主体留在原生文件。独立 transport 收窄后的 119 个声明与第二批基线 AST 一致；随后三个代际同步函数复用 `internal/cache.SyncGeneration`，仍使用各自的原子状态、cache 和 Purge 回调，保持 Load/CAS/Purge 顺序与现有锁语义。

WebSocket 与 WebRTC sideband 共享同包 `realtime_usage_pro.go` 的终态识别、Codex/OpenAI usage fallback、total fallback 和 quota delta 转换。active turn 清空、response/payload event ID、重复事件处理、准入与结算失败处理仍由原 relay 负责；WS 的取消上下文与 sideband 的 `WithoutCancel` 不合并。空 usage 在两条 relay 的既有不同处理也保留。

本批 Core 原生修改文件仍为 97，Management 保持 37。代理部分整函数替换由 13 降至 0，生成器嵌入的替换 Go 文本由 539 降至 260 行；局部替换由 9 增至 36、旧锚点文本由 44 增至 191 行。收益是上游主体可以自然跟随，代价是仍须维护必要局部锚点；不以预设文件数下降替代语义验证。新增七份源码均登记碰撞检查、queue 与 gofmt。退出条件仍是上游提供等价的运行时代理与持久化结算边界。

### 持续发布验收

增量 CI 的成功检查点使用显式取消状态条件，避免可选验证任务跳过后连带跳过 `validation-state`；summary 失败、取消或手动全量运行不写入检查点。

Core 发布复用本次 Linux amd64 发布 archive，运行既有配置、流式用量及真实前端路由/SQLite 重启 E2E。配额 provider E2E 使用同一精确 Core、Pro 和 models 输入构建的独立进程 fixture；其哈希与输入另存，不把它当作产品可执行文件。新面板再与冻结的当前已发布 Core 配对；两个二进制哈希相同则只运行一组，没有已发布版本时仅验证候选。Management 单独发布必须与目标 Release 的实际二进制配对，不重编一个新 Core 替代。

配对最多包含候选和当前发布两组，不重建历史 Core、不重复前端完整测试与构建。下载核验 archive checksum 和可用的 GitHub asset digest；GitHub API 错误不能被当作首发。所有 E2E 成功后才上传供发布消费的面板产物，失败回执与日志独立归档。门禁范围是本地真实 HTTP、TypeScript transport 和 SQLite；浏览器渲染、外部供应商及插件 ABI 保留各自验证边界。

### 最新上游重复适配清理（2026-10-20）

该批次历史审查基线为 Core v8.0.35（`ae3ee3be303fb07fb8173279923413005bf32177`）和 Management v1.26.5（`fe2963330f32a933f562282165f62ae52cf57145`）；文件清单与 Core 归属表同步标注该基线。前述各批次版本和文件数量为历史记录。

删除 Core 两处替换前后相同的空操作，以及 Management 已由上游提供的越南语配额文案、搜索状态和搜索控件补齐分支。保留 Pro 配额元数据搜索和流式终态用量修复；删除不再属于当前契约的旧配置编辑 E2E 目录，继续使用上游原生 v8 配置编辑验证。清理前后生成源码逐字节一致，实际原生修改范围仍为 Core 101 个文件、Management 41 个文件。

### 原生能力复用与后续退出清单

巡检自动刷新使用原生 `Manager.shouldRefresh` 判定到期，不再维护刷新算法副本；disabled 且 invalid-grant 的账号遵循上游自动刷新拦截，手动强制刷新仍可尝试，并向执行器传递原生强制上下文。巡检刷新提交复用原生 Devin 配额恢复判定，但仅在凭据身份和刷新前观测的限制仍有效时解除对应冷却；刷新期间新增的账号、模型错误或限制不能被成功刷新抹除。巡检的结果合并和其他来源保护继续保留。

普通账号修改使用原生 `Manager.Modify` 的账号变更门加载最新状态，只修改业务涉及的字段；仍须在变更门内验证原操作绑定的身份，并检查 `committed`。虚拟账号的同源文件同步和受管理元数据持久化不能因引入 `Modify` 而缩减为单个运行态身份。原生普通持久化失败仍可能只记录警告并提交运行态，不能把 `committed` 当作磁盘写入成功证明。

虚拟账号共享源修改采用源文件优先：先保存受管理字段，再逐个同步同源运行态身份。文件保存失败时不修改运行态；文件保存成功后遇到身份替换、取消或其他同步失败，保留已保存的目标状态和已完成的更新，明确报告未完全同步，允许再次操作重试。不回滚旧凭据快照，不新增后台自动重试，也不承诺多个身份瞬间共同生效。身份局部巡检错误不写入共享源文件。源文件替换必须保留 Token、项目列表和其他非管理字段，拒绝空白、已删除、身份被替换或提交前再次变化的源文件；空白不能作为外部写入中间状态被采纳。临时文件替换和最后检查不能被描述为对任意外部写入者的原子比较交换。

独立 Pro 调度看板及其导航已退休；`/routing` 保留 upstream 原生路由编排。账号巡检的 `SchedulingRecoveryDialog` 展示完整限制来源、模型范围、时间及原因，并继续使用 `GET /routing-policy`、`POST /routing-policy/check` 和 `POST /routing-policy/restrictions/release`；身份、registration epoch 和 revision 校验保持不变。退休的策略写入路由保留 `410 Gone`，不恢复旧请求保护引擎；删除无调用者的策略编辑文案。

下表以 Core v8.0.35 和 Management v1.26.5 为未满足退出条件的审查基线，不表示已经提交上游或取得上游等价实现。

| 通用补丁 | 上游吸收后的退出条件 | 必须保留的验证 |
| --- | --- | --- |
| Antigravity 积分恢复状态清理 | 上游在成功请求清理旧积分提示时提供原子条件更新，不覆盖并发刷新的余额；本地缓存和 Home 存储均保留该保证 | 读取旧状态后完成真实积分刷新，再恢复清理；新可用和新不足余额均保留，无并发时正常清理，Home 冲突或不支持条件更新时不退回无条件写入 |
| Codex 标准 `Retry-After` | HTTP、图片、WebSocket 握手和错误帧均传播标准响应头；原生错误体的重试时间优先级不变 | 秒数、HTTP-date、无效/越界头、原生错误体优先级及向客户端返回的安全重试时间 |
| 流式终态与失败用量 | 上游正确处理取消、终态错误与 EOF 顺序，失败保留已解析用量且只发布一次 | 延迟终态、取消与 EOF 同时就绪、转换失败、提前断流及完整流成功 |
| 最终模型归属 | 上游在实际 HTTP/WebSocket 请求与响应边界覆盖所需协议格式，不以输入别名替代最终模型 | 别名和路由改写、完整/分块响应、错误及无模型信息的回退 |
| 公共弹窗与滚动锁 | 上游具备确认队列、去重、重复提交保护、异步关闭推进及嵌套遮罩锁释放 | 连续确认、双击提交、异步完成、嵌套关闭、卸载和焦点恢复 |

每项退出前固定包含等价实现的上游 tag/SHA，在该版本移除本地补丁并重放相关行为验证；不能仅凭功能名称或发布说明删除。管理端独立发布仍须与冻结的已发布 Core 配对验证。

### Core v8.0.45 漂移适配

本次固定上游 `ad8bdd3f20bef44f0684b8a6096a216b2c76040d`。HTTP、图片和 WebSocket 握手直接复用原生 `newCodexStatusErrWithHeadersAndCooling`，删除重复包装与调用替换；`codex_openai_images.go` 恢复原生并退出修改清单。原生错误体 reset 优先级和 model-level cooling 保持不变，标准头解析遵循上游：零值与过去日期返回零，超出 duration 范围的整数钳制为最大值。Pro 严格头解析仅保留于 WebSocket 错误帧的连接数限制分支，以保留有效头优先于零秒 fallback 的既有行为；上游覆盖该顺序后退出此剩余补丁。

认证中间件只修改签名和策略接入，保留上游新加入的未消费请求关闭、认证后 body capture 及 abort 检查。Usage 发布只替换 Pro 字段准备行，保留上游 captured-identity 上下文传播。这两处局部锚点不再要求相邻原生函数或完整发布函数逐字一致。

Safe response header adaptation retains the v8.0.45 native precedence for aggregate retry rounds, trusted retry deadlines, concurrency busy errors, dispatch cooldowns, model/auth cooldowns, and generic safe-header carriers. The Pro layer adds only the legacy `StatusCode()` plus `RetryAfter()` fallback after those native carriers, preserving compatibility for status errors without overriding native deadlines.

### Core v8.0.46 Responses interrupt compatibility

Baseline Core SHA: `9717e325ba6ab2c7483ea93ccb5f2047eb2e7dd5`; models SHA: `85c371372888a72292f41b2d6831fec3539313da`. The generator preserves upstream websocket ownership (`begin(websocketOwned)`, `reactivate`, `stopClaims`, and `takeClaimed`) while adding Pro response-ID eligibility. Both queued-claim paths reject stale IDs and record locally completed IDs before acknowledgement. Replay starts from a clean upstream tree; applying over an already customized tree must fail atomically. Existing interrupt and websocket lifecycle integrations are the validation contract.

### Core v8.0.48 structured usage and cancellation compatibility

Baseline Core SHA: `dbb706215a3afd2f0ea3c96482d4233856466caa`; models SHA: `85c371372888a72292f41b2d6831fec3539313da`. Usage speed extensions now use local anchors, retaining native structured usage merging, upstream service-tier preservation and Gemini observations. RedisQueue reuses the native speed declaration while retaining the existing Pro wire contract (`speed` prefers the explicit request, `response_speed` is reported). Native SDK records containing only `Detail.Speed` use that value as the fallback for both fields; other native structured fields remain intact.

Claude terminal handling retains native plain-context cancellation and full SSE event observations. A completed event observed while output is canceled publishes successful usage; incomplete streams publish failure. The native rejected-refresh-grant expiry transition refreshes the policy-aware scheduler after releasing the manager lock. Production scheduler-upsert guards exclude test fixtures, while continuing to require the centralized production entry point.

These adapters remain in the request/usage and account-policy groups until upstream exposes equivalent Pro speed accounting, terminal settlement and policy-aware scheduler boundaries. Validation replays exact inputs, checks atomic failure/reapplication and the unchanged native-file surface, runs affected packages with race detection, builds CGO/non-CGO binaries, and exercises HTTP usage/cancellation flows.

### Core v8.1.8 compatibility

Review input: Core v8.1.8 `dbe641f286a489ecb39e3c041c554371e6add864`.
The request/usage, account-policy, and validation adapters below address concrete
upstream layout and behavior changes. Unknown layouts continue to fail before
the generator flushes writes; no file-wide missing-anchor exceptions are added.

ACP aliases remain intact through API key policy checks, Home authorization,
and request interceptors. Execute, count, and stream retain the native Home
grant preparation. The grant uses the policy-effective model so exact mappings
can add, replace, or remove a thinking suffix while usage attribution keeps the
client's original model. The native plugin adapter owns final normalization of
both Payload and OriginalRequest, including Gemini's nested request.model;
user payload rules remain its final semantic mutation. The remaining Pro hooks
exit when upstream supplies equivalent profile enforcement and quota admission
at these execution boundaries.

Native MarkResult/markResult and its inference-verification return value remain
unchanged. Pinned diagnostics use a separate per-invocation commit receipt,
acknowledged under the credential mutation gate and manager lock. Bindings are
captured before result policy callbacks, and the receipt is hidden from callback
contexts so a nested result cannot acknowledge a rejected outer result. The
original credential and restriction fingerprints, including ModelStates, remain
required. The watcher adapter follows the new update helper while retaining
persisted-input snapshot checks; locked native scheduler updates resolve the
account policy and stay in the exact upsert audit. These adapters exit only when
native APIs expose equivalent pinned acceptance and persisted-observation fences.

Codex frame handling uses the native effective error status after billing
classification. The existing Pro exception remains limited to an explicit
top-level frame Retry-After; quota body resets still win, and nested hints retain
native connection-limit immediate retry. Gemini error envelopes reuse the native
moego/json import. The retry adapter exits when native behavior covers the same
frame-versus-nested precedence without overriding body resets.

The native Antigravity credits implementation stays byte-for-byte upstream and
leaves the modified-file manifest, reducing the exact generator surface to 101
files. Native validation requires all eight selected tests and fourteen named
subtests, including local and Home atomic clearing, cache resurrection, failed
or unsupported CAS, concurrent refresh, and HTTP execute/stream top-up recovery.
Missing, skipped, or failed required outcomes are fatal. The runner executes
the native scoped refresh tests directly. The credits recovery scenario document
lists the required outcomes and receipt format.

The WebRTC loopback test fixture checks the native mediaRelayFactory interface's
concrete Pion implementation before configuring its two relay APIs. Both peer
APIs, SDP loopback checks, and real audio/text/binary assertions remain enabled;
the same fixture is applied to candidate and clean baseline. It can be removed
when the upstream test isolates all four peers from host network interfaces.

Baseline comparison rejects candidate build/setup failures even when the same
package has known upstream runtime failures. A baseline that cannot build is
unreliable and cannot authorize a passing comparison. Modern build events and
FailedBuild diagnostics retain their exact import IDs; legacy package summaries
require the matching package failure and do not treat arbitrary test logs as
compiler failures.

For failures with matching package and test names, the comparator also checks
for new panic, fatal error, timeout, data race and Go test assertion locations.
It scans the entire output for these markers, including lines beyond the
diagnostic display limit. Failures with the same markers can still have
different causes. Inspect the JSON logs when diagnosing them.

Validation entry points remain `scripts/validation/repo.sh` and
`VALIDATION_RACE=1 VALIDATION_STATICCHECK=1 VALIDATION_INSPECTION_E2E=1
bash scripts/validation/core.sh <clean-upstream>`. The generated diagnostics and
CI validation-state identify the tested Pro and upstream inputs; this review
header does not advance the historical convergence table's validated fields.

### Core v8.1.9 guarded execution and stream delivery

This scoped compatibility review uses Core v8.1.9
`bdf40d5214b32a449547cca11cd53a1361ede83d`. The generator recognizes the exact
v8.1.8 and v8.1.9 execution and plugin-stream layouts; mixed, partial, or unknown
layouts still fail before any pending writes are flushed. The reviewed native
file surface remains exactly 101 files.

Attempt accounting belongs immediately before an actual executor invocation.
The native route/interceptor error guard, active-auth synchronization, stream
attempt cancellation, and credential-refresh retry behavior remain upstream
owned. Native exclusions for alternate/downscoped tokens, terminal unauthorized
errors, and terminal OAuth grants also remain intact; the existing pinned-result
identity fence is applied under the original mutation gate and manager lock.
These hooks can retire when native APIs provide the same Pro attempt attribution
and diagnostic acceptance boundaries.

Antigravity credentials carrying `antigravity_account_binding` are excluded
from Pro's email-only identity reuse, both as incoming saves and as existing
disk candidates. Native canonical filenames, proven legacy-identity recovery,
and rejection of unproven duplicate creation must remain authoritative. Rewriting
a bound login's filename before the native save guard can incorrectly turn it
into a legacy targeted update; the reverse direction can overwrite a bound
credential through an unbound email match. The remaining provider/email helper
continues to serve unbound legacy credentials and can retire when native storage
owns equivalent reuse for those records.

For the delivery-aware plugin adapter, keep the native producer/consumer
reconciliation, delivery wait, failure precedence, and single final publication.
Pro model observation and empty-stream detection share the native usage mutex.
A terminal frame delivered before cancellation keeps the upstream success
outcome; an actual delivery error stays a failure and retains parsed model and
token usage. The added regression checks split SSE events, delivery admission,
response headers, and exactly one published usage record. The older adapter
retains its existing lifecycle tests. The remaining Pro hooks can retire when
native behavior covers equivalent empty-stream failures and final model audit.

Native credits recovery already owns its conditional local and Home updates.
The generator checks the scoped clear and Home dispatch before publishing its
writes. Preflight and the HTTP gate inspect `clearAntigravityCreditsFailureState`
for legacy or partial cleanup. The native credits files remain byte-for-byte upstream.
The v8.1.8 gate keeps its 22 required outcomes. The v8.1.9 gate requires 41, retaining concurrent balance
refresh protection and adding expired-hint recovery, explicit paid execution
admission, and terminal quota-denial isolation. Real HTTP tests cover both
Execute and ExecuteStream: disabled, permanent, forced, and non-quota states
remain blocked; eligible quota and capacity states can serve an explicitly paid
request. An upstream quota denial must preserve the original error without
automatically retrying with credits or sending the request to another account.
The old switched-variant automatic-fallback expectation conflicts with this
native terminal-denial rule and remains in the full upstream baseline suite,
rather than defining the strict recovery contract. The top-up test requires an
active model cooldown to remain effective after balance refresh. A test-only
overlay records the actual post-top-up Manager call in each mode and checks the
balance, denial, and inference HTTP count. Both native profiles exercise their
own scoped waits.

The new per-turn WebSocket caller scope and continuation/Fusion routing stay
native. Existing API key policy, Home authorization, effective model preparation,
and final payload-rule ordering continue through their original shared entry
points. This adaptation does not change the release freshness or complete-asset
gates: a release must be rebuilt from the current customization commit and exact
current upstream inputs. Local compatibility evidence is not publication proof.

### Actions validation cost and release scheduling

The artifact/release group keeps complete candidate coverage while running the
independent clean baseline only for candidate-failing native packages. Each
selected package still executes all tests, with identical fixtures and flags;
executor and SDK integration groups remain isolated. Build/setup errors,
abnormal process termination, and Pro-only failures cannot be treated as known
upstream runtime failures. A fully passing candidate needs no baseline.

The strict credits gate uses the caller's explicit cache or Go's native default,
so release checks reuse preceding compilation without changing required outcomes.
Management's complete validation and build run in parallel with Core; a source
workspace transfer preserves the built panel for the later real HTTP contracts.
Only that successful contract job produces the publishable management asset.
Retire the transfer if upstream provides an equivalent artifact contract.

The measured bottlenecks, comparison evidence, and deferred checkpoint reuse
are documented in `scripts/validation/actions-performance.md`. CI source
provenance, publication freshness, and complete-artifact requirements remain
mandatory when evaluating further performance changes.

### Core v8.1.11 and Management v1.29.3 patch ownership

Core v8.1.8 through v8.1.11 modify 98 native files. Claude boolean metadata
reads, the Codex frame `Retry-After` parser, and API-key routing helpers live
in same-package Pro files. Codex HTTP and WebSocket execution paths observe
the final request model and the compact response model where applicable.
The WebSocket error-frame assertion still checks explicit frame-level retry
precedence. Upstream tests own upload synchronization and Responses interrupt
cancellation. Keep both plugin stream delivery layouts while v8.1.8 is covered.

The standard HTTP client resolves its explicit and empty fallback settings
from one runtime proxy generation. An unusable explicit setting falls through
to the context transport, then to the captured empty setting. Exercise a
generation change at the context lookup with
`go test -count=1 -run '^TestRuntimeProxyPoolHTTP' ./internal/runtime/executor/helps`
on the generated Core tree.

Management v1.29.2 and v1.29.3 modify 37 native files. Gemini CLI extends the
quota provider type, quota set, and card cache lookup. The native manual-refresh
provider set and predicate govern refresh eligibility. The Claude raw API-call
equality test runs directly against the Pro helper. The older auth-file search
branch still serves v1.29.2.
