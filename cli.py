"""ERP 高可靠客户端命令行工具。

用法示例：
  python cli.py benchmark --count 40 --fail-rate 0.35 --seed 7
  python cli.py mock-server --port 8001 --fail-rate 0.3 --seed 42
  python cli.py sync --erp-url http://127.0.0.1:8001 --db erp.db --count 20
  python cli.py retry --erp-url http://127.0.0.1:8001 --db erp.db
  python cli.py stats --db erp.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from app.benchmark import run_benchmark
from app.client import ErpClient
from app.config import ClientConfig
from app.mock_erp import FaultConfig, create_app
from app.store import Store
from app.sync import OrderSyncer

LABELS = {
    "naive_no_retry": "朴素·不重试",
    "naive_blind_retry": "朴素·盲目重试",
    "hardened": "加固后",
}


def _width(text: str) -> int:
    """终端显示宽度（中文占 2 格）。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def format_benchmark(results: list[dict], failure_rate: float | None = None) -> str:
    total = results[0]["total"] if results else 0
    rate_part = f"，故障率 {failure_rate * 100:.0f}%" if failure_rate is not None else ""
    lines = [
        f"对比实验：订单数 {total}{rate_part}（同 seed 结果可复现）",
        "",
        _pad("策略", 18)
        + _pad("客户端确认成功", 20)
        + _pad("账实一致率", 14)
        + _pad("丢失单", 10)
        + _pad("重复被拒(409)", 16)
        + "总请求",
    ]
    for r in results:
        success = f"{r['client_success']}/{r['total']} ({r['client_success'] / r['total'] * 100:.1f}%)"
        lines.append(
            _pad(LABELS.get(r["strategy"], r["strategy"]), 18)
            + _pad(success, 20)
            + _pad(f"{r['final_consistency'] * 100:.1f}%", 14)
            + _pad(str(r["lost"]), 10)
            + _pad(str(r["duplicate_rejects"]), 16)
            + str(r["requests"])
        )
    return "\n".join(lines)


def _print_stats(store: Store):
    s = store.stats()
    print(f"订单总数: {s['total']}")
    print(f"已送达: {s['synced']}")
    print(f"待处理: {s['pending']}")
    print(f"死信: {s['dead']}")
    print(f"送达率: {s['delivered_rate'] * 100:.1f}%")
    print(f"失败尝试累计: {s['total_attempts']}")
    print(f"事件流水: {s['events']}")


def _make_client(erp_url: str) -> ErpClient:
    return ErpClient(
        ClientConfig(
            base_url=erp_url,
            timeout=2.0,
            max_retries=3,
            backoff_base=0.05,
            backoff_factor=2.0,
            backoff_max=1.0,
            jitter=0.2,
            circuit_failure_threshold=6,
            circuit_recovery_time=0.5,
        )
    )


def cmd_benchmark(args) -> int:
    results = run_benchmark(count=args.count, failure_rate=args.fail_rate, seed=args.seed)
    print(format_benchmark(results, failure_rate=args.fail_rate))
    return 0


def cmd_mock_server(args) -> int:
    app = create_app(FaultConfig(failure_rate=args.fail_rate, seed=args.seed))
    print(f"模拟 ERP 已启动: http://127.0.0.1:{args.port}  (故障率 {args.fail_rate}, seed {args.seed})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def cmd_sync(args) -> int:
    store = Store(args.db)
    try:
        if args.count > 0:
            existing = {o["order_no"] for o in store.list_orders()}
            made, i = 0, 1
            while made < args.count:
                order_no = f"SO-{i:04d}"
                if order_no not in existing:
                    store.add_order(order_no, f"客户{i:02d}", round(10.5 + i, 2))
                    made += 1
                i += 1
            print(f"已加入 {args.count} 条待推送订单")

        with _make_client(args.erp_url) as client:
            syncer = OrderSyncer(store, client)
            report = syncer.sync_all()
            synced_extra = 0
            if args.retry:
                extra = syncer.retry_dead()
                synced_extra = extra.synced
                print(f"死信重发：成功 {extra.synced}（其中对账确认 {extra.reconciled}），仍失败 {extra.failed}")
        print(f"同步完成：成功 {report.synced + synced_extra}，失败 {report.failed}")
        s = store.stats()
        print(
            f"当前状态：总计 {s['total']} | 已送达 {s['synced']} | 待处理 {s['pending']} | "
            f"死信 {s['dead']} | 送达率 {s['delivered_rate'] * 100:.1f}%"
        )
    finally:
        store.close()
    return 0


def cmd_retry(args) -> int:
    store = Store(args.db)
    try:
        with _make_client(args.erp_url) as client:
            report = OrderSyncer(store, client).retry_dead()
        print(f"死信重发完成：成功 {report.synced}（其中对账确认 {report.reconciled}），仍失败 {report.failed}")
        s = store.stats()
        print(
            f"当前状态：总计 {s['total']} | 已送达 {s['synced']} | 待处理 {s['pending']} | "
            f"死信 {s['dead']} | 送达率 {s['delivered_rate'] * 100:.1f}%"
        )
    finally:
        store.close()
    return 0


def cmd_stats(args) -> int:
    if args.db != ":memory:" and not Path(args.db).exists():
        print(f"数据库不存在: {args.db}", file=sys.stderr)
        return 1
    store = Store(args.db)
    try:
        _print_stats(store)
    finally:
        store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ERP 高可靠接口客户端")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("benchmark", help="运行三种策略的对比实验")
    p.add_argument("--count", type=int, default=40, help="订单数")
    p.add_argument("--fail-rate", type=float, default=0.35, help="模拟 ERP 故障率 (0~1)")
    p.add_argument("--seed", type=int, default=7, help="随机种子（保证可复现）")
    p.set_defaults(func=cmd_benchmark)

    p = sub.add_parser("mock-server", help="启动会故意出故障的模拟 ERP")
    p.add_argument("--port", type=int, default=8001)
    p.add_argument("--fail-rate", type=float, default=0.3)
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(func=cmd_mock_server)

    p = sub.add_parser("sync", help="新增待推订单并同步到 ERP")
    p.add_argument("--erp-url", default="http://127.0.0.1:8001")
    p.add_argument("--db", default="erp.db")
    p.add_argument("--count", type=int, default=10, help="本次新增多少条订单；0 表示只推已有")
    p.add_argument("--retry", action="store_true", help="同步后顺便重发死信")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("retry", help="重发死信（先对账，再用原幂等键重推）")
    p.add_argument("--erp-url", default="http://127.0.0.1:8001")
    p.add_argument("--db", default="erp.db")
    p.set_defaults(func=cmd_retry)

    p = sub.add_parser("stats", help="查看本地订单同步状态")
    p.add_argument("--db", default="erp.db")
    p.set_defaults(func=cmd_stats)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
