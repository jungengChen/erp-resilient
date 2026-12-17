"""对比实验测试：同一批订单、同样故障率下三种策略的真实表现。"""

from app.benchmark import run_benchmark


def test_benchmark_returns_three_strategies_with_expected_columns():
    results = run_benchmark(count=30, failure_rate=0.35, seed=7)

    assert [r["strategy"] for r in results] == ["naive_no_retry", "naive_blind_retry", "hardened"]

    for r in results:
        assert r["total"] == 30
        assert 0 <= r["client_success"] <= 30
        assert 0 <= r["lost"] <= 30
        assert 0 <= r["final_consistency"] <= 1.0
        assert r["requests"] >= 30


def test_hardened_strategy_fully_consistent_with_zero_duplicates():
    results = {r["strategy"]: r for r in run_benchmark(count=30, failure_rate=0.35, seed=7)}
    hardened = results["hardened"]

    assert hardened["client_success"] == 30
    assert hardened["server_orders"] == 30
    assert hardened["lost"] == 0
    assert hardened["duplicate_rejects"] == 0
    assert hardened["final_consistency"] == 1.0


def test_naive_strategies_are_measurably_worse_than_hardened():
    results = {r["strategy"]: r for r in run_benchmark(count=30, failure_rate=0.35, seed=7)}
    no_retry = results["naive_no_retry"]
    blind = results["naive_blind_retry"]
    hardened = results["hardened"]

    assert no_retry["client_success"] < hardened["client_success"]
    assert no_retry["final_consistency"] < 1.0
    # 盲目重试：请求更多、有重复提交被拒、账实仍然不一致
    assert blind["requests"] > no_retry["requests"]
    assert blind["duplicate_rejects"] > 0
    assert blind["final_consistency"] < 1.0


def test_benchmark_is_reproducible_with_same_seed():
    first = run_benchmark(count=20, failure_rate=0.35, seed=11)
    second = run_benchmark(count=20, failure_rate=0.35, seed=11)

    assert first == second


def test_benchmark_without_failures_all_strategies_succeed():
    results = run_benchmark(count=10, failure_rate=0.0, seed=1)

    for r in results:
        assert r["client_success"] == 10
        assert r["requests"] == 10
        assert r["final_consistency"] == 1.0
        assert r["duplicate_rejects"] == 0
