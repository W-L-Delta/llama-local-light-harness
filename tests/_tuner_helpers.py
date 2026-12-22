# -*- coding: utf-8 -*-
"""精调（tuner）测试的共享构造器（非测试模块：名字不以 test 开头）。"""


def probes_for(metric: float) -> dict:
    """构造三类 probe 结果，使 probe_metric 都等于 metric。"""
    total_ms = 20000.0 / max(metric, 0.001) if metric > 0 else 0.0
    return {
        "short": {"ok": True, "decode_tps": metric},
        "long": {"ok": True, "decode_tps": metric, "prefill_tps": metric},
        "tools": {"ok": True, "prompt_n": 10, "predicted_n": 10, "total_ms": total_ms},
    }
