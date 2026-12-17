"""对比实验：同一批订单、同样故障率下，三种策略的真实表现。

- naive_no_retry：最朴素的写法，发一次请求，失败就记失败
- naive_blind_retry：朴素重试——失败就立刻重发，没有幂等键、没有退避、没有对账
- hardened：本项目的加固客户端 + 同步器（重试/退避/幂等/熔断/死信对账）
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

import httpx
import uvicorn

from .client import ErpClient
from .config import ClientConfig
from .mock_erp import ErpState, FaultConfig, create_app
from .store import Store
from .sync import OrderSyncer


@dataclass
class RunningMockErp:
    base_url: str
    state: ErpState


@contextmanager
def running_mock_erp(failure_rate: float = 0.0, seed: int | None = None):
    """在后台线程里起一个模拟 ERP（随机端口），退出时关闭。"""
    app = create_app(FaultConfig(failure_rate=failure_rate, seed=seed))
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("模拟 ERP 启动超时")
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield RunningMockErp(f"http://127.0.0.1:{port}", app.state.erp)
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _make_orders(count: int) -> list[dict]:
    return [
        {"order_no": f"SO-{i + 1:04d}", "customer": f"客户{i + 1:02d}", "amount": round(10.5 + i, 2)}
        for i in range(count)
    ]


def _reset(state: ErpState, failure_rate: float, seed: int | None):
    state.reset(FaultConfig(failure_rate=failure_rate, seed=seed))


def _build_result(
    strategy: str,
    orders: list[dict],
    state: ErpState,
    client_success: set[str],
    requests: int,
) -> dict:
    with state.lock:
        server_orders = set(state.orders)
        duplicate_rejects = state.duplicates_rejected
    total = len(orders)
    lost = len(server_orders - client_success)  # 服务端有单，客户端却以为失败
    agreed = sum(
        1 for o in orders if (o["order_no"] in client_success) == (o["order_no"] in server_orders)
    )
    return {
        "strategy": strategy,
        "total": total,
        "client_success": len(client_success),
        "server_orders": len(server_orders),
        "lost": lost,
        "duplicate_rejects": duplicate_rejects,
        "requests": requests,
        "final_consistency": agreed / total if total else 1.0,
    }


def _run_naive(handle: RunningMockErp, orders: list[dict], failure_rate: float, seed: int, retries: int, strategy: str) -> dict:
    _reset(handle.state, failure_rate, seed)
    requests = 0
    client_success: set[str] = set()
    with httpx.Client(base_url=handle.base_url, timeout=2.0) as http:
        for order in orders:
            for _ in range(retries + 1):
                requests += 1
                try:
                    resp = http.post("/erp/orders", json=order)
                except httpx.HTTPError:
                    continue
                if resp.status_code in (200, 201):
                    client_success.add(order["order_no"])
                    break
                if resp.status_code == 409:
                    # 没有幂等键又盲目重试：撞上"单已存在"，客户端只能记失败
                    break
                # 5xx / 429：立刻重发（无退避）
    return _build_result(strategy, orders, handle.state, client_success, requests)


def _run_hardened(handle: RunningMockErp, orders: list[dict], failure_rate: float, seed: int) -> dict:
    _reset(handle.state, failure_rate, seed)
    store = Store(":memory:")
    for order in orders:
        store.add_order(order["order_no"], order["customer"], order["amount"])

    cfg = ClientConfig(
        base_url=handle.base_url,
        timeout=2.0,
        max_retries=3,
        backoff_base=0.01,
        backoff_factor=2.0,
        backoff_max=0.2,
        jitter=0.2,
        circuit_failure_threshold=6,
        circuit_recovery_time=0.15,
        seed=seed,
    )
    client = ErpClient(cfg)
    try:
        syncer = OrderSyncer(store, client)
        syncer.sync_all()
        for _ in range(3):
            if store.stats()["dead"] == 0:
                break
            time.sleep(cfg.circuit_recovery_time + 0.02)  # 模拟等熔断冷却后再重发死信
            syncer.retry_dead()
    finally:
        client.close()

    synced = {o["order_no"] for o in store.list_orders("synced")}
    store.close()
    with handle.state.lock:
        requests = handle.state.received
    return _build_result("hardened", orders, handle.state, synced, requests)


def run_benchmark(count: int = 40, failure_rate: float = 0.35, seed: int = 7) -> list[dict]:
    """跑一轮对比实验，返回三种策略各自的统计结果（同 seed 结果可复现）。"""
    orders = _make_orders(count)
    with running_mock_erp(failure_rate=failure_rate, seed=seed) as handle:
        results = [
            _run_naive(handle, orders, failure_rate, seed, retries=0, strategy="naive_no_retry"),
            _run_naive(handle, orders, failure_rate, seed, retries=3, strategy="naive_blind_retry"),
            _run_hardened(handle, orders, failure_rate, seed),
        ]
    return results
