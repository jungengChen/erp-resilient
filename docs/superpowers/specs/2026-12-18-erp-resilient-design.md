# ERP 高可靠接口客户端（erp-resilient）设计文档

## 为什么做这个

面试官问"你对接过 ERP 接口吗，遇到过什么问题"时，光说"超时重试"很虚。
这个项目把真实对接中会踩的坑**做成一个可运行、可复现、有数字的实验**：
自带一个"会故意出故障"的模拟 ERP，用对比实验证明加固前后的成功率差异。

## 目标

一个 Python 命令行工具 + 网页面板：
1. 内置**会故意出故障的模拟 ERP 服务**：随机返回 500/503、429 限流、以及最阴险的
   "订单已创建但响应丢了"（504），还会对重复单返回 409。
2. **高可靠客户端**：超时、重试 + 指数退避 + 抖动、幂等键、429 按 Retry-After 等待、
   令牌桶限流、熔断器（连续失败后快速失败，半开探测恢复）。
3. **同步器**：待推送订单 → 推送 → 失败落"死信"→ 死信重发前先**对账**（查 ERP 是否已有该单，
   有就直接标记成功，不重复下单）。
4. **对比实验**：同一批订单、同样故障率下比较三种策略：
   - 朴素不重试
   - 朴素盲目重试
   - 加固后
   输出表：客户端确认成功、服务端实际订单数、丢失单（服务端有但客户端以为失败）、
   重复提交被拒（409）、总请求数、最终一致。
5. **网页面板**：展示问题→解决方案对照表，点按钮现场跑对比实验出结果。

## 非目标

- 不接真实 ERP（各家接口不同，这里模拟的是通用 REST 语义）。
- 不做分布式/多节点，只做单机可跑。
- 不做真正的消息队列，死信用 SQLite 表模拟。

## 技术选型

- Python 3.13 / FastAPI + uvicorn（模拟 ERP 和网页面板）/ httpx（客户端）/ SQLite（标准库 sqlite3）/ pytest
- 零外部服务、离线可跑；测试用固定随机种子保证结果可复现
- 与前面项目一致：TDD、README 面向面试官、GitHub Actions CI

## 关键设计

### 模拟 ERP（app/mock_erp.py）

- `POST /erp/orders`，请求头 `Idempotency-Key`，body：order_no/customer/amount
- 故障注入（可配置 `failure_rate` + `seed`，也可用 `scripted` 列表做确定性测试）：
  - `500` / `503`：未处理直接失败
  - `429`：带 `Retry-After: 0.05`
  - `lost_response`：**先把订单写库，再返回 504**（响应丢失，客户端不知道成没成功）
- 幂等语义：同一 `Idempotency-Key` 再次到达 → 返回首次结果，响应头 `Idempotency-Replayed: true`
- 重复单：同 `order_no` 已存在但幂等键不同 → 409（non-retryable）
- 辅助接口：`GET /erp/orders/{order_no}` 查单（对账用）、`GET /erp/_stats`、`POST /erp/_reset`

### 客户端（app/client.py）

- `ClientConfig`：timeout、max_retries、backoff_base、backoff_factor、jitter、circuit 阈值/恢复时间、rate_limit（每秒令牌数，None 关闭）。全部可注入 `sleep` 以便测试快跑。
- 可重试：超时、连接错误、429、500/502/503/504；不可重试：其他 4xx（400/409…）
- 退避：`base * factor**attempt`，封顶 10s，加随机抖动（seed 可配）
- 429：等待 `Retry-After`（有则按它，无则退避）
- 幂等键：调用方传，客户端**每次重试都复用同一 key**
- 熔断器：连续失败达阈值 → OPEN，直接抛 `CircuitOpenError` 不发起请求；经过恢复时间 → HALF_OPEN 放一个探测请求，成功则 CLOSED，失败则重新计时
- 遇 429/5xx/超时计入失败；4xx 业务错误不计入熔断（是正常业务语义）

### 同步器与存储（app/store.py, app/sync.py）

- SQLite 表 `orders`：order_no PK、customer、amount、status(pending/synced/dead)、idempotency_key、attempts、last_error、erp_replay
- 表 `events`：每次尝试的结果流水（用于统计）
- `sync_all()`：逐个推送 pending；成功 → synced；重试耗尽/熔断 → dead，记录错误
- `retry_dead()`：对每个 dead 先 `GET /erp/orders/{order_no}` 对账：
  - 存在 → 直接 synced（不重复下单）
  - 不存在 → 用**原幂等键**重推
- `stats()`：总数、synced、dead、pending、成功送达率等

### 对比实验（app/benchmark.py）

- 起进程内模拟 ERP（uvicorn 线程，随机端口），固定 seed、固定故障率
- 同一批订单分别用三种策略各跑一遍，统计并返回结构化的对比结果
- 指标：客户端确认成功、服务端实际订单数、丢失单、重复提交被拒(409)、总请求数、最终一致率

### 入口

- `cli.py`：`mock-server` / `sync` / `retry` / `stats` / `benchmark`
- `web/app.py`：首页展示问题→方案对照表 + 实验按钮；`POST /benchmark` 返回 JSON

## 自检要点

- 测试里所有外部依赖（sleep、随机、模拟 ERP）都要可注入/隔离，测试快且稳
- `pytest.ini` 处理本机临时目录权限问题（前项目已踩过）并保证 Linux CI 能 import app
- 隐私：无任何真实数据
