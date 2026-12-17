"""网页面板：展示问题→方案对照表 + 一键运行对比实验。"""

from __future__ import annotations

import os

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse

from app.benchmark import run_benchmark

app = FastAPI(title="ERP 高可靠接口客户端 · 演示面板")

_PAGE = """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ERP 高可靠接口客户端 · 对比实验</title>
<style>
  :root { --ink:#1e293b; --muted:#64748b; --line:#e2e8f0; --accent:#4f46e5; --accent-soft:#eef2ff;
          --ok:#15803d; --ok-bg:#f0fdf4; --warn:#b45309; --warn-bg:#fffbeb; --bad:#b91c1c; --bad-bg:#fef2f2; }
  * { box-sizing: border-box; }
  body { margin:0; background:#f8fafc; color:var(--ink);
         font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif; line-height:1.65; }
  .wrap { max-width: 960px; margin: 0 auto; padding: 40px 20px 64px; }
  .badge { display:inline-block; font-size:12px; letter-spacing:.4px; color:var(--accent);
           background:var(--accent-soft); padding:4px 10px; border-radius:999px; }
  h1 { font-size:30px; margin:14px 0 8px; letter-spacing:-.3px; }
  .lead { color:var(--muted); font-size:15px; margin:0 0 30px; max-width: 720px; }
  h2 { font-size:18px; margin:34px 0 12px; }
  .card { background:#fff; border:1px solid var(--line); border-radius:12px; padding:6px 18px 14px; margin-bottom:16px; }
  table { width:100%; border-collapse:collapse; font-size:14px; }
  th { text-align:left; color:var(--muted); font-weight:600; font-size:12px; letter-spacing:.4px;
       padding:10px 8px; border-bottom:1px solid var(--line); white-space:nowrap; }
  td { padding:10px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
  tr:last-child td { border-bottom:none; }
  code { font-family: ui-monospace, Consolas, monospace; font-size:12.5px; background:#f1f5f9;
         padding:1px 5px; border-radius:5px; }
  .pill { display:inline-block; padding:1px 8px; border-radius:999px; font-size:12px; font-weight:600; }
  .pill.ok { color:var(--ok); background:var(--ok-bg); } .pill.warn { color:var(--warn); background:var(--warn-bg); }
  .pill.bad { color:var(--bad); background:var(--bad-bg); }
  .controls { display:flex; align-items:center; gap:14px; flex-wrap:wrap; margin-bottom:12px; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:10px 18px;
           font-size:14px; font-weight:600; cursor:pointer; transition:opacity .15s; }
  button:disabled { opacity:.55; cursor:default; }
  .hint { color:var(--muted); font-size:13px; }
  .note { color:var(--muted); font-size:12.5px; margin-top:10px; }
  .num { font-variant-numeric: tabular-nums; }
  pre { background:#0f172a; color:#e2e8f0; padding:16px 18px; border-radius:10px; overflow:auto;
        font-size:13px; line-height:1.7; margin:0; }
  .status { font-size:13px; color:var(--muted); }
</style>
</head>
<body>
<div class="wrap">
  <span class="badge">FastAPI · httpx · SQLite · 纯 Python 可跑</span>
  <h1>ERP 高可靠接口客户端</h1>
  <p class="lead">对接企业 ERP 时，接口会超时、会 500、会限流、会重复下单、还会“单下成功了但响应丢了”。
     这个项目把每个坑对应的解法都写进代码，并用一个会故意出故障的模拟 ERP 现场跑对比实验，证明加固确实有效。</p>

  <h2>问题 → 解决方案</h2>
  <div class="card" style="padding-top:0">
    <table>
      <thead><tr><th>会遇到的问题</th><th>原因</th><th>我的解法</th><th>效果</th></tr></thead>
      <tbody>
        <tr><td><b>请求超时 / 网络抖动</b></td><td>网络不稳定、对方响应慢</td>
            <td>设置超时 + 失败重试 + <b>指数退避</b> + 随机抖动</td><td><span class="pill ok">瞬时故障自动恢复</span></td></tr>
        <tr><td><b>重复下单</b></td><td>重试时不知道上一次是否成功</td>
            <td><b>幂等键</b> <code>Idempotency-Key</code>，每次重试都带同一个，服务端按它去重</td><td><span class="pill ok">重复单 = 0</span></td></tr>
        <tr><td><b>被限流 429</b></td><td>发得太快或对方限流</td>
            <td>优先按 <code>Retry-After</code> 等待 + 客户端令牌桶限流</td><td><span class="pill ok">不把对方打挂</span></td></tr>
        <tr><td><b>对方服务挂了</b></td><td>5xx 连续失败</td>
            <td><b>熔断</b>器：连续失败后快速失败，冷却后半开探测恢复</td><td><span class="pill ok">不白耗连接和线程</span></td></tr>
        <tr><td><b>响应丢了但单已下</b></td><td>订单已创建，响应返回 504</td>
            <td>失败落死信 + 重发前先查单<b>对账</b> + 原幂等键重推</td><td><span class="pill ok">丢失单 = 0</span></td></tr>
        <tr><td><b>不知道到底有没有用</b></td><td>没有量化</td>
            <td>自带故障注入模拟 ERP + 同 seed 可复现的对比实验</td><td><span class="pill ok">成功率 57.5% → 100%</span></td></tr>
      </tbody>
    </table>
  </div>

  <h2>现场对比实验</h2>
  <div class="card">
    <div class="controls">
      <button id="run">运行对比实验</button>
      <span class="hint">12～40 笔订单，模拟 ERP 随机注入 500 / 503 / 429 / 响应丢失，三种策略各跑一遍</span>
    </div>
    <table>
      <thead><tr><th>策略</th><th>客户端确认成功</th><th>账实一致率</th><th>丢失单</th><th>重复被拒 409</th><th>总请求</th></tr></thead>
      <tbody id="rows"><tr><td colspan="6" class="status">点上面按钮，现场跑一遍 →</td></tr></tbody>
    </table>
    <p class="note">
      <b>账实一致率</b>：客户端认为的结果与 ERP 实际订单一致的比例；
      <b>丢失单</b>：ERP 其实有单，但客户端以为失败（会财务对不上账）；
      <b>重复被拒</b>：重试撞上“单已存在”返回 409 的次数。
    </p>
  </div>

  <h2>命令行怎么跑</h2>
  <pre>python cli.py benchmark --count 40 --fail-rate 0.35 --seed 7   # 对比实验
python cli.py mock-server --port 8001 --fail-rate 0.3           # 起会出故障的模拟 ERP
python cli.py sync --erp-url http://127.0.0.1:8001 --count 20   # 推订单
python cli.py retry --erp-url http://127.0.0.1:8001             # 重发死信（先对账）
python cli.py stats                                             # 查看同步状态</pre>
</div>
<script>
const LABELS = { naive_no_retry: "朴素·不重试", naive_blind_retry: "朴素·盲目重试", hardened: "加固后" };
const btn = document.getElementById("run");
const rows = document.getElementById("rows");
btn.addEventListener("click", async () => {
  btn.disabled = true;
  rows.innerHTML = '<tr><td colspan="6" class="status">正在跑对比实验（约 2 秒）…</td></tr>';
  try {
    const resp = await fetch("/benchmark", { method: "POST" });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    rows.innerHTML = data.results.map(r => {
      const pct = (r.client_success / r.total * 100).toFixed(1);
      const cls = r.strategy === "hardened" ? "ok" : (r.strategy === "naive_blind_retry" ? "warn" : "bad");
      return `<tr>
        <td><b>${LABELS[r.strategy] || r.strategy}</b></td>
        <td class="num">${r.client_success}/${r.total}（${pct}%）</td>
        <td class="num">${(r.final_consistency * 100).toFixed(1)}%</td>
        <td class="num">${r.lost}</td>
        <td class="num">${r.duplicate_rejects}</td>
        <td class="num">${r.requests}</td>
      </tr>`;
    }).join("");
  } catch (err) {
    rows.innerHTML = '<tr><td colspan="6" class="status">运行失败：' + err.message + '</td></tr>';
  } finally { btn.disabled = false; }
});
</script>
</body>
</html>
"""


def _default_count() -> int:
    try:
        return int(os.environ.get("ERP_BENCH_COUNT", "40"))
    except ValueError:
        return 40


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _PAGE


@app.post("/benchmark")
def benchmark(
    count: int | None = Query(default=None, ge=1, le=200),
    fail_rate: float = Query(default=0.35, ge=0.0, le=1.0),
    seed: int = Query(default=7),
):
    n = count if count is not None else _default_count()
    results = run_benchmark(count=n, failure_rate=fail_rate, seed=seed)
    return {"count": n, "fail_rate": fail_rate, "seed": seed, "results": results}
