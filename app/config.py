"""客户端配置。所有可调参数集中在这里，便于测试注入假时钟/假 sleep。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class ClientConfig:
    base_url: str = "http://127.0.0.1:8000"
    timeout: float = 5.0
    # 首次请求之外，最多再重试几次
    max_retries: int = 3
    # 指数退避：base * factor^(n-1)，封顶 backoff_max
    backoff_base: float = 0.2
    backoff_factor: float = 2.0
    backoff_max: float = 10.0
    # 抖动比例：0 表示不加抖动；0.5 表示实际等待在 [delay, 1.5*delay] 之间随机
    jitter: float = 0.1
    # 熔断：连续失败达到阈值 → 打开；经过 recovery_time 秒 → 半开放一个探测请求
    circuit_failure_threshold: int = 5
    circuit_recovery_time: float = 30.0
    # 令牌桶限流：每秒补充多少个令牌；None 表示关闭
    rate_limit_per_sec: float | None = None
    rate_burst: int | None = None
    seed: int | None = None
    sleep: Callable[[float], None] = field(default=time.sleep)
    clock: Callable[[], float] = field(default=time.monotonic)
