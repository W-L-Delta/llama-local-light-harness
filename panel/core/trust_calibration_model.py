# -*- coding: utf-8 -*-
"""信任校准的模型拟合/应用部分（纯函数，可 JSON 序列化）。

依赖 `core.trust_calibration` 的特征与信号；不联网、不读配置、默认不写磁盘。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
from pathlib import Path

from core.trust_calibration import (
    CALIBRATION_ENV,
    DEFAULT_MIN_SAMPLES,
    DEFAULT_RIDGE,
    FEATURE_NAMES,
    MAX_LOG_ADJUST,
    SCHEMA,
    _META_KEYS,
    _OFF_VALUES,
    _TEMPLATE_KEYS,
    _as_int,
    _clean_date,
    _clean_version,
    _finite_float,
    _nonneg_float,
    _positive_float,
    _round,
    _unit_float,
    analyze_model,
    feature_vector,
    quant_factor,
)


def _identity_coefficients() -> dict:
    return {name: 0.0 for name in FEATURE_NAMES}


def _coeffs_from_model(model) -> dict | None:
    if not isinstance(model, dict):
        return None
    raw = model.get("coefficients")
    if not isinstance(raw, dict):
        return None
    out = {}
    for name in FEATURE_NAMES:
        value = _finite_float(raw.get(name))
        if value is None:
            return None
        out[name] = value
    return out


def _solve_linear(matrix, vector) -> list[float] | None:
    """确定性高斯消元（部分主元）；奇异返回 None。"""
    n = len(vector)
    rows = []
    for i in range(n):
        row = [float(matrix[i][j]) for j in range(n)]
        row.append(float(vector[i]))
        rows.append(row)
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-12:
            return None
        if pivot != col:
            rows[col], rows[pivot] = rows[pivot], rows[col]
        pv = rows[col][col]
        for r in range(col + 1, n):
            factor = rows[r][col] / pv
            if factor == 0:
                continue
            for c in range(col, n + 1):
                rows[r][c] -= factor * rows[col][c]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        total = rows[r][n] - sum(rows[r][c] * out[c] for c in range(r + 1, n))
        out[r] = total / rows[r][r]
        if not math.isfinite(out[r]):
            return None
    return out


def _fresh_state() -> dict:
    p = len(FEATURE_NAMES)
    return {
        "normal_matrix": [[0.0] * p for _ in range(p)],
        "normal_vector": [0.0] * p,
        "y_sum_sq": 0.0,
        "sample_count": 0,
        "dropped_samples": 0,
        "clipped_samples": 0,
    }


def _state_from_previous(previous) -> dict:
    """从上一版模型恢复充分统计量；结构不合法就从零开始。"""
    fresh = _fresh_state()
    if not isinstance(previous, dict) or previous.get("schema") != SCHEMA:
        return fresh
    state = previous.get("state")
    if not isinstance(state, dict):
        return fresh
    p = len(FEATURE_NAMES)
    matrix = state.get("normal_matrix")
    vector = state.get("normal_vector")
    if not isinstance(matrix, list) or len(matrix) != p:
        return fresh
    if not isinstance(vector, list) or len(vector) != p:
        return fresh
    clean_matrix = []
    for row in matrix:
        if not isinstance(row, list) or len(row) != p:
            return fresh
        clean_row = []
        for value in row:
            number = _finite_float(value)
            if number is None or abs(number) > 1e12:
                return fresh
            clean_row.append(number)
        clean_matrix.append(clean_row)
    clean_vector = []
    for value in vector:
        number = _finite_float(value)
        if number is None or abs(number) > 1e12:
            return fresh
        clean_vector.append(number)
    y_sum_sq = _finite_float(state.get("y_sum_sq"))
    if y_sum_sq is None or abs(y_sum_sq) > 1e12:
        return fresh
    fresh["normal_matrix"] = clean_matrix
    fresh["normal_vector"] = clean_vector
    fresh["y_sum_sq"] = max(0.0, y_sum_sq)
    fresh["sample_count"] = max(0, _as_int(state.get("sample_count")))
    fresh["dropped_samples"] = max(0, _as_int(state.get("dropped_samples")))
    fresh["clipped_samples"] = max(0, _as_int(state.get("clipped_samples")))
    return fresh


def _observation_row(observation):
    """解析一条观测；返回 (特征向量, 对数残差) 或 None（坏数据）。"""
    if not isinstance(observation, dict):
        return None
    target = _positive_float(observation.get("observed_e_score"))
    if target <= 0:
        target = _positive_float(observation.get("observed_score"))
    if target <= 0:
        return None
    quant = str(observation.get("quant") or "")[:64]
    params = _positive_float(observation.get("params_b"))
    base_raw = observation.get("base_e_score")
    base = _positive_float(base_raw) if base_raw is not None else 0.0
    if params <= 0:
        if base <= 0:
            return None
        params = base / (quant_factor(quant) or 1.0)
    if base <= 0:
        base = params * quant_factor(quant)
    if base <= 0 or not math.isfinite(base):
        return None
    has_tools = observation.get("has_tools", True)
    meta = {}
    for key in _META_KEYS:
        if key in observation:
            meta[key] = observation[key]
    for key in _TEMPLATE_KEYS:
        if key in observation:
            meta[key] = observation[key]
    extra_meta = observation.get("meta")
    if isinstance(extra_meta, dict):
        for key in _META_KEYS + _TEMPLATE_KEYS:
            if key in extra_meta and key not in meta:
                meta[key] = extra_meta[key]
    family = str(observation.get("family") or "")
    rel = str(observation.get("rel") or observation.get("name") or "")
    analysis = analyze_model(params, meta, family=family, rel=rel,
                             has_tools=bool(has_tools))
    explicit_active = _positive_float(observation.get("active_params_b"))
    if explicit_active > 0:
        active = min(params, explicit_active)
        analysis["active_params_b"] = _round(active)
        analysis["effective_params_b"] = _round(active)
        analysis["active_ratio"] = _round(active / params, 6)
    y = math.log(target / base)
    if not math.isfinite(y):
        return None
    return feature_vector(analysis), y


def _build_coefficients(state: dict, ridge: float):
    p = len(FEATURE_NAMES)
    matrix = [row[:] for row in state["normal_matrix"]]
    vector = list(state["normal_vector"])
    for i in range(1, p):
        matrix[i][i] += max(0.0, ridge)
    if matrix[0][0] <= 0:
        return None, 0.0
    solved = _solve_linear(matrix, vector)
    if solved is None:
        return None, 0.0
    # 系数夹到可解释区间，避免外推时单个系数无限放大。
    solved = [max(-5.0, min(5.0, value)) for value in solved]
    coeffs = {name: _round(solved[i], 8) for i, name in enumerate(FEATURE_NAMES)}
    raw_matrix = state["normal_matrix"]
    cross = sum(coeffs[FEATURE_NAMES[i]] * state["normal_vector"][i]
                for i in range(p))
    quad = 0.0
    for i in range(p):
        for j in range(p):
            quad += coeffs[FEATURE_NAMES[i]] * raw_matrix[i][j] * coeffs[FEATURE_NAMES[j]]
    sse = state["y_sum_sq"] - 2.0 * cross + quad
    sse = max(0.0, sse)
    n = max(1, int(state["sample_count"]))
    return coeffs, math.sqrt(sse / n)


def _confidence(sample_count: int, min_samples: int, rmse: float) -> float:
    sample_factor = min(1.0, sample_count / max(1, min_samples * 4))
    fit_factor = 1.0 / (1.0 + max(0.0, rmse))
    return _round(max(0.0, min(1.0, sample_factor * fit_factor)), 3)


def _make_version(coefficients: dict, state: dict, min_samples: int,
                  day: str, ridge: float) -> str:
    payload = {
        "schema": SCHEMA,
        "coefficients": coefficients,
        "sample_count": int(state["sample_count"]),
        "dropped_samples": int(state["dropped_samples"]),
        "clipped_samples": int(state["clipped_samples"]),
        "min_samples": int(min_samples),
        "date": day,
        "ridge": _round(ridge, 8),
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    date_part = day.replace("-", "")[:8] or "unknown"
    return f"local-{date_part}-{digest}"


def fit_calibration(observations, *, previous=None,
                    min_samples: int = DEFAULT_MIN_SAMPLES,
                    ridge: float = DEFAULT_RIDGE,
                    date: str = "", version: str = "") -> dict:
    """用本地观测离线拟合/更新校准模型（确定性，无随机数）。

    观测是字典列表，至少包含 ``observed_e_score`` > 0，以及可推导基线得分的
    ``params_b`` + ``quant``（或直接给 ``base_e_score``）。可选字段：
    ``active_params_b`` / ``experts`` / ``experts_used`` /
    ``expert_shared_count`` / ``family`` / ``rel`` / ``has_tools`` /
    ``thinking_auto`` 等模板能力键。坏数据逐条丢弃并计数；有效样本数不足
    ``min_samples`` 时返回 fallback 模型（保留统计量供后续 update）。
    """
    min_n = max(1, min(10000, _as_int(min_samples, DEFAULT_MIN_SAMPLES)
                       or DEFAULT_MIN_SAMPLES))
    ridge_value = max(0.0, _nonneg_float(ridge)) if ridge is not None else DEFAULT_RIDGE
    day = _clean_date(date) or datetime.date.today().isoformat()
    state = _state_from_previous(previous)
    if observations is None:
        rows = []
    elif isinstance(observations, (list, tuple)):
        rows = list(observations)
    else:
        rows = [observations]
    good = dropped = clipped = 0
    p = len(FEATURE_NAMES)
    for observation in rows:
        parsed = _observation_row(observation)
        if parsed is None:
            dropped += 1
            continue
        x, y = parsed
        if abs(y) > 3.0:
            y = 3.0 if y > 0 else -3.0
            clipped += 1
        for i in range(p):
            xi = x[i]
            for j in range(p):
                state["normal_matrix"][i][j] += xi * x[j]
            state["normal_vector"][i] += xi * y
        state["y_sum_sq"] += y * y
        good += 1
    state["sample_count"] += good
    state["dropped_samples"] += dropped
    state["clipped_samples"] += clipped
    state["normal_matrix"] = [[_round(v, 10) for v in row]
                              for row in state["normal_matrix"]]
    state["normal_vector"] = [_round(v, 10) for v in state["normal_vector"]]
    state["y_sum_sq"] = _round(state["y_sum_sq"], 10)
    n = max(0, int(state["sample_count"]))
    total_dropped = max(0, int(state["dropped_samples"]))
    total_clipped = max(0, int(state["clipped_samples"]))
    coefficients, rmse = _build_coefficients(
        state, ridge_value if ridge is not None else DEFAULT_RIDGE)
    fitted = bool(coefficients is not None and n >= min_n)
    if fitted:
        status, fallback, fallback_reason = "fitted", False, ""
        basis = "local_observations"
        confidence = _confidence(n, min_n, rmse)
    else:
        coefficients = _identity_coefficients()
        status, fallback, basis = "fallback", True, "initial"
        if n < min_n:
            fallback_reason = f"有效样本不足（{n}/{min_n}）"
            if total_dropped:
                fallback_reason += f"，另有 {total_dropped} 条坏数据被丢弃"
        else:
            fallback_reason = "观测数据无法求解，沿用初判"
        confidence, rmse = 0.0, 0.0
    chosen_version = _clean_version(version) or _make_version(
        coefficients, state, min_n, day, ridge_value)
    return {
        "schema": SCHEMA,
        "version": chosen_version,
        "date": day,
        "status": status,
        "fallback": fallback,
        "fallback_reason": fallback_reason,
        "basis": basis,
        "model_source": "local_observations",
        "sample_count": n,
        "min_samples": min_n,
        "dropped_samples": total_dropped,
        "clipped_samples": total_clipped,
        "confidence": confidence,
        "fit_rmse": _round(rmse, 6),
        "ridge": _round(ridge_value, 8),
        "features": list(FEATURE_NAMES),
        "coefficients": coefficients,
        "state": state,
    }


def update_calibration(previous, observations, *, min_samples=None,
                       ridge=None, date: str = "", version: str = "") -> dict:
    """在上一版模型上追加观测并重新拟合（保留其统计量）。"""
    prev_min = (_as_int(previous.get("min_samples"), DEFAULT_MIN_SAMPLES)
                if isinstance(previous, dict) else DEFAULT_MIN_SAMPLES)
    prev_ridge = (_finite_float(previous.get("ridge"))
                  if isinstance(previous, dict) else None)
    return fit_calibration(
        observations,
        previous=previous,
        min_samples=prev_min if min_samples is None else min_samples,
        ridge=(prev_ridge if ridge is None and prev_ridge is not None
               else (DEFAULT_RIDGE if ridge is None else ridge)),
        date=date,
        version=version,
    )


def validate_calibration_model(model) -> tuple[bool, str]:
    """当前版本是否能安全应用到推荐；返回 (可用, 不可用原因)。"""
    if not isinstance(model, dict):
        return False, "缺少本地校准模型；沿用初判"
    if model.get("schema") != SCHEMA:
        return False, "校准模型 schema 不匹配；沿用初判"
    if model.get("status") != "fitted" or model.get("fallback"):
        reason = str(model.get("fallback_reason") or "").strip()
        return False, reason or "校准模型未拟合；沿用初判"
    min_n = max(1, _as_int(model.get("min_samples"), DEFAULT_MIN_SAMPLES)
                or DEFAULT_MIN_SAMPLES)
    n = max(0, _as_int(model.get("sample_count")))
    if n < min_n:
        return False, f"校准样本不足（{n}/{min_n}）；沿用初判"
    if _coeffs_from_model(model) is None:
        return False, "校准系数缺失或不合法；沿用初判"
    return True, ""


def _calibration_meta(status: str, applied: bool, version: str,
                      sample_count: int, min_samples: int,
                      dropped_samples: int, confidence: float,
                      fallback: bool, reason: str, basis: str,
                      coefficients, log_adjust: float,
                      multiplier: float) -> dict:
    return {
        "status": status,
        "applied": bool(applied),
        "version": version,
        "sample_count": sample_count,
        "min_samples": min_samples,
        "dropped_samples": dropped_samples,
        "confidence": confidence,
        "fallback": bool(fallback),
        "fallback_reason": reason,
        "basis": basis,
        "feature_names": list(FEATURE_NAMES),
        "coefficients": coefficients,
        "log_adjust": _round(log_adjust, 6),
        "multiplier": _round(multiplier, 6),
    }


def calibrate_score(base_score, analysis, model=None) -> dict:
    """对初始得分应用校准；没有可用模型时原样返回初始得分与回退原因。"""
    base = _nonneg_float(base_score)
    if model is None:
        return {
            "applied": False, "score": base, **{
                k: v for k, v in _calibration_meta(
                    "none", False, "", 0, DEFAULT_MIN_SAMPLES, 0, 0.0,
                    True, "缺少本地校准模型；沿用初判", "initial", None,
                    0.0, 1.0).items() if k != "applied"
            },
        }
    raw = model if isinstance(model, dict) else {}
    version = _clean_version(raw.get("version"))
    sample_count = max(0, _as_int(raw.get("sample_count")))
    min_n = max(1, _as_int(raw.get("min_samples"), DEFAULT_MIN_SAMPLES)
                or DEFAULT_MIN_SAMPLES)
    dropped = max(0, _as_int(raw.get("dropped_samples")))
    confidence = _unit_float(raw.get("confidence"))
    coeffs = _coeffs_from_model(raw)
    raw_status = str(raw.get("status") or "")
    status = raw_status if raw_status in ("fitted", "fallback", "none") else "invalid"
    ok, reason = validate_calibration_model(raw)
    if not ok:
        if status == "fitted":
            status = "invalid"
        return {
            "applied": False, "score": base, **{
                k: v for k, v in _calibration_meta(
                    status, False, version, sample_count, min_n, dropped,
                    confidence, True, reason, "initial", coeffs, 0.0, 1.0).items()
                if k != "applied"
            },
        }
    if base <= 0:
        return {
            "applied": False, "score": base, **{
                k: v for k, v in _calibration_meta(
                    "fitted", False, version, sample_count, min_n, dropped,
                    confidence, True, "基线得分为 0，无法校准", "initial",
                    coeffs, 0.0, 1.0).items() if k != "applied"
            },
        }
    x = feature_vector(analysis)
    z = sum(coeffs[name] * x[i] for i, name in enumerate(FEATURE_NAMES))
    if not math.isfinite(z):
        return {
            "applied": False, "score": base, **{
                k: v for k, v in _calibration_meta(
                    "fitted", False, version, sample_count, min_n, dropped,
                    confidence, True, "校准结果非有限值，沿用初判", "initial",
                    coeffs, 0.0, 1.0).items() if k != "applied"
            },
        }
    z = max(-MAX_LOG_ADJUST, min(MAX_LOG_ADJUST, z))
    multiplier = math.exp(z)
    return {
        "applied": True, "score": base * multiplier, **{
            k: v for k, v in _calibration_meta(
                "fitted", True, version, sample_count, min_n, dropped,
                confidence, False, "", "local_observations", coeffs,
                z, multiplier).items() if k != "applied"
        },
    }


def _read_model_file(raw: str):
    if not raw or raw.strip().lower() in _OFF_VALUES:
        return None
    try:
        data = json.loads(Path(raw).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def load_calibration(path=None):
    """按显式路径读取模型；未给路径时只读环境变量，未启用返回 None。"""
    raw = str(path or "").strip()
    if not raw:
        raw = str(os.environ.get(CALIBRATION_ENV) or "").strip()
    return _read_model_file(raw)


def calibration_from_env(env=None):
    """从环境变量加载本地校准模型；变量未设置/关闭时返回 None。"""
    source = os.environ if env is None else env
    raw = str(source.get(CALIBRATION_ENV) or "").strip()
    return _read_model_file(raw)


def save_calibration(path, model) -> str:
    """把模型写到显式路径（原子替换）；不写默认目录。"""
    raw = str(path or "").strip()
    if not raw or raw.lower() in _OFF_VALUES:
        raise ValueError("需要显式的校准文件路径")
    target = Path(raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(model, ensure_ascii=False, sort_keys=True, indent=2)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return str(target)
