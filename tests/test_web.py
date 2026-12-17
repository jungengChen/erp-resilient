"""Web 面板测试。"""

import os

from fastapi.testclient import TestClient

from web.app import app

# 测试里用更快的小规模实验，避免拖慢测试；真实页面默认 40 单
os.environ.setdefault("ERP_BENCH_COUNT", "12")

client = TestClient(app)


def test_home_page_shows_story_table_and_button():
    resp = client.get("/")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    html = resp.text
    for keyword in ["幂等", "指数退避", "熔断", "对账", "运行对比实验", "账实一致率"]:
        assert keyword in html


def test_benchmark_endpoint_returns_three_strategies():
    resp = client.post("/benchmark?count=12&fail_rate=0.35&seed=7")

    assert resp.status_code == 200
    data = resp.json()
    results = {r["strategy"]: r for r in data["results"]}
    assert set(results) == {"naive_no_retry", "naive_blind_retry", "hardened"}
    hardened = results["hardened"]
    assert hardened["client_success"] == 12
    assert hardened["lost"] == 0
    assert hardened["duplicate_rejects"] == 0
    assert hardened["final_consistency"] == 1.0


def test_benchmark_endpoint_accepts_zero_failure_rate():
    resp = client.post("/benchmark?count=6&fail_rate=0.0&seed=1")

    assert resp.status_code == 200
    for r in resp.json()["results"]:
        assert r["client_success"] == 6
        assert r["requests"] == 6


def test_benchmark_endpoint_rejects_invalid_failure_rate():
    resp = client.post("/benchmark?count=6&fail_rate=1.5&seed=1")

    assert resp.status_code == 422
