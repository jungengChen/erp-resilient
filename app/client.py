"""高可靠 ERP 接口客户端。

加固点：
1. 超时：连接/读取超时，绝不无限等待
2. 重试 + 指数退避 + 抖动：只重试"可能恢复"的失败（超时、网络错误、5xx、429）
3. 幂等键：每次重试都带同一个 Idempotency-Key，服务端去重，杜绝重复下单
4. 429 限流：优先按 Retry-After 等待
5. 熔断器：连续失败后快速失败，避免雪崩；冷却后半开探测恢复
6. 令牌桶限流：客户端主动控制发送速率
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import httpx

from .config import ClientConfig


class ErpError(Exception):
    """所有 ERP 客户端错误的基类。"""


class ErpUnavailableError(ErpError):
    """重试耗尽 / 网络不可用 / 熔断等暂时性失败。"""

    def __init__(self, message: str, attempts: int = 0):
        super().__init__(message)
        self.attempts = attempts


class CircuitOpenError(ErpUnavailableError):
    """熔断器打开，请求被快速拒绝，没有真正发出去。"""


class ErpBusinessError(ErpError):
    """4xx 业务错误（如参数错误、重复单），重试没有意义。"""

    def __init__(self, status_code: int, detail: str):
        super().__init__(f"ERP 业务错误 {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


@dataclass
class OrderResult:
    erp_id: int
    order_no: str
    status: str
    replayed: bool = False
    attempts: int = 1


class _TokenBucket:
    """简单令牌桶：按固定速率放行请求，突发量受 capacity 限制。"""

    def __init__(self, rate: float, burst: int, clock, sleep):
        self.rate = float(rate)
        self.capacity = float(max(1, burst))
        self.tokens = self.capacity
        self.last = clock()
        self.clock = clock
        self.sleep = sleep

    def acquire(self):
        now = self.clock()
        elapsed = max(0.0, now - self.last)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.last = now
        if self.tokens >= 1:
            self.tokens -= 1
            return
        wait = (1 - self.tokens) / self.rate
        self.sleep(wait)
        self.tokens = 0
        self.last = self.clock()


class ErpClient:
    def __init__(self, config: ClientConfig, transport: httpx.BaseTransport | None = None):
        self.cfg = config
        self._http = httpx.Client(base_url=config.base_url, timeout=config.timeout, transport=transport)
        self._rng = random.Random(config.seed)
        self._consecutive_failures = 0
        self._open_until: float | None = None
        self._bucket = (
            _TokenBucket(
                config.rate_limit_per_sec,
                config.rate_burst if config.rate_burst is not None else int(config.rate_limit_per_sec) or 1,
                config.clock,
                config.sleep,
            )
            if config.rate_limit_per_sec
            else None
        )

    # ---------- 熔断器 ----------

    def _before_attempt(self) -> bool:
        """返回 True 表示这是半开状态下的探测请求。熔断打开且未到恢复时间则直接抛异常。"""
        if self._open_until is None:
            return False
        now = self.cfg.clock()
        if now < self._open_until:
            raise CircuitOpenError(
                f"ERP 熔断器打开中，{self._open_until - now:.1f}s 后重试",
            )
        return True

    def _record_failure(self, probe: bool = False):
        self._consecutive_failures += 1
        if probe or self._consecutive_failures >= self.cfg.circuit_failure_threshold:
            self._open_until = self.cfg.clock() + self.cfg.circuit_recovery_time

    def _record_success(self):
        self._consecutive_failures = 0
        self._open_until = None

    # ---------- 退避 ----------

    def _backoff(self, attempt: int) -> float:
        """第 attempt 次尝试失败后的等待时间（attempt 从 1 开始）。"""
        delay = min(
            self.cfg.backoff_base * (self.cfg.backoff_factor ** (attempt - 1)),
            self.cfg.backoff_max,
        )
        if self.cfg.jitter > 0:
            delay += delay * self.cfg.jitter * self._rng.random()
        return delay

    @staticmethod
    def _retry_after(resp: httpx.Response) -> float | None:
        value = resp.headers.get("Retry-After")
        if value is None:
            return None
        try:
            return float(value)
        except ValueError:
            return None

    @staticmethod
    def _detail(resp: httpx.Response) -> str:
        try:
            body = resp.json()
            if isinstance(body, dict) and "detail" in body:
                return str(body["detail"])
        except Exception:
            pass
        return resp.text[:200]

    # ---------- 公共方法 ----------

    def create_order(self, order: dict, idempotency_key: str) -> OrderResult:
        """创建订单；自动处理重试、退避、幂等、限流、熔断。

        - 成功返回 OrderResult
        - 4xx 业务错误抛 ErpBusinessError（不重试）
        - 暂时性失败重试耗尽或熔断抛 ErpUnavailableError / CircuitOpenError
        """
        attempts = 0
        last_error = "unknown"
        while True:
            probe = self._before_attempt()
            if self._bucket is not None:
                self._bucket.acquire()
            attempts += 1
            try:
                resp = self._http.post(
                    "/erp/orders",
                    json=order,
                    headers={"Idempotency-Key": idempotency_key},
                )
            except httpx.TimeoutException as exc:
                last_error = f"请求超时: {exc}"
                self._record_failure(probe)
                if probe:
                    raise CircuitOpenError(f"熔断器半开探测失败: {last_error}", attempts=attempts) from exc
            except httpx.HTTPError as exc:
                last_error = f"网络错误: {exc}"
                self._record_failure(probe)
                if probe:
                    raise CircuitOpenError(f"熔断器半开探测失败: {last_error}", attempts=attempts) from exc
            else:
                if resp.status_code in (200, 201):
                    self._record_success()
                    body = resp.json()
                    return OrderResult(
                        erp_id=body["erp_id"],
                        order_no=body["order_no"],
                        status=body["status"],
                        replayed=resp.headers.get("Idempotency-Replayed") == "true",
                        attempts=attempts,
                    )
                if resp.status_code == 429:
                    # 限流：按服务端要求等待，不计入熔断（这是对方让我们慢一点，不是故障）
                    last_error = f"429 限流: {self._detail(resp)}"
                    if attempts > self.cfg.max_retries:
                        raise ErpUnavailableError(
                            f"重试 {attempts} 次后仍失败: {last_error}", attempts=attempts
                        )
                    delay = self._retry_after(resp)
                    self.cfg.sleep(delay if delay is not None else self._backoff(attempts))
                    continue
                if 400 <= resp.status_code < 500:
                    raise ErpBusinessError(resp.status_code, self._detail(resp))
                # 5xx：服务端暂时故障
                last_error = f"HTTP {resp.status_code}: {self._detail(resp)}"
                self._record_failure(probe)
                if probe:
                    raise CircuitOpenError(f"熔断器半开探测失败: {last_error}", attempts=attempts)

            # 走到这里说明本次是暂时性失败（超时/网络/5xx）
            if attempts > self.cfg.max_retries:
                raise ErpUnavailableError(
                    f"重试 {attempts} 次后仍失败: {last_error}", attempts=attempts
                )
            self.cfg.sleep(self._backoff(attempts))

    def get_order(self, order_no: str) -> dict | None:
        """查询订单（对账用）：存在返回订单数据，不存在返回 None。"""
        if self._bucket is not None:
            self._bucket.acquire()
        try:
            resp = self._http.get(f"/erp/orders/{order_no}")
        except httpx.HTTPError as exc:
            raise ErpUnavailableError(f"查询订单失败: {exc}", attempts=1) from exc
        if resp.status_code == 404:
            return None
        if resp.status_code == 200:
            return resp.json()
        raise ErpUnavailableError(f"查询订单失败: HTTP {resp.status_code}", attempts=1)

    def close(self):
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
