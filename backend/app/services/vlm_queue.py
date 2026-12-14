"""进程级 FIFO 排队闸（2026-11-18）。

官方布局是重调用（长 JSON + 可重试链，本机单轮 20~120s）。批量打标、详情页自动弥补、
手动重试三处同时进来时，必须**排队**而不是并发挤模型——挤了就是都变慢、都超时，
而且谁先完成不确定，用户看到的就是「插队」。

为什么是 FIFO 而不是普通 `threading.Lock`/`Semaphore`：后两者是抢占式的，同一个批量里
第 5 张可能比第 1 张先拿到槽位，进度面板上的顺序会乱；这里按到达顺序发号（ticket），
先来先跑。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Iterator


class GateTimeout(RuntimeError):
    """排队等到上限还没轮到自己（调用方转成 502，并说清前面还有几个）。"""


class FifoGate:
    """一次只放一个进场的排队闸；ticket 保证先来先跑。"""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._queue: deque[object] = deque()
        self._busy = False

    @property
    def waiting(self) -> int:
        """正在等的人数（不含正在跑的那个）。"""
        with self._cv:
            return max(0, len(self._queue) - (1 if self._busy else 0))

    @contextmanager
    def slot(self, *, wait_s: float, what: str = "任务") -> Iterator[None]:
        """排队拿槽位；超过 `wait_s` 秒没轮到就抛 `GateTimeout`。"""
        ticket = object()
        with self._cv:
            self._queue.append(ticket)
            deadline = time.monotonic() + max(0.0, wait_s)
            while True:
                if not self._busy and self._queue and self._queue[0] is ticket:
                    self._busy = True
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    self._queue.remove(ticket)
                    self._cv.notify_all()
                    ahead = max(0, len(self._queue))
                    raise GateTimeout(
                        f"{what}排队超时（等了 {int(wait_s)}s，前面还有 {ahead} 个）")
                self._cv.wait(left)
        try:
            yield
        finally:
            with self._cv:
                self._busy = False
                if self._queue and self._queue[0] is ticket:
                    self._queue.popleft()
                elif ticket in self._queue:  # pragma: no cover - 只在异常路径兜底
                    self._queue.remove(ticket)
                self._cv.notify_all()


#: 官方布局的排队闸（进程级）：图像侧所有重调用共用这一个，先来先跑。
moss_gate = FifoGate()
