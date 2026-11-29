# E-Commerce Agents 电商三 Agent 工作台

面向电商零售场景的本地成品原型，同一 FastAPI 后端 + 单页前端集成三个智能体：**智能客服**（LLM function calling 驱动工具调度 / 查订单 / 跟踪物流 / 退换货登记 / 售后政策 RAG / 情绪识别 / 转人工工单）、**选购导购**（商品检索 / 双品参数对比 / 预算口碑推荐）、**数据分析**（自然语言转受控 SQL / 经营报表）。无需 Docker，本机 FastAPI + SQLite 直接运行；同时附 Dockerfile / Compose 与 CI 配置，便于向生产环境迁移。

| 智能客服 · 订单卡片与政策检索 | 选购导购 · 类目与预算推荐 |
| --- | --- |
| ![智能客服工作台](docs/screenshots/cs.png) | ![选购导购工作台](docs/screenshots/guide.png) |

| 数据分析 · 受控 NL2SQL 与经营看板 |
| --- |
| ![数据分析看板](docs/screenshots/analytics.png) |

| 售后工单台账（优先级 + 状态流转） |
| --- |
| ![售后工单台账](docs/screenshots/tickets.png) |

## 双层决策架构（客服）

客服侧采用「**LLM ReAct 循环优先，规则引擎兜底**」的双层结构：

- **LLM 工具调度（`agent_react.py`）**：5 个业务工具用 JSON Schema 声明，模型自主决定调哪个工具、参数怎么填；最多 5 步循环防死循环；同一工具本次对话硬上限 2 次（代码兜底，不靠模型自觉），超限回错误提示让模型基于已有结果作答；工具异常不崩，转为结构化错误回填给模型由其重试或换路。
- **规则引擎兜底（`agent_cs.py`）**：LLM 未配置 / 熔断开路 / 超时 / 一步未走成时，自动退回关键词意图 + if/else 规则路径，接口返回格式保持一致，前端无需改动。
- **规则层可选润色（已按意图收窄）**：仅寒暄 / 投诉 / 兜底这类需要话术的意图才交 LLM 改写为自然口语；订单、物流、政策、商品、退换货等结构化查询直接返回模板，避免模型改写订单号或编造政策名。润色调用独立 5s 短超时，卡住即返回模板；不可用 / 失败时原样使用模板。

## 生产级加固一览

相对原型版本，本版按差距清单补齐了工程化与可靠性能力：

### 安全（A 组）
- **轻量鉴权（`security.py` / `db.auth_token`）**：登录签发随机 Bearer 令牌，落库并带有效期；除登录 / 账号列表 / 健康检查外，全部接口受保护，令牌无效或过期返回 401。
- **会话归属与租户隔离（防越权）**：会话、消息、badcase、工单、审计、分析历史均按 `tenant_id` 强制过滤，并二次校验资源归属当前账户；跨租户或越权访问统一返回 404，不泄露资源是否存在。
- **提示注入检测**：输入侧识别「忽略指令 / 越狱模式 / 套取提示词 / 索取他人订单信息」等模式；命中后不把内容交给 LLM，直接安全兜底、不触发任何业务工具，并打 `injection_blocked` 标记留痕。
- **CORS 白名单**：跨域来源由 `CORS_ORIGINS` 配置，不再全开。
- **滑动窗口限流**：按账户（未登录按 IP）限制单位时间请求数，超限返回 429。

### 可靠性（B 组）
- **数据库加固**：SQLite 开启 WAL 并发模式、`busy_timeout=5000`、外键约束；关键多表写入包事务，失败整体回滚，不留脏数据。
- **售后幂等**：同一订单 24h 内重复提交售后，复用既有售后单与结论，不重复建单。
- **会话状态乐观锁**：会话状态带 `state_version` 单调递增，为后续并发冲突检测预留版本号。
- **LLM 容错**：普通对话 / 工具调度分级超时；偶发抖动一次重试；连续失败达阈值后熔断器开路冷却，期间直接回退规则引擎，不再打满超时。

### 可观测（C 组）
- **结构化日志**：JSON 行输出，`request_id` 贯穿一次请求的 LLM 调用与工具执行。
- **内存链路 trace（`tracing.py`）**：一次请求内的每次 LLM 调用（工具调度 / 润色）与工具调用都记为 span，带名称、耗时与成败标记，随响应 `trace` 字段返回；`trace_id` 复用 `request_id`，日志与链路同号。原型为进程内 contextvars 实现，生产可换 OTLP / Jaeger。
- **进程内指标（`metrics.py`）**：请求量 / 错误数 / LLM 调用成功率 / prompt 与 completion token / 分工具成功率 / 分意图计数；会话级聚合（平均步数、平均 token、平均耗时）可回答「一次对话多少成本 / 多久」；`GET /metrics` 返回快照，并提供 Prometheus 文本口径。
- **健康检查**：`GET /healthz` 返回存活状态与运行时长。

### 性能与闭环（D/E 组）
- **答案缓存**：导购 / 分析类相同问题在 TTL 内复用结果，降低 DB 与 LLM 成本；原型用进程内字典，生产可换 Redis。
- **Badcase 池**：助手消息点踩（down）自动沉淀进 `badcase` 表，供后续标注进评测集。
- **分级降级**：LLM 不可用 / 熔断 / 被拦截时，逐层回退到规则模板回答，核心查询不中断。

### 工程质量（F 组）
- **版本化路由**：API 统一挂在 `/api/v1` 前缀下。
- **提示词外置**：ReAct 系统提示词抽到 `prompts/react_system.txt`（当前 v1.3），精简版基线 v1.1 存 `react_system_v11.txt`，带版本号，便于回滚与 A/B 对照。
- **输出事后校验**：回答中的订单号、政策标题必须来自工具结果；未命中来源的编造政策名直接替换为「平台售后政策」泛称（用户看不到假名），订单号疑似编造则追加口径提示。
- **CI**：GitHub Actions 自动跑 pytest 与离线评测集。

## 功能特性

### 🛟 智能客服（重点模块）

- **NLU 理解层**：规则引擎完成 8 类意图分类（问候 / 投诉建议 / 退换货 / 物流跟踪 / 订单查询 / 政策咨询 / 商品咨询 / 其他），实体抽取订单号、商品、时间；情感识别区分正面 / 中性 / 负面与普通 / 强烈强度。
- **五类业务工具**：订单查询、我的订单列表、物流轨迹跟踪、退换货登记、售后政策检索、商品咨询，每次工具调用在消息中留痕。
- **多轮上下文与槽位**：当前订单号、负面轮次、是否已升级等会话状态持久化到 SQLite，服务重启后可接续；ReAct 层会取最近 3 轮问答拼入上下文（历史回答截断 200 字省 token），并把已定位订单号作为槽位提示注入，第二轮起不再重复查订单列表；强烈负面连续两轮自动升级人工。
- **退换货规则引擎**：归属校验 → 订单状态分支（已取消驳回 / 退货中跟进 / 待发货直接退款）→ 15 天受理期限判断 → 3000 元高价值订单转人工确认；普通订单自助登记退货并生成售后单号。
- **售后政策 RAG**：10 条预置售后政策切片入库，jieba 分词 + 词袋余弦 + 子串命中 / 业务词加权；政策回答附命中条款来源，可追溯。
- **工单闭环**：投诉、高价值、超期、强烈负面均生成工单（普通 / 高优先级），侧栏工单台账支持待处理 → 处理中 → 已解决流转。
- **会话留痕与反馈**：多会话归档、问答记录、点赞 / 点踩反馈，点踩进入 badcase 池。

### 🛍️ 选购导购

- **商品检索**：按关键词、类目、价格区间过滤，返回评分、销量、库存与标签。
- **双品对比**：指定两款商品自动对齐参数键，生成参数差异对照表。
- **智能推荐**：按评分（权重 0.6）与销量归一化（权重 0.4）综合打分，结合预算区间给出 Top 推荐；预算内无货时保留类目约束，显式给出同类目最接近款，不静默换成其他类目。

### 📊 数据分析

- **受控 NL2SQL**：自然语言映射到 8 个预置只读查询模板（总销售额 / 订单量 / 类目分布 / 热销 Top / 每日趋势 / 城市分布 / 退款率 / 客单价），槽位受控填充，不拼接用户原文进 SQL。
- **时间过滤**：支持数字月份、上个月、最近 N 天、今年等相对时间表达，全部参数化。
- **离题拒答**：口径外问题（闲聊、外部领域）识别为 unknown，回可回答范围提示，不臆造报表。
- **经营看板**：顶部聚合总销售额、订单总量、客单价、退款 / 取消占比四项核心指标。
- **查询历史**：分析问题、命中模板、执行 SQL 与结论留档，侧栏可回看。

## 技术栈

- 后端：FastAPI + SQLite（sqlite3）+ Pydantic + jieba
- 前端：原生 HTML / CSS / JavaScript（无构建链）
- 检索：本地词袋向量 + 余弦相似度（无外部 embedding 模型依赖，离线可跑）
- 数据分析：预定义 SQL 模板 + 参数化只读查询（不做自由文本 SQL 生成）
- LLM：OpenAI 兼容 `/chat/completions` 与 function calling；**优先 LLM 调度，失败自动退回规则引擎**，未配置时流程仍可完整跑通

### 性能实测（本机单实例单 worker，SQLite + 外部 qwen-plus）

压测脚本见工程根 `locustfile.py`。locust 属可选依赖，需先安装：

```powershell
pip install "locust>=2.20"
```

复跑：

```powershell
locust -f locustfile.py --headless -u 5 -r 1 -t 30s --host http://127.0.0.1:8002
```

**热路径（LLM 可用，ReAct 接管）· 5 并发 30s**

| 场景 | 样本 | 中位 | P95 | P99 | 备注 |
| --- | --- | --- | --- | --- | --- |
| 订单查询 | 22（3 个 429） | ~5.6 s | ~7.8 s | ~9.8 s | 成功请求耗时来自 ReAct 模型调度，链路无润色 span |
| 政策 RAG | 3（全 429） | — | — | — | 被账户限流压垮，未形成有效延迟样本 |

失败请求均为 429 限流（20 次 / 60s，按账户），非系统错误；20 及以上并发同样先被限流保护，不构成高并发延迟样本。

> 注：热路径耗时是 ReAct 多步调度的累计耗时（每步一次模型调用），随模型响应时间和步数波动，P99 在 8–10 s 区间；不同轮次的样本量与限流命中情况不同，不宜逐次横向比较绝对值。

**规则兜底路径（ReAct 未接管 / LLM 不可用）· 离线单测**

| 场景 | 耗时 | LLM span |
| --- | --- | --- |
| 订单查询 | ~26 ms | 无 |
| 政策检索 | ~610 ms（含 jieba 进程首跑加载 ~0.55s，纯检索毫秒级） | 无 |

**本次优化（润色收窄 + 独立短超时）**

- 润色范围收窄到寒暄 / 投诉 / 兜底话术；订单、物流、政策、商品、退换货等结构化查询直接返回模板，避免模型改写订单号、编造政策名。
- 润色调用独立 5s 短超时，卡住即返回模板，不再继承 60s 主超时。

**边界与结论**：应用层本身是内存 / SQLite 本地计算，毫秒级；热路径秒级耗时来自 ReAct 循环里的外部模型调度（每步一次模型调用），不在数据库或应用层。本次改动去掉了兜底路径上多余的润色调用，并消除一类事实改写风险；热路径瓶颈仍在模型侧，高并发场景应靠限流与队列削峰，而非先优化应用层。

## 目录结构

```
ecommerce-agents/
├── backend/
│   ├── main.py            # FastAPI 入口：v1 路由 / 鉴权 / 限流 / 中间件 / 静态托管
│   ├── config.py          # 集中配置：阈值 / 安全 / 限流 / 缓存 / LLM 容错 / 令牌（环境变量可读）
│   ├── security.py        # 令牌签发解析 / 注入检测 / 输出结构化字段校验
│   ├── metrics.py         # 进程内指标：请求 / LLM / token / 工具 / 意图计数
│   ├── logging_utils.py   # request_id 上下文与 JSON 结构化日志
│   ├── cache.py           # 问题指纹答案缓存（进程内，可换 Redis）
│   ├── agent_react.py     # LLM ReAct 循环：工具声明 / 调度 / 异常回填 / 步数上限
│   ├── agent_cs.py        # 客服规则引擎：NLU 路由 → 工具调度 → 规则校验 → 升级工单 → 可选润色
│   ├── tools_cs.py        # 客服工具集与退换货规则引擎（归属 / 幂等 / 事务）
│   ├── agent_guide.py      # 导购编排：检索 / 对比 / 推荐（带答案缓存）
│   ├── tools_guide.py      # 导购工具：预算解析、类目抽取、检索、对比、打分推荐
│   ├── agent_analytics.py  # 分析编排：查询执行、看板聚合、历史留档（带答案缓存）
│   ├── nl2sql.py          # 自然语言 → 受控 SQL 模板引擎（含时间解析与拒答护栏）
│   ├── nlu.py             # 意图分类、实体抽取、情感识别
│   ├── rag.py             # 售后政策分词索引与 RAG 检索
│   ├── llm.py             # LLM 兼容客户端：分级超时 / 重试 / 熔断器 / 指标埋点 / 单例 / 档位模型
│   ├── ab.py              # L5-2 策略版本化与 A/B 哈希分流：启动登记 v1.1 基线 + v1.3 实验版，变体指标聚合、采纳 / 回滚
│   ├── routing.py         # L5-3 复杂度档位判定、模型档位映射、日 token 预算闸门与计费
│   ├── feedback_loop.py    # L5-1 负反馈聚类、复核状态机、提升入评测集
│   ├── tracing.py         # P1-7 内存 trace：contextvars 链路收集器，LLM / 工具 span 耗时与成败
│   ├── db.py              # SQLite 建表、迁移、事务、读写、租户过滤与会话状态持久化
│   ├── schemas.py         # 请求数据模型
│   ├── seed.py            # 种子数据装载与历史订单生成
│   ├── prompts/
│   │   ├── react_system.txt        # ReAct 系统提示词 v1.3（外置，带版本号）
│   │   └── react_system_v11.txt    # v1.1 精简版基线（A/B 对照用）
│   ├── eval/               # 离线评测集（规则通道 + ReAct 多步慢用例）、报告 / 基线 / 门禁脚本与离线 A/B 对照脚本 run_ab.py
│   ├── tests/              # pytest 离线测试（规则 / 鉴权 / 幂等 / NL2SQL / 导购 / ReAct / 门禁 / 闭环 / A/B / 路由 / 审计租户隔离 / trace）
│   └── data/
│       ├── seed_accounts.json    # 演示账号
│       ├── seed_products.json     # 19 款商品（含参数 / 标签 / 销量 / 库存）
│       ├── seed_policies.json    # 10 条售后政策
│       └── seed_orders_demo.json  # 5 笔买家演示订单（含物流时间线）
├── frontend/
│   ├── index.html         # 工作台：登录 / 三 Agent 切换 / 会话与卡片渲染
│   ├── style.css
│   └── app.js             # 接口封装：自动带 Bearer 令牌、v1 前缀归一、401 回登录
├── data/                  # 运行时 SQLite 数据库（首次启动自动生成，打包前删除）
├── docs/screenshots/      # README 界面截图：客服 / 导购 / 分析看板 / 工单台账
├── locustfile.py          # Locust 压测脚本（规则层 / 政策 RAG 两场景）
├── Dockerfile
├── docker-compose.yml
├── .github/workflows/ci.yml
├── requirements.txt
└── README.md
```

## 快速启动

1. 安装依赖（建议虚拟环境）：

   ```powershell
   python -m pip install -r requirements.txt
   ```

2. 启动后端（在 `backend` 目录下）：

   ```powershell
   cd backend
   python -m uvicorn main:app --host 127.0.0.1 --port 8002
   ```

3. 浏览器打开 <http://127.0.0.1:8002>。

预置账号：

| 账号 | 姓名 | 会员等级 | 角色 |
| --- | --- | --- | --- |
| `buyer` | 张明 | 黄金会员 | 买家（演示客服 / 导购 / 分析查询） |
| `agent` | 客服坐席 | 管理员 | 坐席视角（可查看工单台账） |

> 登录后前端自动保存令牌，后续请求在 `Authorization: Bearer <token>` 中携带；令牌过期或失效会自动退回登录页。

### Docker（示例，未在本机验证）

仓库提供 `Dockerfile` 与 `docker-compose.yml` 示例，用于说明部署形态。**因开发机未安装 Docker，这两个文件未做端到端验证**，请以本地启动方式为准：

```powershell
cd backend
python -m uvicorn main:app --host 127.0.0.1 --port 8002
```

`docker-compose.yml` 预留了 `LLM_BASE_URL / LLM_API_KEY / LLM_MODEL` 环境变量与数据卷挂载；计划在接入 CI 的容器化任务后补齐验证。

## 可直接体验的提问示例

**智能客服**

- 我的订单有哪些
- JD20261112002 物流到哪了
- JD20261120003 我要退货（待发货 → 自助退款）
- JD20261101001 我想退货（6299 元高价值 → 转人工）
- 退货运费谁承担 / 几天内可以退货（政策 RAG）
- 你们这是骗人的吧，太差了我要投诉（高优先级工单）

**选购导购**

- 推荐一款 500 元以内的耳机
- 无线降噪耳机 AirBuds Pro 和机械键盘 87 键对比
- 显示器有哪些

**数据分析**

- 总销售额多少 / 一共多少单 / 客单价多少
- 各类目销售分布 / 热销商品排行 / 各城市订单分布
- 最近每天销售趋势 / 退货率多少 / 上个月销售额

## 评测与测试

### 离线评测集（`backend/eval/`）

41 条入库标注用例，分四个分组；负反馈闭环提升的线上用例追加到 `extra_cases.json`，启动时合并加载。规则通道（cs / analytics）不依赖 LLM，直接运行：

```powershell
cd backend
python -m eval.run_eval              # 跑评测并写 last_report.json
python -m eval.run_eval --save-baseline  # 固化基线 baseline.json
python -m eval.run_eval --gate        # 门禁：低于下限或比基线劣化超容差则退出码 1
```

输出指标（口径已诚实标注，避免名不副实）：

- **意图分类准确率**：客服规则层意图是否命中（含省略指代、口语化等难例）
- **口语化表达识别率**：口语 / 省略指代表达下的意图识别
- **拒答正确率**：分析侧口径外问题是否正确拒答 / 命中模板
- **多步工具链覆盖率**：ReAct 真实链路工具链是否覆盖必要工具，依赖真实 LLM，默认跳过；设 `RUN_SLOW=1` 开启。实测 qwen-plus + prompt v1.3 **单次评测为 66.7%（2/3）**；同一组用例连跑 5 轮累计 **13/15（平均 2.6/3）**，波动来自模型是否主动补调政策检索。**对外引用取单次值 66.7%**，5 轮平均仅作稳定性参考。

> 前三项度量规则层的意图 / 模板命中，**不代表 LLM 工具选择与多步推理能力**。本地当前规则层跑出：意图分类 19/22（86.4%）、口语化 6/6、拒答 10/10。多步通道在 qwen-plus 上仍偶发「拿到订单列表后漏补政策检索」，属已知残留，换更小模型时覆盖率会明显下降，以实际数字为准。

#### 已知的评测失败（86.4% 中的 13.6%）

每条失败都已定位归因，而非调到 86% 即交差：

| 用例 | 期望 | 实际 | 归因 |
| --- | --- | --- | --- |
| #32「那这单呢」 | refund_exchange | chitchat | 规则层无上下文，纯指代天然无解；接入 ReAct 层后由最近轮次历史与订单槽位解决 |
| #34「帮我查下物流顺便看能不能退」 | refund_exchange | policy | 复合意图，规则只识别了主诉求（被政策词抢先）；已列入改进项 |
| #41「发票怎么开」 | chitchat | policy | 分类歧义：「开票」命中政策关键词，实际超出当前政策库能力范围 |

### pytest 离线测试（`backend/tests/`）

覆盖退换货规则分支、售后幂等、令牌鉴权、注入识别、输出校验、NL2SQL 模板与槽位、导购过滤与类目保留、ReAct 五个分支，以及 L5 闭环：门禁判定、负反馈提升入评测集、A/B 分流与采纳回滚、复杂度档位与预算闸门、审计与租户隔离：

```powershell
cd backend
python -m pytest tests/ -q
```

当前 69 例全部通过。CI 在 pytest 之后自动执行 `--gate` 门禁，规则分组劣化超阈值会阻止合并。

## L5 自适应闭环（原型骨架）

在既有工程上落地了五条「系统自我改进」的最小可运行闭环；除标注外均在本机 SQLite + 离线测试内跑通，生产级能力依赖外部系统，见文末限制章节。

- **L5-1 负反馈 → 评测集闭环**：点踩入 `badcase` 池并初判失败类型（`NO_TOOL_CALL / MISS_INTENT / REFUSAL_MISS` 等）；按归一化指纹聚类相似问题；人工复核 `confirmed` 后可 `promote` 为评测用例写入 `extra_cases.json`，纳入下一次回归，评测集随线上负反馈增长。
- **L5-2 策略版本化与 A/B**：提示词 / 工具描述 / 路由规则登记到 `policy_version` 表（`baseline / experiment / accepted / rolled_back`）；启动时自动把 v1.1 精简版登记为基线、当前 v1.3 登记为实验变体；按账户 ID 哈希稳定分流，同一账户始终落在同一变体；指标按变体聚合成功率 / 平均步数 / token；对比后可采纳（其余实验变体自动回滚）或手动回滚。`python -m eval.run_ab` 可跑一次真实双组对照（同一买家同一批订单，仅切换提示词），结果落 `eval/ab_report.json`，`GET /experiments` 一并返回；本次离线对照基线多步覆盖 0/3、实验组 2/3。
- **L5-3 复杂度路由与预算**：按意图 / 订单号 / 问题长度 / 多动作词把问题分为 light / heavy 两档，分别映射轻量 / 重量模型（未配置则回落主模型）；单账户单日 token 预算闸门（默认宽松上限 20 万 tokens，可设 0 关闭），超限不再调 LLM、降级规则层并写 `budget_exceeded` 日志；用量按日落库可查。
- **L5-4 自动评测与回归门禁**：评测产出机器可读 JSON 报告（分组通过率 / 失败明细 / 归因）；固化基线后，CI 跑 `--gate`，某分组低于下限或比基线劣化超容差即退出码 1 阻止合并。
- **L5-5 多租户与审计**：`tenant` 表与账户 `tenant_id`；会话 / 消息 / badcase / 工单 / 审计 / 分析历史查询均按 `tenant_id` 强制过滤，停用租户令牌被拒绝访问；登录 / 消息 / 反馈 / 策略变更 / 建租户均写 `audit_log`（谁、何时、问了什么、命中哪个变体）。

## 配置说明

复制 `backend/.env.example` 为 `backend/.env`，按需调整。

### LLM 接入（可选，当前默认 Ollama 本地模式）

```
# 本地 Ollama（OpenAI 兼容接口，先 ollama pull qwen2.5:3b）
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=qwen2.5:3b

# 或 OpenAI / 兼容接口
# LLM_BASE_URL=https://api.openai.com/v1
# LLM_API_KEY=sk-xxxxxxxx
# LLM_MODEL=gpt-4o-mini
```

- 留空或接口异常时，ReAct 层返回“未接管”，整体退回规则引擎，用户感知不到。
- 规则层润色同样在 LLM 不可用时自动跳过，直接使用模板回答。

### 可调参数（均有环境变量覆盖，默认值见 `config.py`）

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `CS_HIGH_VALUE_THRESHOLD` | 3000 | 高价值订单阈值（元），达到则转人工 |
| `CS_RETURN_DAYS` | 15 | 售后受理期限（天） |
| `CORS_ORIGINS` | 本机 8002 | 跨域白名单，逗号分隔 |
| `RATE_LIMIT_MAX` | 20 | 窗口内最大请求数 |
| `RATE_LIMIT_WINDOW_SEC` | 60 | 限流窗口（秒） |
| `TOKEN_TTL_SEC` | 604800 | 令牌有效期（秒，默认 7 天） |
| `ANSWER_CACHE_TTL_SEC` | 600 | 答案缓存 TTL（秒） |
| `LLM_TIMEOUT_CHAT` | 60 | 普通对话超时（秒） |
| `LLM_TIMEOUT_TOOLS` | 90 | 工具调度超时（秒） |
| `LLM_MAX_RETRIES` | 1 | 偶发失败重试次数 |
| `LLM_CIRCUIT_FAILS` | 5 | 熔断开路连续失败阈值 |
| `LLM_CIRCUIT_COOLDOWN_SEC` | 30 | 熔断冷却（秒） |
| `LLM_MODEL_LIGHT` | 空（回落主模型） | 轻量档位模型（简单问题） |
| `LLM_MODEL_HEAVY` | 空（回落主模型） | 重量档位模型（复杂多步问题） |
| `DAILY_TOKEN_BUDGET` | 200000 | 单账户单日 token 上限，超限降级规则层；设 0 关闭不限 |
| `EVAL_MIN_INTENT` | 0.60 | 意图分类分组门禁最低通过率 |
| `EVAL_MIN_COLLOQUIAL` | 0.80 | 口语化分组门禁最低通过率 |
| `EVAL_MIN_REFUSAL` | 0.75 | 拒答分组门禁最低通过率 |
| `EVAL_GATE_TOLERANCE` | 0.05 | 相对基线允许的劣化容差 |

## 接口一览

除登录、账号列表、`/healthz` 外，均需在请求头携带 `Authorization: Bearer <token>`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/login` | 本地账号登录，返回账户信息与令牌 |
| GET | `/api/v1/accounts` | 预置账号列表（免登录） |
| GET | `/api/v1/conversations?agent_type=` | 列出当前账户会话 |
| POST | `/api/v1/conversations` | 新建会话（携带 account_id、agent_type） |
| GET | `/api/v1/conversations/{id}/messages` | 会话消息记录（校验归属） |
| POST | `/api/v1/messages` | 发送问题，按会话 Agent 类型分发处理 |
| POST | `/api/v1/messages/{id}/feedback` | 点赞 / 点踩反馈（点踩入 badcase 池） |
| GET | `/api/v1/badcases?status=&cluster=` | 负反馈池列表 / 按指纹聚类（L5-1） |
| POST | `/api/v1/badcases/{id}/decide` | 复核确认 / 拒绝，标注失败类型（L5-1） |
| POST | `/api/v1/badcases/{id}/promote` | 已确认用例提升进评测集（L5-1） |
| GET | `/api/v1/experiments` | 策略版本列表与变体指标对比（L5-2） |
| POST | `/api/v1/experiments` | 登记新的实验变体（L5-2） |
| POST | `/api/v1/experiments/{id}/adopt` | 采纳版本，其余实验变体回滚（L5-2） |
| POST | `/api/v1/experiments/{id}/rollback` | 回滚某版本（L5-2） |
| GET | `/api/v1/budget` | 当日 token 用量与预算余量（L5-3） |
| GET | `/api/v1/tenants` | 租户列表（L5-5） |
| POST | `/api/v1/tenants` | 创建租户（仅管理员，L5-5） |
| GET | `/api/v1/audit?limit=` | 审计日志（L5-5） |
| GET | `/api/v1/products?keyword=&category=` | 商品检索 |
| GET | `/api/v1/categories` | 商品类目列表 |
| GET | `/api/v1/tickets?status=` | 售后工单台账 |
| PUT | `/api/v1/tickets/{id}?status=&assignee=` | 工单状态流转 |
| GET | `/api/v1/analytics/dashboard` | 看板核心指标 |
| GET | `/api/v1/analytics/history` | 分析查询历史 |
| GET | `/healthz` | 健康检查（免登录） |
| GET | `/metrics` | 指标快照（JSON）；另附 Prometheus 文本口径 |

### 治理接口示例

反馈池、实验、预算、租户、审计等治理能力暂未做前端页面，可直接用接口验证：

```bash
# 1. 登录拿令牌
curl -X POST -H "Content-Type: application/json" \
  -d '{"username":"buyer"}' http://127.0.0.1:8002/api/v1/login

# 2. 查看 badcase 负反馈池
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8002/api/v1/badcases

# 3. 复核确认一条 badcase（标注失败类型），再提升进评测集
curl -X POST -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"status":"confirmed","failure_type":"MISS_INTENT"}' \
  http://127.0.0.1:8002/api/v1/badcases/1/decide
curl -X POST -H "Authorization: Bearer <token>" http://127.0.0.1:8002/api/v1/badcases/1/promote

# 4. 查看实验双版本与对比结论
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8002/api/v1/experiments

# 5. 当日预算 / 租户 / 审计日志
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8002/api/v1/budget
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8002/api/v1/tenants
curl -H "Authorization: Bearer <token>" "http://127.0.0.1:8002/api/v1/audit?limit=20"
```

## 扩展指南

- **扩充商品 / 订单 / 政策**：编辑 `backend/data/` 下对应 JSON，删除 `data/ecommerce.db` 后重启即重建。
- **新增分析口径**：在 `nl2sql.py` 的 `TEMPLATES` 与 `INTENT_KEYWORDS` 中追加只读 SQL 模板。
- **接入真实业务**：客服订单 / 物流 / 退换货工具目前为本地 SQLite 模拟，可替换为订单系统、物流网关、售后中台 HTTP 接口。
- **扩充评测集**：在 `eval/cases.json` 追加用例，标注 `channel`、`category`、`expect`，重跑 `run_eval.py` 刷新指标；badcase 池里的负反馈可人工复核后转入正式用例。

## 限制与后续方向

本项目是**可本地运行的原型**，用于演示多 Agent 协作与工具调用链路。已实现的基础工程能力：Bearer 令牌鉴权、会话级越权校验、提示注入检测、速率限制、CORS 白名单、结构化日志（带 request_id）、指标端点、LLM 超时分级 / 重试 / 熔断、答案缓存、SQLite WAL、状态乐观锁、Docker 与 GitHub Actions。

仍然存在的边界：

**能力边界**

- 5 个业务工具（订单 / 物流 / 退换货 / 政策 / 商品）均为本地 SQLite 模拟，真实场景需替换为订单中心、物流网关、售后中台接口。
- NL2SQL 是 8 个受控模板 + 槽位填充，不是自由文本转 SQL；模板外口径（如「华东区上周退款率」的区域维度）无法回答。
- 政策检索为 jieba 分词 + 词袋余弦，语义泛化弱于向量检索。
- 无人工坐席工作台，工单只能通过接口流转。

**LLM 表现**

- 实测 qwen2.5:3b 存在两类不稳定：① 同一问题两次运行结果可能不同；② 出现过编造政策名。已加订单号与政策名的事后校验，并对政策类问题加规则提示强制先检索。
- 实测 3B 在「长提示词 + 5 个工具」组合下会完全不输出 tool_calls；提示词已精简到 350 字以内规避。7B 无此问题但需 ≥3GB 可用内存。
- ReAct 循环上限 5 步；工具调度温度取 0 以降低多轮方差，首轮属业务意图却未调工具时带提醒重试一次。qwen-plus 上三条多步用例**连跑 5 轮共 13/15（平均 2.6/3）**，而**单次评测为 2/3（66.7%）**——两者口径不同，对外引用取单次值；残留问题是模型拿到订单列表后偶发漏补政策检索；小模型（3B）通常一步即答完，多步链路无法走通。

**工程**

- 单进程单实例部署，无多实例与负载均衡；缓存与 A/B 分流记录、变体指标均为进程内 / SQLite，多实例需换 Redis 与外部指标服务。
- 链路 trace 为进程内 contextvars 内存实现，进程重启即丢，未对接外部 trace 服务（OTLP / Jaeger / 云厂商 APM）；指标未对接 Prometheus 服务端。
- 评测集的「意图分类准确率」「口语化表达识别率」只覆盖规则层，不代表 LLM 工具选择能力。
- 核心会话 / 消息 / badcase / 工单 / 审计 / 历史已按 `tenant_id` 隔离，但仍无细粒度 RBAC（角色权限到接口级）、租户配额治理与业务表冗余租户列；后端为同步阻塞实现，高并发场景可改造为 async + httpx。

**L5 自适应骨架的边界**

- 反馈闭环的「聚类」为关键词指纹归一，未做语义聚类；提升入评测集仍需人工标注标准答案，未实现自动标注。
- A/B 在线对比基于进程内计数；离线双组对照已持久化到 `eval/ab_report.json`，但仍未做统计显著性判断；本机仅一个本地模型，对比对象是策略变体而非多模型灰度。
- 模型档位路由为规则判据，未按线上准确率 / 成本数据自动调参；日预算只记 token 用量，未接真实账单计价。
- 上述闭环要成为生产级 L5，还需真实流量、外部模型与实验平台、向量库与团队协作流程——这部分不在本机原型范围内。

**后续优先级**

1. ReAct 层的多步用例扩充与多轮量化评测（现残留：偶发漏补政策检索）
2. 向量检索替代词袋
3. 外部 trace 服务（OTLP / Jaeger）对接与持久化实验报告、统计显著性判断
4. 坐席工作台与人工接管闭环
