# ERP 高可靠客户端实现计划

## Task 1: 骨架、依赖与 pytest 环境
- requirements.txt（fastapi/uvicorn/httpx/httpx2/pydantic/pytest）、.gitignore、pytest.ini（pythonpath=. + basetemp 指到项目内）、app/__init__.py、tests/__init__.py
- 建 venv 装依赖，确认 import

## Task 2: 模拟 ERP 服务（先测试后实现）
- tests/test_mock_erp.py：正常下单 201、同幂等键重放不重复建单、同单号不同键 409、scripted 故障注入（500/503/429 Retry-After/lost_response 504 但订单已落库）、GET 查单、_reset
- app/mock_erp.py：create_app(FaultConfig) + /erp/orders + /erp/orders/{no} + /erp/_stats + /erp/_reset

## Task 3: ErpClient 核心（先测试后实现）
- tests/test_client.py：500 两次后成功、4xx 不重试、429 按 Retry-After、重试耗尽抛 ErpUnavailable、每次重试幂等键不变、连续失败后熔断快速失败、恢复后半开探测恢复、退避递增带抖动、令牌桶限流
- app/config.py + app/client.py

## Task 4: 存储与同步器（先测试后实现）
- tests/test_sync.py：sync_all 成功/失败落 dead、retry_dead 先对账（ERP 已有直接 synced 不重复下单）、retry_dead 无单则用原幂等键重推、stats 统计正确
- app/store.py + app/sync.py

## Task 5: 对比实验（先测试后实现）
- tests/test_benchmark.py：三种策略结果字段齐全；加固后 100% 最终一致、0 重复拒绝；数字可复现（同 seed 两次结果相同）
- app/benchmark.py（进程内起模拟 ERP + 三种策略 + 指标统计）

## Task 6: CLI（先测试后实现）
- tests/test_cli.py：benchmark 子命令输出对比表；mock-server + sync + retry + stats 真实链路（subprocess）
- cli.py

## Task 7: Web 面板（先测试后实现）
- tests/test_web.py：GET / 返回 200 含对照表与按钮；POST /benchmark 返回三行结果且加固行 100%；页面按钮调用真实链路
- web/__init__.py + web/app.py

## Task 8: README、CI、全量验证与提交
- README（问题→原因→方案→效果 对照表、快速开始、架构、实测数字、面试话术）
- .github/workflows/tests.yml
- 全量测试、CLI benchmark 实测、git init/commit
