"""ErpClient 核心测试：用 httpx.MockTransport 模拟各种故障响应。"""

import httpx
import pytest

from app.client import (
    CircuitOpenError,
    ErpBusinessError,
    ErpClient,
    ErpUnavailableError,
)
from app.config import ClientConfig


class FakeClock:
    def __init__(self, start=0.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_client(handler, **overrides):
    sleeps: list[float] = []
    cfg = dict(
        base_url="http://erp.test",
        timeout=1.0,
        max_retries=3,
        backoff_base=0.1,
        backoff_factor=2.0,
        backoff_max=10.0,
        jitter=0.0,
        circuit_failure_threshold=100,
        circuit_recovery_time=10.0,
        rate_limit_per_sec=None,
        sleep=sleeps.append,
        clock=FakeClock(),
    )
    cfg.update(overrides)
    transport = httpx.MockTransport(handler)
    client = ErpClient(ClientConfig(**cfg), transport=transport)
    return client, sleeps


def order():
    return {"order_no": "SO-1", "customer": "张三", "amount": 10.0}


def test_retries_on_500_then_succeeds_with_exponential_backoff():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(500, json={"detail": "boom"})
        return httpx.Response(201, json={"erp_id": 7, "order_no": "SO-1", "status": "created"})

    client, sleeps = make_client(handler)

    result = client.create_order(order(), idempotency_key="key-1")

    assert result.erp_id == 7
    assert result.attempts == 3
    assert len(calls) == 3
    assert sleeps == [0.1, 0.2]  # 指数退避：base, base*2


def test_backoff_is_capped_at_max():
    def handler(request):
        return httpx.Response(503, json={"detail": "down"})

    client, sleeps = make_client(handler, max_retries=5, backoff_base=1.0, backoff_factor=10.0, backoff_max=3.0)

    with pytest.raises(ErpUnavailableError):
        client.create_order(order(), idempotency_key="key-1")

    assert sleeps == [1.0, 3.0, 3.0, 3.0, 3.0]


def test_jitter_adds_bounded_randomness():
    def handler(request):
        return httpx.Response(500, json={"detail": "boom"})

    client, sleeps = make_client(handler, max_retries=3, backoff_base=1.0, backoff_factor=2.0, jitter=0.5, seed=1)

    with pytest.raises(ErpUnavailableError):
        client.create_order(order(), idempotency_key="key-1")

    assert len(sleeps) == 3
    for base, actual in zip([1.0, 2.0, 4.0], sleeps):
        assert base <= actual <= base * 1.5


def test_does_not_retry_on_400_business_error():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(400, json={"detail": "amount invalid"})

    client, sleeps = make_client(handler)

    with pytest.raises(ErpBusinessError) as exc:
        client.create_order(order(), idempotency_key="key-1")

    assert exc.value.status_code == 400
    assert "amount invalid" in str(exc.value)
    assert len(calls) == 1
    assert sleeps == []


def test_409_duplicate_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(409, json={"detail": "duplicate order_no"})

    client, sleeps = make_client(handler)

    with pytest.raises(ErpBusinessError) as exc:
        client.create_order(order(), idempotency_key="key-1")

    assert exc.value.status_code == 409
    assert len(calls) == 1


def test_429_honors_retry_after_header():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"detail": "slow down"}, headers={"Retry-After": "0.7"})
        return httpx.Response(201, json={"erp_id": 1, "order_no": "SO-1", "status": "created"})

    client, sleeps = make_client(handler)

    result = client.create_order(order(), idempotency_key="key-1")

    assert result.attempts == 2
    assert sleeps == [0.7]


def test_timeout_is_retried_then_succeeds():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(201, json={"erp_id": 2, "order_no": "SO-1", "status": "created"})

    client, sleeps = make_client(handler)

    result = client.create_order(order(), idempotency_key="key-1")

    assert result.erp_id == 2
    assert result.attempts == 3
    assert len(sleeps) == 2


def test_gives_up_after_max_retries():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503, json={"detail": "down"})

    client, sleeps = make_client(handler, max_retries=3)

    with pytest.raises(ErpUnavailableError) as exc:
        client.create_order(order(), idempotency_key="key-1")

    assert exc.value.attempts == 4  # 首次 + 3 次重试
    assert len(calls) == 4
    assert len(sleeps) == 3


def test_idempotency_key_is_identical_on_every_attempt():
    keys = []

    def handler(request):
        keys.append(request.headers.get("Idempotency-Key"))
        if len(keys) < 3:
            return httpx.Response(500, json={"detail": "boom"})
        return httpx.Response(200, json={"erp_id": 3, "order_no": "SO-1", "status": "created"}, headers={"Idempotency-Replayed": "true"})

    client, _ = make_client(handler)

    result = client.create_order(order(), idempotency_key="stable-key")

    assert keys == ["stable-key", "stable-key", "stable-key"]
    assert result.replayed is True


def test_replayed_response_is_marked():
    def handler(request):
        return httpx.Response(200, json={"erp_id": 3, "order_no": "SO-1", "status": "created"}, headers={"Idempotency-Replayed": "true"})

    client, _ = make_client(handler)

    result = client.create_order(order(), idempotency_key="k")

    assert result.replayed is True
    assert result.erp_id == 3


def test_circuit_opens_after_consecutive_failures_and_fails_fast():
    clock = FakeClock()
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(500, json={"detail": "boom"})

    client, _ = make_client(
        handler,
        max_retries=0,
        circuit_failure_threshold=2,
        circuit_recovery_time=10.0,
        clock=clock,
    )

    for _ in range(2):
        with pytest.raises(ErpUnavailableError) as exc:
            client.create_order(order(), idempotency_key="k")
        assert not isinstance(exc.value, CircuitOpenError)

    assert len(calls) == 2

    # 熔断打开后：直接快速失败，不再发 HTTP 请求
    with pytest.raises(CircuitOpenError):
        client.create_order(order(), idempotency_key="k")
    assert len(calls) == 2


def test_half_open_probe_success_closes_circuit():
    clock = FakeClock()
    calls = []
    fail = {"on": True}

    def handler(request):
        calls.append(request)
        if fail["on"]:
            return httpx.Response(500, json={"detail": "boom"})
        return httpx.Response(201, json={"erp_id": 5, "order_no": "SO-1", "status": "created"})

    client, _ = make_client(
        handler, max_retries=0, circuit_failure_threshold=1, circuit_recovery_time=10.0, clock=clock
    )

    with pytest.raises(ErpUnavailableError):
        client.create_order(order(), idempotency_key="k")
    with pytest.raises(CircuitOpenError):
        client.create_order(order(), idempotency_key="k")
    assert len(calls) == 1

    clock.advance(11.0)
    fail["on"] = False
    result = client.create_order(order(), idempotency_key="k")
    assert result.erp_id == 5
    assert len(calls) == 2

    # 探测成功后熔断关闭，后续请求正常放行
    result2 = client.create_order(order(), idempotency_key="k2")
    assert result2.erp_id == 5
    assert len(calls) == 3


def test_half_open_probe_failure_reopens_circuit():
    clock = FakeClock()
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(500, json={"detail": "boom"})

    client, _ = make_client(
        handler, max_retries=0, circuit_failure_threshold=1, circuit_recovery_time=10.0, clock=clock
    )

    with pytest.raises(ErpUnavailableError):
        client.create_order(order(), idempotency_key="k")
    assert len(calls) == 1

    clock.advance(11.0)
    with pytest.raises(CircuitOpenError):
        client.create_order(order(), idempotency_key="k")
    assert len(calls) == 2  # 探测请求发出去了并失败

    # 失败后重新计时：立刻再请求仍是快速失败
    with pytest.raises(CircuitOpenError):
        client.create_order(order(), idempotency_key="k")
    assert len(calls) == 2


def test_token_bucket_rate_limits_requests():
    clock = FakeClock()
    sleeps: list[float] = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock.advance(seconds)

    def handler(request):
        return httpx.Response(201, json={"erp_id": 1, "order_no": "SO-1", "status": "created"})

    client, _ = make_client(
        handler,
        sleep=fake_sleep,
        clock=clock,
        rate_limit_per_sec=2.0,
        rate_burst=1,
    )

    for _ in range(3):
        client.create_order(order(), idempotency_key="k")

    # 突发 1 个，之后每个都要等 1/2 秒
    assert len(sleeps) == 2
    assert sleeps == [0.5, 0.5]


def test_get_order_returns_none_on_404_and_data_on_200():
    def handler(request):
        if request.url.path.endswith("/SO-1"):
            return httpx.Response(200, json={"erp_id": 1, "order_no": "SO-1", "status": "created"})
        return httpx.Response(404, json={"detail": "order not found"})

    client, _ = make_client(handler)

    assert client.get_order("SO-1")["erp_id"] == 1
    assert client.get_order("SO-404") is None
