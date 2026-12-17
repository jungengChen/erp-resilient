"""模拟 ERP 服务测试。"""

from fastapi.testclient import TestClient

from app.mock_erp import FaultConfig, create_app


def make_client(**cfg) -> TestClient:
    return TestClient(create_app(FaultConfig(**cfg)))


def order_payload(order_no="SO-0001"):
    return {"order_no": order_no, "customer": "张三", "amount": 128.5}


def test_create_order_returns_201_and_can_be_fetched():
    client = make_client()

    resp = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})

    assert resp.status_code == 201
    body = resp.json()
    assert body["order_no"] == "SO-0001"
    assert body["erp_id"] == 1
    assert resp.headers.get("Idempotency-Replayed") is None

    got = client.get("/erp/orders/SO-0001")
    assert got.status_code == 200
    assert got.json()["erp_id"] == 1


def test_same_idempotency_key_replays_without_creating_duplicate():
    client = make_client()
    headers = {"Idempotency-Key": "same-key"}

    first = client.post("/erp/orders", json=order_payload(), headers=headers)
    second = client.post("/erp/orders", json=order_payload(), headers=headers)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.headers.get("Idempotency-Replayed") == "true"
    assert second.json() == first.json()
    assert client.get("/erp/_stats").json()["created"] == 1
    assert client.get("/erp/_stats").json()["replays"] == 1


def test_duplicate_order_no_with_different_key_returns_409():
    client = make_client()

    client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})
    resp = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k2"})

    assert resp.status_code == 409
    assert "duplicate" in resp.json()["detail"].lower()
    assert client.get("/erp/_stats").json()["duplicates_rejected"] == 1


def test_scripted_500_does_not_create_order():
    client = make_client(scripted=["500"])

    resp = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})

    assert resp.status_code == 500
    assert client.get("/erp/orders/SO-0001").status_code == 404
    stats = client.get("/erp/_stats").json()
    assert stats["created"] == 0
    assert stats["failures_injected"] == 1

    # 故障耗尽后恢复正常
    ok = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})
    assert ok.status_code == 201


def test_scripted_429_includes_retry_after_header():
    client = make_client(scripted=["429"], retry_after=0.25)

    resp = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})

    assert resp.status_code == 429
    assert float(resp.headers["Retry-After"]) == 0.25
    assert client.get("/erp/orders/SO-0001").status_code == 404


def test_lost_response_returns_504_but_order_is_created():
    client = make_client(scripted=["lost_response"])

    resp = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})

    assert resp.status_code == 504
    # 订单其实已经落库——客户端凭这个 504 无法判断成功与否
    assert client.get("/erp/orders/SO-0001").status_code == 200
    stats = client.get("/erp/_stats").json()
    assert stats["created"] == 1
    assert stats["failures_injected"] == 1

    # 用同一幂等键重试：返回已创建的那一单，不会重复建单
    replay = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})
    assert replay.status_code == 200
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert client.get("/erp/_stats").json()["created"] == 1


def test_random_failures_are_reproducible_with_seed():
    def run_once():
        client = make_client(failure_rate=0.5, seed=42)
        codes = [
            client.post("/erp/orders", json=order_payload(f"SO-{i}"), headers={"Idempotency-Key": f"k{i}"}).status_code
            for i in range(20)
        ]
        return codes

    first = run_once()
    second = run_once()

    assert first == second
    assert any(code != 201 for code in first)  # 确实注入了故障
    assert any(code == 201 for code in first)


def test_reset_clears_state_and_reconfigures():
    client = make_client()

    client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})
    resp = client.post("/erp/_reset", json={"scripted": ["503"]})

    assert resp.status_code == 200
    assert client.get("/erp/orders/SO-0001").status_code == 404
    assert client.get("/erp/_stats").json()["created"] == 0
    failed = client.post("/erp/orders", json=order_payload(), headers={"Idempotency-Key": "k1"})
    assert failed.status_code == 503
