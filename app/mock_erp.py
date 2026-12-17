"""会故意出故障的模拟 ERP 服务。

真实对接里常见的几类故障这里都能复现：
- 500/503：服务端错误（订单未处理）
- 429：限流，带 Retry-After
- lost_response：订单已经创建成功，但响应丢了（返回 504）——最阴险的一类
- 同 order_no 重复下单（幂等键不同）返回 409
- 同一 Idempotency-Key 重复请求 → 返回首次结果，不重复建单
"""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel


@dataclass
class FaultConfig:
    failure_rate: float = 0.0
    scripted: list[str] = field(default_factory=list)
    seed: int | None = None
    failure_modes: list[str] = field(default_factory=lambda: ["500", "503", "429", "lost_response"])
    retry_after: float = 0.05


class OrderIn(BaseModel):
    order_no: str
    customer: str = ""
    amount: float = 0.0


class ResetIn(BaseModel):
    failure_rate: float | None = None
    scripted: list[str] | None = None
    seed: int | None = None
    retry_after: float | None = None


class ErpState:
    """服务端内存状态（订单、幂等键记录、统计、故障配置）。"""

    def __init__(self, config: FaultConfig | None = None):
        self.lock = threading.Lock()
        self.config = config or FaultConfig()
        self._reset_unlocked()

    def _reset_unlocked(self, config: FaultConfig | None = None):
        if config is not None:
            self.config = config
        self.orders: dict[str, dict] = {}
        self.idempotency: dict[str, dict] = {}
        self.next_id = 1
        self.received = 0
        self.created = 0
        self.replays = 0
        self.duplicates_rejected = 0
        self.failures_injected = 0
        self.rng = random.Random(self.config.seed)
        self.scripted = list(self.config.scripted)

    def reset(self, config: FaultConfig | None = None):
        with self.lock:
            self._reset_unlocked(config)

    def stats(self) -> dict:
        with self.lock:
            return {
                "received": self.received,
                "created": self.created,
                "replays": self.replays,
                "duplicates_rejected": self.duplicates_rejected,
                "failures_injected": self.failures_injected,
            }

    def _next_fault(self) -> str | None:
        if self.scripted:
            fault = self.scripted.pop(0)
            return None if fault == "ok" else fault
        if self.config.failure_rate > 0 and self.rng.random() < self.config.failure_rate:
            return self.rng.choice(self.config.failure_modes)
        return None

    def _process(self, payload: OrderIn, idempotency_key: str | None):
        """正常业务处理，返回 (status_code, extra_headers, body)。"""
        if idempotency_key and idempotency_key in self.idempotency:
            self.replays += 1
            return 200, {"Idempotency-Replayed": "true"}, self.idempotency[idempotency_key]
        if payload.order_no in self.orders:
            self.duplicates_rejected += 1
            return 409, {}, {"detail": f"duplicate order_no: {payload.order_no}"}
        order = {
            "erp_id": self.next_id,
            "order_no": payload.order_no,
            "customer": payload.customer,
            "amount": payload.amount,
            "status": "created",
        }
        self.next_id += 1
        self.orders[payload.order_no] = order
        self.created += 1
        if idempotency_key:
            self.idempotency[idempotency_key] = order
        return 201, {}, order


def create_app(config: FaultConfig | None = None) -> FastAPI:
    app = FastAPI(title="Mock ERP (fault injection)")
    state = ErpState(config)
    app.state.erp = state

    @app.post("/erp/orders")
    def create_order(payload: OrderIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        with state.lock:
            state.received += 1
            fault = state._next_fault()
            if fault in ("500", "503"):
                state.failures_injected += 1
                return JSONResponse(status_code=int(fault), content={"detail": f"injected {fault}"})
            if fault == "429":
                state.failures_injected += 1
                return JSONResponse(
                    status_code=429,
                    content={"detail": "rate limited"},
                    headers={"Retry-After": str(state.config.retry_after)},
                )
            status, headers, body = state._process(payload, idempotency_key)
            if fault == "lost_response":
                # 订单已经写入，但响应"丢"了——客户端看到的是 504，无法判断到底成没成功
                state.failures_injected += 1
                return JSONResponse(status_code=504, content={"detail": "gateway timeout (order was actually created)"})
            return JSONResponse(status_code=status, content=body, headers=headers)

    @app.get("/erp/orders/{order_no}")
    def get_order(order_no: str):
        with state.lock:
            order = state.orders.get(order_no)
        if order is None:
            return JSONResponse(status_code=404, content={"detail": "order not found"})
        return order

    @app.get("/erp/_stats")
    def get_stats():
        return state.stats()

    @app.post("/erp/_reset")
    def reset(payload: ResetIn | None = None):
        with state.lock:
            if payload is not None:
                cfg = state.config
                if payload.failure_rate is not None:
                    cfg.failure_rate = payload.failure_rate
                if payload.scripted is not None:
                    cfg.scripted = list(payload.scripted)
                if payload.seed is not None:
                    cfg.seed = payload.seed
                if payload.retry_after is not None:
                    cfg.retry_after = payload.retry_after
            state._reset_unlocked()
        return {"ok": True}

    return app
