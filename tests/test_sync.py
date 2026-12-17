"""存储与同步器测试：用 httpx.MockTransport 模拟 ERP。"""

import httpx

from app.client import ErpClient
from app.config import ClientConfig
from app.store import Store
from app.sync import OrderSyncer


class FakeErp:
    """可编程的假 ERP handler：记录所有请求，按 (method, path) 返回。"""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.idempotency_keys: list[str | None] = []
        self.orders: dict[str, dict] = {}
        self.post_fail_status: int | None = None
        self.get_fail = False
        self.next_id = 1

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if request.method == "POST":
            self.idempotency_keys.append(request.headers.get("Idempotency-Key"))
            if self.post_fail_status:
                return httpx.Response(self.post_fail_status, json={"detail": "injected"})
            import json

            body = json.loads(request.content)
            order = {
                "erp_id": self.next_id,
                "order_no": body["order_no"],
                "customer": body["customer"],
                "amount": body["amount"],
                "status": "created",
            }
            self.next_id += 1
            self.orders[body["order_no"]] = order
            return httpx.Response(201, json=order)
        # GET /erp/orders/{order_no}
        if self.get_fail:
            raise httpx.ReadTimeout("timed out", request=request)
        order_no = request.url.path.rsplit("/", 1)[-1]
        if order_no in self.orders:
            return httpx.Response(200, json=self.orders[order_no])
        return httpx.Response(404, json={"detail": "order not found"})


def make_syncer(erp: FakeErp, **overrides):
    sleeps: list[float] = []
    cfg = dict(
        base_url="http://erp.test",
        max_retries=0,
        backoff_base=0.01,
        jitter=0.0,
        circuit_failure_threshold=100,
        sleep=sleeps.append,
    )
    cfg.update(overrides)
    client = ErpClient(ClientConfig(**cfg), transport=httpx.MockTransport(erp))
    store = Store(":memory:")
    return OrderSyncer(store, client), store, erp, sleeps


def seed_orders(store: Store, count=2):
    keys = []
    for i in range(count):
        keys.append(store.add_order(f"SO-{i + 1}", "张三", 100.0 + i))
    return keys


def test_sync_all_pushes_pending_orders_and_marks_synced():
    syncer, store, erp, _ = make_syncer(FakeErp())
    keys = seed_orders(store, 2)

    report = syncer.sync_all()

    assert report.synced == 2
    assert report.failed == 0
    assert sorted(erp.idempotency_keys) == sorted(keys)
    assert store.stats()["synced"] == 2
    assert store.stats()["pending"] == 0
    order = store.get_order("SO-1")
    assert order["status"] == "synced"
    assert order["erp_id"] == 1


def test_sync_all_marks_dead_on_exhausted_retries():
    erp = FakeErp()
    erp.post_fail_status = 503
    syncer, store, erp, _ = make_syncer(erp)
    seed_orders(store, 1)

    report = syncer.sync_all()

    assert report.failed == 1
    assert report.synced == 0
    order = store.get_order("SO-1")
    assert order["status"] == "dead"
    assert order["attempts"] == 1
    assert "503" in order["last_error"]
    stats = store.stats()
    assert stats["dead"] == 1
    assert stats["synced"] == 0


def test_retry_dead_reconciles_existing_order_without_recreating():
    erp = FakeErp()
    erp.post_fail_status = 503
    syncer, store, erp, _ = make_syncer(erp)
    seed_orders(store, 1)
    syncer.sync_all()
    # 模拟"ERP 其实已经有这单"：直接放到服务端，但客户端还不知道
    erp.orders["SO-1"] = {"erp_id": 9, "order_no": "SO-1", "status": "created"}
    erp.calls.clear()
    erp.idempotency_keys.clear()

    report = syncer.retry_dead()

    assert report.reconciled == 1
    assert report.synced == 1
    assert report.failed == 0
    order = store.get_order("SO-1")
    assert order["status"] == "synced"
    assert order["erp_id"] == 9
    # 只查了单，没有再次 POST 下单
    assert [c for c in erp.calls if c[0] == "POST"] == []


def test_retry_dead_recreates_with_same_idempotency_key():
    erp = FakeErp()
    erp.post_fail_status = 503
    syncer, store, erp, _ = make_syncer(erp)
    keys = seed_orders(store, 1)
    syncer.sync_all()
    erp.post_fail_status = None
    erp.calls.clear()
    erp.idempotency_keys.clear()

    report = syncer.retry_dead()

    assert report.synced == 1
    assert report.failed == 0
    assert erp.idempotency_keys == keys  # 重推用的是原幂等键
    assert store.get_order("SO-1")["status"] == "synced"


def test_retry_dead_leaves_order_dead_when_still_failing():
    erp = FakeErp()
    erp.post_fail_status = 503
    syncer, store, erp, _ = make_syncer(erp)
    seed_orders(store, 1)
    syncer.sync_all()

    report = syncer.retry_dead()

    assert report.failed == 1
    assert report.synced == 0
    order = store.get_order("SO-1")
    assert order["status"] == "dead"
    assert order["attempts"] == 2


def test_retry_dead_falls_back_to_create_when_reconcile_query_fails():
    erp = FakeErp()
    erp.post_fail_status = 503
    syncer, store, erp, _ = make_syncer(erp)
    keys = seed_orders(store, 1)
    syncer.sync_all()
    erp.post_fail_status = None
    erp.get_fail = True  # 查单也超时——但用原幂等键重推依然安全
    erp.calls.clear()
    erp.idempotency_keys.clear()

    report = syncer.retry_dead()

    assert report.synced == 1
    assert erp.idempotency_keys == keys
    assert store.get_order("SO-1")["status"] == "synced"


def test_stats_reports_counts_and_rates():
    erp = FakeErp()
    syncer, store, erp, _ = make_syncer(erp)
    seed_orders(store, 3)
    # 手动把 SO-2 打成 dead，SO-3 保持 pending
    store.mark_synced("SO-1", 1)
    store.mark_dead("SO-2", "boom")

    stats = store.stats()

    assert stats["total"] == 3
    assert stats["synced"] == 1
    assert stats["dead"] == 1
    assert stats["pending"] == 1
    assert stats["delivered_rate"] == 1 / 3
    assert stats["total_attempts"] == 1


def test_store_add_order_generates_persistent_idempotency_key():
    store = Store(":memory:")

    key = store.add_order("SO-9", "李四", 1.0)

    assert key and store.get_order("SO-9")["idempotency_key"] == key
    assert store.get_order("SO-9")["status"] == "pending"
