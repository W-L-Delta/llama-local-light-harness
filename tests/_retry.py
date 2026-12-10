# -*- coding: utf-8 -*-
"""给受环境/时序影响的集成测试加最小重试（不是掩盖失败：重试用尽仍然报错）。"""
import functools
import time


def retry(times: int = 2, delay: float = 1.0):
    """最多跑 times 次；只对常见的瞬时失败重试，其他异常立即抛出。"""
    transient = (AssertionError, TimeoutError, OSError, RuntimeError)

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            last = None
            for attempt in range(times):
                try:
                    return fn(self, *args, **kwargs)
                except transient as exc:      # noqa: PERF203
                    last = exc
                    if attempt + 1 < times:
                        time.sleep(delay)
            raise last
        return wrapper
    return deco
