# -*- coding: utf-8 -*-
"""控制台业务动作：应用参数、常驻重启、保活开关、跑一次对话测速。

做成 mixin 而不是函数：路由里是 h._apply(payload) 这样的调用，混进来 MRO 不变。
"""
from __future__ import annotations

import os
import time

from config import backup_conf, cfg_get, parse_conf, resolve_path, update_conf
from core.drafthead import (DRAFT_TYPES, default_draft_n_max,
                            normalize_draft_type)
from core.engram import validate_external
from core.extra_args import apply_guard
from core.card_loraconf import card_payload_updates
from core.helpers import as_bool, max_tokens_cap
from core.jobrunner import JOB
from core.panelpaths import log
from core.panelproc import (CACHE_TYPES, health, http_json, loaded_model,
                            pool_cfg, pool_instance_cmd, pool_port_map,
                            server_port, set_keepalive)
from core import tuner_cache
from core.tuning import hardware_snapshot
from models import (SAMPLING_KEYS, all_roles, as_int, build_models, card_available,
                    first_available_role, gguf_meta, save_vision)


class OpsMixin:
    # ---- 业务 ----
    def _apply(self, payload: dict):
        if JOB.snapshot()["running"]:
            return self._error("已有操作在进行中，请稍候", 409)
        from core.tuner import TUNER
        if TUNER.snapshot().get("running"):
            return self._error("自动精调进行中，完成后再应用参数", 409)

        values = parse_conf()
        models_now = build_models(values)
        requested = str(payload.get("model") or "").strip().lower()
        role = requested or str(cfg_get(values, "models", "active", "") or "").lower()
        if role not in all_roles(values):
            return self._error(f"未知模型: {role}")
        if not card_available(models_now.get(role)):
            if requested:
                # 显式选中空槽（例如被清空的 base）：给明确提示，不写配置也不启动
                return self._error(
                    f"「{role}」是空槽（没有模型文件），不能应用启动参数；"
                    "请选一张有模型的卡，或在「＋ 新建模型卡」里建一张", 400)
            # 激活卡是空槽（例如 base 被清空）：自动落到第一张有模型的卡
            role = first_available_role(values, models_now)
            if not role:
                return self._error("没有可用的模型卡（全是空槽或文件不存在），先配置一张模型卡", 409)

        section = "gpu" if role == "base" else role
        ngl = as_int(payload.get("ngl"), -1)
        ctx = as_int(payload.get("ctx"), -1)
        threads = as_int(payload.get("threads"), -1)
        parallel = as_int(payload.get("parallel"), -1)
        ctk = str(payload.get("ctk") or "").lower()
        ctv = str(payload.get("ctv") or "").lower()
        fa = as_bool(payload.get("flash_attn"))
        vision = as_bool(payload.get("vision"))   # 家族过滤在下面统一处理

        if not 0 <= ngl <= 256:
            return self._error("-ngl 需在 0..256 之间")
        if not 512 <= ctx <= 1048576:
            return self._error("上下文需在 512..1048576 之间")
        if not 1 <= threads <= 64:
            return self._error("线程数需在 1..64 之间")
        if not 1 <= parallel <= 16:
            return self._error("并发槽需在 1..16 之间")
        # 批处理线程（W7-01）：留空 = 跟随 --threads；只在该键出现时写，避免老客户端抹掉配置
        threads_batch = str(payload.get("threads_batch") or "").strip()
        if threads_batch:
            if not threads_batch.isdigit() or not 1 <= int(threads_batch) <= 256:
                return self._error("批处理线程需在 1..256 之间（留空 = 跟随线程）")
        # 批大小（W7-02）：1..8192；ubatch 必须 <= batch（没改的那一侧按配置/默认值算）
        batch_size = str(payload.get("batch_size") or "").strip()
        ubatch_size = str(payload.get("ubatch_size") or "").strip()
        for label, raw in (("批大小", batch_size), ("微批大小", ubatch_size)):
            if raw and (not raw.isdigit() or not 1 <= int(raw) <= 8192):
                return self._error(f"{label}需在 1..8192 之间（留空 = llama.cpp 默认）")
        eff_batch = (batch_size
                     or str(cfg_get(values, section, "batch_size", "") or "").strip()
                     or str(cfg_get(values, "server", "batch_size", "") or "").strip())
        eff_ubatch = (ubatch_size
                      or str(cfg_get(values, section, "ubatch_size", "") or "").strip()
                      or str(cfg_get(values, "server", "ubatch_size", "") or "").strip())
        if eff_batch or eff_ubatch:
            batch_num = int(eff_batch) if eff_batch.isdigit() else 2048
            ubatch_num = int(eff_ubatch) if eff_ubatch.isdigit() else 512
            if ubatch_num > batch_num:
                if not eff_ubatch:
                    return self._error("批大小（-b）不能小于微批默认值 512：请同时设置微批（-ub）")
                return self._error("微批（-ub）不能大于批大小（-b）：%d > %d" % (ubatch_num, batch_num))
        # 连续批处理（W7-03）：默认开；显式关闭才写 false。前端传的是布尔，别用 `or ""` 把 False 吞掉
        cont_raw = payload.get("cont_batching")
        if isinstance(cont_raw, bool):
            cont_batching = "true" if cont_raw else "false"
        else:
            cont_batching = str(cont_raw or "").strip().lower()
        if cont_batching and cont_batching not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            return self._error("连续批处理只能是 true / false")
        # 卸载 / 内存（W7-07）：布尔 + 0..256；--cpu-moe 与 --n-cpu-moe 二选一
        offload_flags: dict[str, bool] = {}
        for key in ("no_kv_offload", "no_op_offload", "mlock", "no_mmap", "cpu_moe"):
            if key not in payload:
                continue
            raw = payload.get(key)
            if isinstance(raw, bool):
                offload_flags[key] = raw
                continue
            text = str(raw or "").strip().lower()
            if text not in ("", "true", "false", "1", "0", "yes", "no", "on", "off"):
                return self._error(f"{key} 只能是 true / false")
            offload_flags[key] = text in ("true", "1", "yes", "on")
        n_cpu_moe = 0
        if "n_cpu_moe" in payload:
            raw = str(payload.get("n_cpu_moe") or "").strip()
            if raw:
                if not raw.isdigit() or not 0 <= int(raw) <= 256:
                    return self._error("--n-cpu-moe 需在 0..256 之间（0 = 不启用）")
                n_cpu_moe = int(raw)
        if offload_flags.get("cpu_moe") and n_cpu_moe:
            return self._error("--cpu-moe 与 --n-cpu-moe 只能二选一")
        # CEN-01：MoE 专家 GPU 缓存 —— 0..1048576 MiB；份额 0..1（留空 = 不传）
        moe_cache_mib = 0
        if "moe_cache_mib" in payload:
            raw = str(payload.get("moe_cache_mib") or "").strip()
            if raw:
                if not raw.isdigit() or not 0 <= int(raw) <= 1048576:
                    return self._error("--moe-cache-mib 需在 0..1048576 之间（0 = 不启用）")
                moe_cache_mib = int(raw)
        moe_cache_share = ""
        if "moe_cache_cpu_share" in payload:
            raw = str(payload.get("moe_cache_cpu_share") or "").strip()
            if raw:
                try:
                    share_v = float(raw)
                except ValueError:
                    return self._error("--moe-cache-cpu-share 需是 0..1 之间的数字（留空 = 默认）")
                if share_v != share_v or not 0.0 <= share_v <= 1.0:
                    return self._error("--moe-cache-cpu-share 需在 0..1 之间（留空 = 默认）")
                moe_cache_share = raw
        if ctk not in CACHE_TYPES or ctv not in CACHE_TYPES:
            return self._error("KV cache 类型不支持")

        updates = {
            section: {
                "n_gpu_layers": str(ngl),
                "ctx_size": str(ctx),
                "cache_type_k": ctk,
                "cache_type_v": ctv,
                "flash_attn": "on" if fa else "off",
                # 线程/并发/视觉都按卡写（启动器按卡读、回落 [server]/[gpu]；W7-04）
                "threads": str(threads),
                "parallel": str(parallel),
                "vision": "true" if vision else "false",
            },
        }
        if "threads_batch" in payload:
            # 空串 = 显式清空（跟随 threads），所以这里按 payload 是否带键决定写不写
            updates[section]["threads_batch"] = threads_batch
        if "batch_size" in payload:
            updates[section]["batch_size"] = batch_size
        if "ubatch_size" in payload:
            updates[section]["ubatch_size"] = ubatch_size
        if "cont_batching" in payload:
            updates[section]["cont_batching"] = (
                "false" if cont_batching in ("false", "0", "no", "off") else "true")
        for key, on in offload_flags.items():
            updates[section][key] = "true" if on else "false"
        if "n_cpu_moe" in payload:
            updates[section]["n_cpu_moe"] = str(n_cpu_moe)
        if "moe_cache_mib" in payload:
            updates[section]["moe_cache_mib"] = str(moe_cache_mib)
        if "moe_cache_cpu_share" in payload:
            updates[section]["moe_cache_cpu_share"] = moe_cache_share
        # 记住这个模型对视觉投影的意愿（换模型再切回来时恢复）
        try:
            save_vision(role, vision)
        except ValueError:
            pass
        _ri = all_roles(values).get(role) or {}
        _info = build_models(values).get(role) or {}
        if not _info.get("vision_ok"):
            # 投影缺失或与模型名不匹配时不能开视觉，否则 llama-server 起不来
            updates[section]["vision"] = "false"
            log(f"vision disabled for {role}: {_info.get('vision_reason') or '不可用'}")
        # 模型卡资源键（lora_enabled / lora_scales / skills_enabled）：只在 payload 带键时写
        card_err, card_upd = card_payload_updates(payload, section, values)
        if card_err:
            return self._error(card_err)
        updates[section].update(card_upd)

        sampling = {}
        for key in SAMPLING_KEYS:
            raw = payload.get(key)
            if raw in (None, ""):
                continue
            text = str(raw).strip()
            try:
                float(text)
            except ValueError:
                return self._error(f"采样参数 {key} 不是数字：{text}")
            sampling[key] = text
        if "temp" in sampling and not 0.0 <= float(sampling["temp"]) <= 2.0:
            return self._error("temperature 需在 0..2 之间")
        if "top_p" in sampling and not 0.0 <= float(sampling["top_p"]) <= 1.0:
            return self._error("top_p 需在 0..1 之间")
        if "top_k" in sampling and not 0 <= int(float(sampling["top_k"])) <= 256:
            return self._error("top_k 需在 0..256 之间")
        if "repeat_last_n" in sampling and not 0 <= int(float(sampling["repeat_last_n"])) <= 8192:
            return self._error("repeat_last_n 需在 0..8192 之间")
        if sampling:
            # 写进该模型自己的段，互不影响
            updates.setdefault(section, {}).update(sampling)

        # ---- 模型卡高级项：extra_args / 草稿头（MTP / DSpark / Eagle3）（B-10：只在该键出现时写）----
        # 老客户端/最小 payload 只改 ngl/ctx 等基础项时，不能把卡上已有的草稿头/extra_args
        # 清空；与同函数里 draft_*/Engram/卸载 flags 的「带键才写」约定保持一致。
        extra_args = " ".join(str(payload.get("extra_args") or "").split())[:600]
        mtp_on = as_bool(payload.get("mtp"))
        mtp_rel = str(payload.get("mtp_model") or "").strip()
        mtp_key = "mtp" in payload
        mtp_model_key = "mtp_model" in payload
        # 草稿头类型：仅在 payload 带键时写入；只允许 mtp / dspark / eagle3
        draft_type_payload = ""
        if "draft_type" in payload:
            draft_type_raw = str(
                payload.get("draft_type") if payload.get("draft_type") is not None else "").strip()
            if draft_type_raw.lower() not in DRAFT_TYPES:
                return self._error(f"草稿头类型只能是 mtp / dspark / eagle3：{draft_type_raw}")
            draft_type_payload = draft_type_raw.lower()
        # 生效类型：payload 带键用 payload；否则沿用卡上现值；缺省按 mtp
        draft_type_eff = (draft_type_payload if "draft_type" in payload
                          else normalize_draft_type(_info.get("draft_type")))
        # 生效值：带了键用 payload，没带沿用卡上现值（校验与冲突检测都按生效值算）
        mtp_on_eff = mtp_on if mtp_key else bool(_info.get("mtp"))
        mtp_rel_eff = mtp_rel if mtp_model_key else str(_info.get("mtp_model") or "").strip()
        if mtp_rel_eff and (mtp_on_eff or mtp_model_key):
            mtp_path = resolve_path(mtp_rel_eff)
            if not mtp_path.is_file() or mtp_path.suffix.lower() != ".gguf":
                return self._error("草稿头文件不存在或不是 .gguf：" + mtp_rel_eff)
        # DSpark / Eagle3 必须有独立草稿头文件（.gguf）；MTP 可以留空使用模型内置 MTP 头
        if draft_type_eff in ("dspark", "eagle3") and mtp_on_eff and not mtp_rel_eff:
            draft_label = "Eagle3" if draft_type_eff == "eagle3" else "DSpark"
            return self._error(f"{draft_label} 草稿头需要选择草稿头文件（.gguf）")
        if "extra_args" in payload:
            updates.setdefault(section, {})["extra_args"] = extra_args
        if "draft_type" in payload:
            updates[section]["draft_type"] = draft_type_payload
        if mtp_key:
            updates[section]["mtp"] = "true" if mtp_on else "false"
        if mtp_model_key:
            updates[section]["mtp_model"] = mtp_rel.replace("/", os.sep).replace("\\", os.sep)

        # ---- 草稿头（MTP / DSpark / Eagle3）参数（W7-06）：-td / -tbd / --spec-draft-n-max / --spec-draft-n-min ----
        # 只在该键出现时写，老客户端不会抹掉手写值；空线程 = 跟随；n-max 空 = 按类型默认。
        draft_threads = str(payload.get("draft_threads") or "").strip()
        draft_threads_batch = str(payload.get("draft_threads_batch") or "").strip()
        for label, raw in (("草稿线程", draft_threads), ("草稿批处理线程", draft_threads_batch)):
            if raw and (not raw.isdigit() or not 1 <= int(raw) <= 256):
                return self._error(f"{label}需在 1..256 之间（留空 = 跟随）")
        draft_n_max = str(payload.get("draft_n_max") or "").strip()
        draft_n_min = str(payload.get("draft_n_min") or "").strip()
        for label, raw, lo, hi in (("草稿最多 token", draft_n_max, 1, 256),
                                   ("草稿最少 token", draft_n_min, 0, 256)):
            if raw and (not raw.isdigit() or not lo <= int(raw) <= hi):
                return self._error(f"{label}需在 {lo}..{hi} 之间")
        d_threads_eff = (draft_threads if "draft_threads" in payload
                         else str(_info.get("draft_threads") or ""))
        d_threads_batch_eff = (draft_threads_batch if "draft_threads_batch" in payload
                               else str(_info.get("draft_threads_batch") or ""))
        # 默认 n-max：MTP 2；Eagle3 3；DSpark 优先草稿头 block size（dflash.block_size），读不到 7
        draft_block = as_int(_info.get("draft_block_size"), 0)
        if draft_type_eff == "dspark" and mtp_rel_eff and draft_block <= 0:
            try:
                draft_block = as_int(
                    gguf_meta(str(resolve_path(mtp_rel_eff))).get("draft_block_size"), 0)
            except Exception:  # noqa: BLE001  读不到元数据就退回默认 7
                draft_block = 0
        d_n_max_default = default_draft_n_max(draft_type_eff, draft_block)
        d_n_max_eff = ((draft_n_max or d_n_max_default) if "draft_n_max" in payload
                       else str(_info.get("draft_n_max") or d_n_max_default))
        d_n_min_eff = (draft_n_min if "draft_n_min" in payload
                       else str(_info.get("draft_n_min") or ""))
        if as_int(d_n_min_eff, 0) > as_int(d_n_max_eff, 2):
            return self._error(
                f"草稿最少 token 不能大于最多 token：{d_n_min_eff} > {d_n_max_eff}")
        if "draft_threads" in payload:
            updates[section]["draft_threads"] = draft_threads
        if "draft_threads_batch" in payload:
            updates[section]["draft_threads_batch"] = draft_threads_batch
        if "draft_n_max" in payload:
            updates[section]["draft_n_max"] = d_n_max_eff
        if "draft_n_min" in payload:
            updates[section]["draft_n_min"] = draft_n_min

        # ---- Engram：位置 + 外置表；启用外置表时替代内置表 ----
        # 只在 payload 带了这两个键时才写：老控制台没有它们，不能把手工配的值抹掉。
        engram_mode_eff = str(_info.get("engram_mode") or "")
        engram_path_eff = str(_info.get("engram_path_cfg") or "")
        if "engram_mode" in payload or "engram_path" in payload:
            engram_mode = str(payload.get("engram_mode") or "").strip().lower()
            if engram_mode not in ("", "ssd", "ram", "vram"):
                return self._error("Engram 位置只能是 ssd / ram / vram：" + engram_mode)
            engram_rel = str(payload.get("engram_path") or "").strip()
            # B-07：空 mode = 不启用外置表；禁用时忽略 engram_path（不校验旧路径，
            # 也不允许「清空 mode」被失效路径卡住）
            if engram_rel and engram_mode:
                err = validate_external(str(_info.get("path") or ""), str(resolve_path(engram_rel)))
                if err:
                    return self._error(err)
            updates.setdefault(section, {})["engram_mode"] = engram_mode
            updates[section]["engram_path"] = engram_rel.replace("/", os.sep).replace("\\", os.sep)
            engram_mode_eff, engram_path_eff = engram_mode, engram_rel

        # ---- extra_args 冲突检测（约定：额外启动参数优先，保存前确认）----
        # 只列「卡片会传、extra_args 也传且值不同」的参数；确认后仍按 extra 传。
        sampling_eff = dict(_info.get("sampling") or {})
        sampling_eff.update(sampling)
        effective = {
            "model": str(_info.get("path") or ""),
            "ctx": ctx, "ngl": ngl, "threads": threads, "parallel": parallel,
            "threads_batch": (threads_batch if "threads_batch" in payload
                              else str(_info.get("threads_batch") or "")),
            "batch_size": (batch_size if "batch_size" in payload
                           else str(_info.get("batch_size") or "")),
            "ubatch_size": (ubatch_size if "ubatch_size" in payload
                            else str(_info.get("ubatch_size") or "")),
            "cont_batching": (cont_batching not in ("false", "0", "no", "off")
                              if "cont_batching" in payload
                              else bool(_info.get("cont_batching", True))),
            "ctk": ctk, "ctv": ctv, "fa": bool(fa),
            "sampling": sampling_eff,
            "mtp": bool(mtp_on_eff), "mtp_model": mtp_rel_eff if mtp_on_eff else "",
            "draft_type": draft_type_eff, "draft_block_size": draft_block,
            "draft_threads": d_threads_eff,
            "draft_threads_batch": d_threads_batch_eff,
            "draft_n_max": d_n_max_eff,
            "draft_n_min": d_n_min_eff,
            "thinking_budget": as_int(_info.get("think_max_tok"), 0),
            "no_kv_offload": offload_flags.get("no_kv_offload", bool(_info.get("no_kv_offload"))),
            "no_op_offload": offload_flags.get("no_op_offload", bool(_info.get("no_op_offload"))),
            "mlock": offload_flags.get("mlock", bool(_info.get("mlock"))),
            "no_mmap": offload_flags.get("no_mmap", bool(_info.get("no_mmap"))),
            "cpu_moe": offload_flags.get("cpu_moe", bool(_info.get("cpu_moe"))),
            "n_cpu_moe": (n_cpu_moe if "n_cpu_moe" in payload
                          else as_int(_info.get("n_cpu_moe"), 0)),
            "moe_cache_mib": (moe_cache_mib if "moe_cache_mib" in payload
                              else as_int(_info.get("moe_cache_mib"), 0)),
            "moe_cache_cpu_share": (moe_cache_share if "moe_cache_cpu_share" in payload
                                    else str(_info.get("moe_cache_cpu_share") or "")),
            "engram_mode": engram_mode_eff, "engram_path": engram_path_eff,
        }
        # 缺 extra_args 键时（B-10 不写它）仍要拿卡上现有的 extra_args 做冲突检测，
        # 否则改 ngl/ctx 会绕过 extra_args 里手写的同名参数
        guard_extra = (extra_args if "extra_args" in payload
                       else str(_info.get("extra_args") or ""))
        from core.lora_budget import apply_save_guard
        lora_save = apply_save_guard(values, role, payload, section, updates, guard_extra)
        if lora_save.get("blocked"):
            return self._error(lora_save["message"], 409)
        guard = apply_guard(effective, guard_extra, as_bool(payload.get("force")))
        if guard:
            return self._json(guard, 409)

        max_tokens = as_int(payload.get("max_tokens"), -1)
        if max_tokens >= 0:
            cap = max_tokens_cap(ctx, parallel)
            if not 16 <= max_tokens <= cap:
                return self._error(f"max_tokens 需在 16..{cap} 之间")
            updates.setdefault(section, {})["max_tokens"] = str(max_tokens)

        # threads 现在也按卡写（W7-04），改一张卡不影响别的卡，常驻模式只重启这一张
        backup_conf()
        try:
            update_conf(updates)
        except ValueError as exc:
            return self._error(str(exc), 400)

        if as_bool(payload.get("save_only")):
            return self._json({
                "ok": True, "written": updates, "saved_only": True,
                "message": "设置已保存（未重启）；点「应用并重启」生效",
            })

        pool = pool_cfg(parse_conf())
        if pool["enabled"]:
            return self._apply_pool(role, updates, pool)

        if not JOB.start("apply", [_ri.get("switch") or role]):
            return self._error("启动任务失败", 409)
        return self._json({"ok": True, "written": updates, "job": JOB.snapshot()}, 202)

    def _apply_pool(self, role: str, updates: dict, pool: dict):
        """常驻模式下的「应用并重启」：只动实例，绝不碰 8080。

        8080 在常驻模式下本来就是停的，以前这里会拉起单实例去抢显存；
        而且对运行中的实例写配置也不生效（实例只在启动时读配置）。
        线程/并发/视觉都按卡写，所以只重启这张卡的实例（W7-04 之后不再有「全局项」分支）。
        """
        values = parse_conf()
        ports = pool_port_map(values)
        models = build_models(values)
        labels = {r: (models.get(r) or {}).get("label") or r for r in pool["models"]}
        running = [r for r in pool["models"] if ports.get(r) and health(ports[r])]
        steps: list[list[str]] = []
        targets: list[str] = []
        if role in ports and role in running:
            steps = [pool_instance_cmd(role, "stop"), pool_instance_cmd(role, "start")]
            targets = [f"{labels.get(role, role)}:{ports[role]}"]
            message = ("配置已写入，正在重启 " + targets[0] + "；8080 单实例不受影响。")
        elif role in ports:
            steps = [pool_instance_cmd(role, "start")]
            targets = [f"{labels.get(role, role)}:{ports[role]}"]
            message = ("配置已写入，正在启动 " + targets[0] + "；8080 单实例不受影响。")
        else:
            message = ("配置已写入（" + labels.get(role, role) + "）。该模型不在常驻集合里，"
                       "启动实例后生效；8080 单实例不受影响。")
        if not steps:
            return self._json({"ok": True, "written": updates, "pool": True,
                               "restarted": [], "message": message})
        if not JOB.start("pool-apply", steps=steps):
            return self._error("启动任务失败（已有操作在进行中）", 409)
        return self._json({"ok": True, "written": updates, "pool": True,
                           "restarted": targets, "message": message,
                           "job": JOB.snapshot()}, 202)

    def _keepalive(self, payload: dict):
        if "enabled" not in payload:
            return self._error("缺少 enabled 参数")
        result = set_keepalive(as_bool(payload.get("enabled")))
        return self._json(result)

    def _test(self, payload: dict):
        values = parse_conf()
        port = server_port(values)
        if not health(port):
            return self._error("llama-server 未运行", 409)
        loaded = loaded_model(port)
        if not loaded or not loaded.get("id"):
            return self._error("拿不到已加载模型", 409)

        prompt = str(payload.get("prompt") or "用一句话介绍你自己。")[:2000]
        max_tokens = max(8, min(512, as_int(payload.get("max_tokens"), 64)))
        sample_count = max(1, min(5, as_int(payload.get("samples"), 3)))
        model_id = loaded["id"]

        def _one(limit: int):
            started = time.time()
            result = http_json(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                timeout=300,
                payload={
                    "model": model_id,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": limit,
                    "temperature": 0.2,
                    "stream": False,
                },
            )
            elapsed = time.time() - started
            usage = result.get("usage") or {}
            timings = result.get("timings") if isinstance(result.get("timings"), dict) else {}
            completion = int(usage.get("completion_tokens") or timings.get("predicted_n") or 0)
            prompt_tokens = int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0)
            try:
                decode_ms = float(timings.get("predicted_ms") or 0)
            except (TypeError, ValueError):
                decode_ms = 0.0
            try:
                tps = float(timings.get("predicted_per_second") or 0)
            except (TypeError, ValueError):
                tps = 0.0
            if not decode_ms and tps > 0 and completion:
                decode_ms = completion / tps * 1000.0
            if not decode_ms:
                decode_ms = elapsed * 1000.0
            # 同源可验算：tps = completion_tokens ÷ (decode_ms / 1000)。
            # 服务端 predicted_per_second 按首 token 已在 prefill 产出会略低约 1–2%；
            # 这里统一用页面展示的 completion tokens / decode_ms。
            if completion and decode_ms > 0:
                tps = completion / (decode_ms / 1000.0)
            elif not tps and completion and elapsed > 0:
                tps = completion / elapsed
            content = ""
            try:
                message = result["choices"][0]["message"]
                content = message.get("content") or ""
                if not content.strip():
                    reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
                    if reasoning.strip():
                        content = "（思考过程）" + reasoning.strip()
            except (KeyError, IndexError, TypeError):
                pass
            return {
                "tps": float(tps),
                "completion_tokens": completion,
                "prompt_tokens": prompt_tokens,
                "decode_ms": round(decode_ms, 1),
                "elapsed_ms": round(elapsed * 1000.0),
            }, content

        try:
            # 丢弃一次短预热，再取 N 次实测的中位；降低首请求/瞬时抖动的影响。
            _one(max(8, min(16, max_tokens)))
            measured = [_one(max_tokens) for _ in range(sample_count)]
        except Exception as exc:  # noqa: BLE001
            return self._error(f"请求失败: {exc}", 502)

        ordered = sorted(measured, key=lambda item: item[0]["tps"])
        # 以中位速率的那个样本为展示基准：mTps / mTokens / decode_ms / text 同源，数字能互相验算。
        middle_run = ordered[len(ordered) // 2][0]
        tps_values = [run["tps"] for run, _text in measured]
        tps_med = round(middle_run["tps"], 1)
        tps_min = round(min(tps_values), 1)
        tps_max = round(max(tps_values), 1)
        if tps_med <= 0:
            return self._error("响应里没有可用的生成速度", 502)
        completion_tokens = int(middle_run["completion_tokens"])
        prompt_tokens = int(middle_run["prompt_tokens"])
        decode_ms = int(round(middle_run["decode_ms"]))
        elapsed_ms = int(round(middle_run["elapsed_ms"]))
        depth = prompt_tokens + completion_tokens
        max_ctx = int(loaded.get("n_ctx") or 0)
        text = ordered[len(ordered) // 2][1]

        # 记下这张卡的实测速度；同时记清实际测到的 token 深度（不是加载的最大上下文）。
        bench_role = str(payload.get("role") or "").strip().lower()
        if not bench_role:
            for r, m in (build_models(values) or {}).items():
                if m.get("alias") == loaded.get("id"):
                    bench_role = r
                    break
        if not bench_role:
            bench_role = cfg_get(values, "models", "active", "base")
        try:
            # CEN-02：手动测速也带指纹（模型/硬件/构建/探针），并保留已有的精调记录
            try:
                props = http_json(f"http://127.0.0.1:{port}/props", 1.5) or {}
            except Exception:  # noqa: BLE001
                props = {}
            info = (build_models(values) or {}).get(bench_role) or {}
            hw = hardware_snapshot(exclude_role=bench_role)
            fp = tuner_cache.make_fingerprint(
                info, hw, props.get("build_info") or "", "manual-test-v2")
            tuner_cache.merge_entry(bench_role, {
                "tps": tps_med,
                "ctx": depth,
                "tested_depth": depth,
                "max_ctx": max_ctx,
                "tested_prompt_tokens": prompt_tokens,
                "tested_completion_tokens": completion_tokens,
                "sample_count": len(measured),
                "tps_min": tps_min,
                "tps_max": tps_max,
                "kind": "chat_quick",
                "ts": int(time.time()),
                # 实测速度绑定测时的运行参数：KV 类型不同可差 20–30%，旧记录不能
                # 拿来给换了 KV 的卡当当前速度依据（_rec_speed 会核对 ctk/ctv）。
                "ctk": str(info.get("ctk") or "").lower(),
                "ctv": str(info.get("ctv") or "").lower(),
                "ngl": as_int(info.get("ngl"), 0),
                # 专家卸载方式也绑定到实测记录：同一张卡 ngl=13 与 ngl=47 + n-cpu-moe
                # 的实测速度不能互相冒充（_rec_speed 会核对）。
                "cpu_moe": bool(info.get("cpu_moe")),
                "n_cpu_moe": as_int(info.get("n_cpu_moe"), 0),
                "flash_attn": bool(info.get("flash_attn")),
                "ubatch_size": str(info.get("ubatch_size") or ""),
                "threads": as_int(info.get("threads"), 0),
                **fp,
            })
        except Exception:  # noqa: BLE001
            pass
        return self._json({
            "ok": True,
            "model": model_id,
            "tps": tps_med,
            "tps_min": tps_min,
            "tps_max": tps_max,
            "sample_count": len(measured),
            "completion_tokens": completion_tokens,
            "prompt_tokens": prompt_tokens,
            "decode_ms": decode_ms,
            "elapsed_ms": elapsed_ms,
            "tested_depth": depth,
            "max_ctx": max_ctx,
            "samples": [
                {"tps": round(r["tps"], 1), "completion_tokens": r["completion_tokens"],
                 "decode_ms": r["decode_ms"], "elapsed_ms": r["elapsed_ms"]}
                for r, _ in measured
            ],
            "text": text[:400],
        })
