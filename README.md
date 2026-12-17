# ERP 高可靠接口客户端（erp-resilient）

![tests](https://github.com/JungengChen/erp-resilient/actions/workflows/tests.yml/badge.svg)

一句话：对接企业 ERP 时，接口会超时、会 500、会限流、会重复下单，还会出现最阴险的“单已经下成功了，但响应丢了”。
这个项目把每一个坑对应的解法都写成了代码，并且自带一个**会故意出故障的模拟 ERP**，现场跑对比实验，证明加固不是嘴上说说。

纯 Python 标准库 + FastAPI + httpx + SQLite，**不用 GPU、不用联网、不用外部服务**，clone 下来装完依赖就能跑。

---

## 实测结果（同 seed 可复现）

```bash
python cli.py benchmark --count 40 --fail-rate 0.35 --seed 7
```

| 策略 | 客户端确认成功 | 账实一致率 | 丢失单 | 重复被拒(409) | 总请求 |
|---|---|---|---|---|---|
| 朴素·不重试 | 23/40（57.5%） | 90.0% | 4 | 0 | 40 |
| 朴素·盲目重试 | 34/40（85.0%） | 85.0% | 6 | 5 | 61 |
| **加固后（本项目）** | **40/40（100.0%）** | **100.0%** | **0** | **0** | **61** |

几个指标的意思：

- **账实一致率**：客户端认为的结果，和 ERP 里实际有没有这单，对得上的比例。做财务对接时，账实不一致比失败更可怕。
- **丢失单**：ERP 其实有单，但客户端以为失败了（因为响应丢了 / 付了款没记账）。
- **重复被拒(409)**：重试时撞上“这单已经存在”，被 ERP 拒绝的次数。

有个反直觉的点：**“盲目重试”比“不重试”成功率高，但账实一致率反而更低**——因为它不知道上次到底成没成功，只会在“单已存在”和“重复提交”之间反复撞墙。这就是为什么光加重试不够，必须配幂等键 + 对账。

---

## 问题 → 原因 → 解法 → 效果（面试可以直接照着讲）

| 会遇到的问题 | 原因 | 我的解法 | 效果 |
|---|---|---|---|
| 请求超时 / 网络抖动 | 网络不稳定、对方响应慢 | 设置超时 + 重试 + **指数退避** + 随机抖动 | 瞬时故障自动恢复 |
| 重复下单 | 重试时不知道上一次是否成功 | **幂等键** `Idempotency-Key`，每次重试都带同一个，服务端按它去重 | 重复单 = 0 |
| 被限流 429 | 发得太快或对方限流 | 优先按 `Retry-After` 等待 + 客户端令牌桶限流 | 不把对方打挂，请求能继续 |
| 对方服务挂了 | 5xx 连续失败 | **熔断器**：连续失败达阈值后快速失败，冷却后半开探测恢复 | 不白耗连接和线程 |
| 响应丢了但单已下 | 订单已创建，响应返回 504 | 失败落死信表 + 重发前先查单**对账** + 用原幂等键重推 | 丢失单 = 0 |
| 不知道到底有没有用 | 没有量化 | 自带故障注入模拟 ERP + 固定 seed 的对比实验 | 成功率 57.5% → 100% |

---

## 快速开始

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# 1) 看对比实验（最直观）
python cli.py benchmark --count 40 --fail-rate 0.35 --seed 7

# 2) 打开网页面板，点按钮现场跑对比实验
uvicorn web.app:app --port 8000
# 浏览器打开 http://127.0.0.1:8000

# 3) 跑测试
pytest -q
```

### 真实链路演示（两个终端）

```bash
# 终端 1：启动会故意出故障的模拟 ERP（故障率 30%）
python cli.py mock-server --port 8001 --fail-rate 0.3 --seed 42

# 终端 2：加 20 条待推订单并同步；失败的会记成死信
python cli.py sync --erp-url http://127.0.0.1:8001 --count 20

# 终端 2：重发死信（先查单对账，再决定要不要重推）
python cli.py retry --erp-url http://127.0.0.1:8001

# 终端 2：看本地同步状态
python cli.py stats
```

---

## 客户端怎么用

```python
from app.client import ErpClient, ErpBusinessError, ErpUnavailableError
from app.config import ClientConfig

config = ClientConfig(
    base_url="http://127.0.0.1:8001",
    timeout=2.0,
    max_retries=3,          # 首次之外最多重试 3 次
    backoff_base=0.1,       # 退避：0.1s → 0.2s → 0.4s（加随机抖动）
    circuit_failure_threshold=5,
    circuit_recovery_time=10.0,
)

with ErpClient(config) as client:
    try:
        # 幂等键由调用方生成并持久化，重试/重发都用同一个
        result = client.create_order(
            {"order_no": "SO-0001", "customer": "张三", "amount": 99.0},
            idempotency_key="so-0001-key",
        )
        print(result.erp_id, result.attempts, result.replayed)
    except ErpBusinessError as e:
        print("4xx 业务错误，重试没意义：", e.status_code, e.detail)
    except ErpUnavailableError as e:
        print("暂时性失败，落死信稍后重发：", e)
```

---

## 项目结构

```
erp-resilient/
├── app/
│   ├── config.py       # 客户端配置（超时、重试、退避、熔断、限流，全部可注入）
│   ├── client.py       # 核心：ErpClient（重试+指数退避+幂等键+429 Retry-After+令牌桶+熔断）
│   ├── mock_erp.py     # 会故意出故障的模拟 ERP（500/503/429/lost_response + 幂等去重 + 重复单 409）
│   ├── store.py        # SQLite 本地存储：订单状态、幂等键、尝试次数、事件流水
│   ├── sync.py         # OrderSyncer：推订单、失败落死信、重发前先对账
│   └── benchmark.py    # 对比实验：三种策略各跑一遍，统计账实一致率等指标
├── web/app.py          # 网页面板：问题→方案表格 + 一键跑对比实验
├── cli.py              # 命令行：benchmark / mock-server / sync / retry / stats
├── tests/              # 44 条自动化测试
├── pytest.ini
└── docs/superpowers/   # 设计文档 + 实现计划
```

---

## 加固细节（面试追问时怎么答）

**1. 哪些错该重试？**
- 重试：超时、连接错误、429、500/502/503/504 —— 这些是“过一会儿可能就好了”。
- 不重试：400、409 等 4xx 业务错误 —— 再试一百次也是同样的错，只会浪费请求。

**2. 退避为什么是指数 + 抖动？**
`等待 = min(base × factor^(n-1), 上限)`，再加上 `[0, 1.5×]` 的随机抖动。
固定间隔重试会在对方刚恢复时被同一秒的请求再次打垮；加抖动是为了把重试错开。

**3. 幂等键怎么保证不重复下单？**
调用方（或本地 DB）给每笔订单生成一个 `Idempotency-Key` 并**持久化**，之后无论重试、重启、重发死信，带的都是同一个 key。
模拟 ERP 收到已见过的 key 时直接返回首次的结果（响应头 `Idempotency-Replayed: true`），不会建第二张单。

**4. 熔断器状态怎么转？**
`CLOSED（正常）→ 连续失败达到阈值 → OPEN（直接快速失败，不发请求）→ 冷却 recovery_time → HALF_OPEN（只放一个探测请求）→ 成功则回 CLOSED，失败则重新计时`。
429 不算熔断失败——那是对方让我们慢一点，不是故障。

**5. 重发死信前为什么要“对账”？**
死信可能是“响应丢了但单其实已经下成功”。所以重发前先 `GET /erp/orders/{order_no}`：
查到已有 → 直接标记成功，**不重复下单**；确认没有 → 用原幂等键重推。就算查单本身也超时，原幂等键也能兜底保证安全。

**6. 测试是怎么保证可信的？**
- 44 条 pytest，全部按 TDD（先看失败再写实现）写的
- 时间相关逻辑注入假时钟/假 `sleep`，测试快且不飘
- 对比实验固定 seed，同一命令任何时候结果都一样
- 测试用 `httpx.MockTransport` 精确模拟 500/429/超时/409，不依赖真实网络

---

## 踩坑记录

- **pytest 默认临时目录在本机被权限拦截** → 在 `pytest.ini` 里用 `--basetemp=.pytest_tmp` 指到项目内（已 gitignore）。
- **带 sleep 的重试逻辑没法直接测** → 把 `sleep` 和 `clock` 做成配置项注入，测试里用假时钟，秒跑完且可精确断言等待时长。
- **对比实验要可复现** → 模拟 ERP 的随机故障用固定 seed，三种策略每轮前重置同一个 seed，数字才可比较、可写进 README。

---

## 可以继续做的

- 用消息队列替代 SQLite 死信表（Redis / RabbitMQ）
- 接入真实 ERP 时只改 `ErpClient` 的请求/响应适配层，重试/幂等/熔断/对账逻辑全部复用
- 加 Prometheus 指标（重试次数、熔断状态、死信数量）和告警
