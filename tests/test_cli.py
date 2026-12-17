"""CLI 测试：用 subprocess 调用真实命令。"""

import os
import subprocess
import sys
from pathlib import Path

from app.benchmark import running_mock_erp
from app.mock_erp import FaultConfig

ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args, timeout=60):
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run(
        [sys.executable, "cli.py", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=timeout,
    )


def test_cli_benchmark_prints_comparison_table():
    proc = run_cli("benchmark", "--count", "12", "--fail-rate", "0.35", "--seed", "7")

    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "朴素" in out
    assert "加固后" in out
    assert "100.0%" in out
    assert "账实一致率" in out


def test_cli_sync_and_stats_real_erp(tmp_path):
    db = str(tmp_path / "orders.db")
    with running_mock_erp(failure_rate=0.0, seed=1) as handle:
        proc = run_cli("sync", "--erp-url", handle.base_url, "--db", db, "--count", "8")
        assert proc.returncode == 0, proc.stderr
        assert "成功 8" in proc.stdout
        assert len(handle.state.orders) == 8

    stats = run_cli("stats", "--db", db)
    assert stats.returncode == 0, stats.stderr
    assert "已送达: 8" in stats.stdout
    assert "死信: 0" in stats.stdout


def test_cli_sync_then_retry_recovers_dead_letters(tmp_path):
    db = str(tmp_path / "dead.db")
    with running_mock_erp(failure_rate=1.0, seed=1) as handle:
        proc = run_cli("sync", "--erp-url", handle.base_url, "--db", db, "--count", "3")
        assert proc.returncode == 0, proc.stderr
        assert "失败 3" in proc.stdout

        # 故障恢复后重发死信
        handle.state.reset(FaultConfig(failure_rate=0.0))
        retry = run_cli("retry", "--erp-url", handle.base_url, "--db", db)
        assert retry.returncode == 0, retry.stderr
        assert "成功 3" in retry.stdout
        assert len(handle.state.orders) == 3

    stats = run_cli("stats", "--db", db)
    assert "已送达: 3" in stats.stdout
    assert "死信: 0" in stats.stdout


def test_cli_stats_missing_db_returns_error(tmp_path):
    missing = str(tmp_path / "nope.db")

    proc = run_cli("stats", "--db", missing)

    assert proc.returncode == 1
    assert "不存在" in proc.stderr or "不存在" in proc.stdout
