"""调参基准（bench.json）读写：从 core/tuning.py 拆出，由 tuning 再导出保持原接口。

读写在 ``core.tuner_cache``（CEN-02）：除了实测 tps，还包括模型/硬件/构建/探针指纹
与精调结果；这里保留旧函数名，避免调用方改动。
"""
from __future__ import annotations

from core import tuner_cache


def load_bench() -> dict:
    return tuner_cache.read_all()


def save_bench(role: str, entry: dict) -> None:
    tuner_cache.put_entry(role, entry)
