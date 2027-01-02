# -*- coding: utf-8 -*-
"""容器组件安装 mixin：受控 docker/podman 探测、固定摘要镜像与失败清理。

安装只做 ``pull`` 与 ``image inspect``，不启动容器、不挂载宿主目录、不添加
特权参数，也不自动提权；记录的命令在解析时改写为当前运行时可执行文件。
镜像必须由索引固定为 ``name@sha256:<64 hex>``，拉取后 RepoDigests 必须匹配。
签名策略 ``required`` 需要构造管理器时注入验证器，否则 fail-closed。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import time
from pathlib import Path

from .component_errors import (
    ContainerError, ContainerOperationError, ContainerRuntimeUnavailable,
    ContainerSignatureUnavailable, ContainerVerificationError, InstallCancelled,
    VersionConflict,
)
from .component_index import check_requires
from .component_model import ActiveRef, InstallContext, InstallResult, raise_if_cancelled
from .component_process import ProcessResult, ProcessTimeout, run_process
from .component_state import ComponentState, InstalledRecord

CONTAINER_MANIFEST = "container.json"
RUNTIME_PROBE_TIMEOUT = 10.0
RUNTIME_NAMES = ("docker", "podman")
_SAFE_RUN_FLAGS = ("--rm", "--pull=never")


def _tail(text: str, limit: int = 4000) -> str:
    value = str(text or "")
    return value[-limit:]


def _parse_inspect(output: str) -> dict:
    try:
        data = json.loads(output)
    except (TypeError, ValueError) as exc:
        raise ContainerVerificationError(f"镜像 inspect 输出不是合法 JSON：{exc}") from exc
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        raise ContainerVerificationError("镜像 inspect 输出不是对象")
    return data


def _image_size(data: dict) -> int:
    size = data.get("Size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        return 0
    return size


class ComponentContainerMixin:
    # ---- 探测 ----
    def _container_which(self, name: str) -> str:
        try:
            finder = self._container_which_fn or shutil.which
            return str(finder(name) or "")
        except Exception:  # noqa: BLE001 - 探测异常按未安装处理
            return ""

    def _exec_container(self, argv, *, timeout, cancel, log_path, capture):
        return self._container_exec(argv, timeout=timeout, cancel=cancel,
                                    log_path=log_path, capture=capture)

    @staticmethod
    def _coerce(result) -> tuple[int, str]:
        if isinstance(result, ProcessResult):
            return int(result.returncode), str(result.output or "")
        if isinstance(result, tuple) and len(result) == 2:
            return int(result[0]), str(result[1] or "")
        code = getattr(result, "returncode", None)
        if code is None:
            raise ContainerOperationError(f"容器进程执行器返回了不可识别的结果：{type(result).__name__}")
        return int(code), str(getattr(result, "output", "") or "")

    def container_status(self) -> dict:
        """探测 docker/podman CLI 是否存在（不启动容器、不拉取镜像）。"""
        rows = []
        for name in RUNTIME_NAMES:
            path = self._container_which(name)
            entry = {"name": name, "path": path, "available": False, "version": ""}
            if path:
                try:
                    result = self._exec_container([path, "--version"],
                                                  timeout=RUNTIME_PROBE_TIMEOUT, cancel=None,
                                                  log_path=None, capture=True)
                    code, output = self._coerce(result)
                    entry["returncode"] = code
                    if code == 0:
                        entry["available"] = True
                        entry["version"] = _tail(output, 500).strip()
                    else:
                        entry["error"] = _tail(output, 500)
                except Exception as exc:  # noqa: BLE001 - 状态探测失败要返回可读信息
                    entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
            rows.append(entry)
        return {"runtimes": rows,
                "available": [row["name"] for row in rows if row["available"]],
                "default": next((row["name"] for row in rows if row["available"]), "")}

    def _detect_container_runtime(self, conf: dict, cancel=None) -> dict:
        errors: list[dict] = []
        for name in conf.get("runtimes") or list(RUNTIME_NAMES):
            raise_if_cancelled(cancel)
            path = self._container_which(name)
            if not path:
                errors.append({"runtime": name, "reason": "未找到可执行文件"})
                continue
            try:
                result = self._exec_container([path, "--version"],
                                              timeout=RUNTIME_PROBE_TIMEOUT, cancel=cancel,
                                              log_path=None, capture=True)
                code, output = self._coerce(result)
            except Exception as exc:  # noqa: BLE001
                errors.append({"runtime": name, "reason": f"{type(exc).__name__}: {exc}"[:200]})
                continue
            if code == 0:
                return {"name": name, "path": path,
                        "version": _tail(output, 500).strip()}
            errors.append({"runtime": name, "reason": _tail(output, 300)})
        raise ContainerRuntimeUnavailable(
            "没有可用的容器运行时（docker/podman）；不会自动提权、不会伪造成功，"
            "请先安装并启动容器运行时再重试",
            details={"runtimes": errors})

    # ---- 执行 / 日志 ----
    @staticmethod
    def _write_log_header(log_path: Path, argv) -> None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write("\n$ " + " ".join(str(token) for token in argv) + "\n")
                handle.flush()
        except OSError:
            pass

    def _container_run(self, argv, *, timeout, cancel, log_path, label,
                       capture=True, allow_failure=False) -> tuple[int, str]:
        self._write_log_header(log_path, argv)
        try:
            result = self._exec_container(argv, timeout=timeout, cancel=cancel,
                                          log_path=None if capture else log_path,
                                          capture=capture)
        except ProcessTimeout as exc:
            raise ContainerOperationError(
                f"{label} 超时（{timeout:g}s）：{exc}", details={"phase": label}) from exc
        except InstallCancelled:
            raise
        except ContainerError:
            raise
        except Exception as exc:  # noqa: BLE001 - 运行器异常统一转容器错误
            raise ContainerOperationError(
                f"{label} 执行失败：{type(exc).__name__}: {exc}",
                details={"phase": label}) from exc
        code, output = self._coerce(result)
        if capture and output:
            try:
                with open(log_path, "a", encoding="utf-8", newline="\n") as handle:
                    handle.write(output)
                    if not output.endswith("\n"):
                        handle.write("\n")
            except OSError:
                pass
        if code != 0 and not allow_failure:
            raise ContainerOperationError(
                f"{label} 失败（退出码 {code}）：{_tail(output) or '详见安装日志'}",
                details={"phase": label, "returncode": code})
        return code, output

    def _inspect_image(self, runtime_path, image, conf, cancel, log_path):
        code, output = self._container_run(
            [runtime_path, "image", "inspect", "--format", "{{json .}}", image],
            timeout=conf["operationTimeout"], cancel=cancel, log_path=log_path,
            label="检查镜像", allow_failure=True)
        if code != 0:
            return None
        try:
            return _parse_inspect(output)
        except ContainerVerificationError:
            return None

    @staticmethod
    def _verify_image_digest(data: dict, conf: dict, image: str) -> int:
        repo_digests = data.get("RepoDigests") or []
        wanted = "sha256:" + conf["digest"]
        if not isinstance(repo_digests, list) or not any(
                isinstance(item, str) and item.lower().endswith("@" + wanted)
                for item in repo_digests):
            raise ContainerVerificationError(
                f"拉取的镜像摘要与索引不一致：期望 {image}；"
                f"RepoDigests={repo_digests!r}",
                details={"image": image, "expected": wanted})
        return _image_size(data)

    def _verify_image_signature(self, conf: dict, image: str) -> dict:
        signature = dict(conf.get("signature") or {})
        policy = str(signature.get("policy") or "digest")
        if policy != "required":
            return {"policy": policy, "status": "digest-only"}
        verifier = self._container_verifier
        if not callable(verifier):
            raise ContainerSignatureUnavailable(
                f"镜像要求签名校验（policy=required），但没有注入容器镜像签名验证器；"
                f"拒绝安装 {image}，不会降级为仅摘要校验",
                details={"image": image, "policy": policy})
        try:
            result = verifier(image=image, digest="sha256:" + conf["digest"],
                              policy=dict(signature))
        except ContainerError:
            raise
        except Exception as exc:  # noqa: BLE001 - 外部验证器异常 fail-closed
            raise ContainerVerificationError(
                f"镜像签名验证器失败：{type(exc).__name__}: {exc}",
                details={"image": image, "policy": policy}) from exc
        if result is True or (isinstance(result, dict) and result.get("verified") is True):
            return {"policy": policy, "status": "verified",
                    "algorithm": str(signature.get("algorithm") or "")}
        raise ContainerVerificationError(
            f"镜像签名验证未通过：{image}",
            details={"image": image, "policy": policy})

    def _remove_image(self, runtime_path, image, conf, log_path) -> None:
        try:
            self._container_run(
                [runtime_path, "image", "rm", image],
                timeout=min(float(conf["operationTimeout"]), 60.0), cancel=None,
                log_path=log_path, label="清理镜像", allow_failure=True)
        except Exception:  # noqa: BLE001 - 失败清理尽力而为，不覆盖原始异常
            pass

    @staticmethod
    def _image_referenced(state, digest: str) -> bool:
        for comp in state.components.values():
            for variants in comp.installed.values():
                for rec in variants.values():
                    if rec.install_type == "container" and rec.sha256 == digest:
                        return True
        return False

    @staticmethod
    def _container_command(conf: dict, runtime_name: str) -> list[str]:
        return [runtime_name, "run", *_SAFE_RUN_FLAGS, conf["image"],
                *(conf.get("command") or [])]

    def _new_container_record(self, spec, conf: dict, runtime: dict, image_size: int,
                              signature: dict, log_path: Path, runtime_name: str):
        source = {
            "image": conf["image"], "digest": "sha256:" + conf["digest"],
            "runtime": runtime_name, "signature": signature,
            "log": self.store.rel(log_path),
        }
        return InstalledRecord(
            sha256=conf["digest"], size=image_size, install_type="container",
            installed_at=time.time(), source=source,
            entry=CONTAINER_MANIFEST, command=self._container_command(conf, runtime_name),
            platform=spec.platform, arch=spec.arch, backend=spec.backend,
            verified=True, requires=dict(spec.requires), files=[CONTAINER_MANIFEST],
            blob_sha="", extra={"container": {
                "image": conf["image"], "digest": "sha256:" + conf["digest"],
                "runtime": runtime_name,
            }})

    def _container_command_for_resolve(self, rec, command):
        if rec.install_type != "container" or not command:
            return command
        runtime = str((rec.extra.get("container") or {}).get("runtime") or command[0])
        path = self._container_which(runtime)
        return (path, *tuple(command[1:])) if path else tuple(command)

    # ---- 安装 ----
    def _install_container(self, cid, ver, var, spec, *, cancel=None, post_install=None,
                           progress=None) -> InstallResult:
        conf = dict(getattr(spec, "container", None) or {})
        if not conf:
            raise ContainerError(f"组件 {cid} 的 container 变体缺少 container 配置")
        image = conf["image"]
        digest = conf["digest"]
        raise_if_cancelled(cancel)
        self._report_container_progress(progress, "starting", 0, 0, cid, ver, var)
        with self._guard([cid]) as state:
            check_requires(spec.requires, tlh_version=self._tlh_version,
                           hardware=self._hardware,
                           active_versions=self._active_versions(state), component_id=cid,
                           version=ver, variant=var)
            comp = state.components.get(cid)
            existing = comp.record(ver, var) if comp is not None else None
            target = self.store.version_dir(cid, ver, var)
            if existing is not None:
                if existing.install_type != "container" or existing.sha256 != digest:
                    raise VersionConflict(
                        f"组件 {cid} 的 {ver}/{var} 已登记为不同内容；拒绝覆盖",
                        details={"component": cid, "version": ver, "variant": var})
            elif target.exists() or target.is_symlink():
                raise VersionConflict(
                    f"目标版本目录已存在但状态未登记：{target}；拒绝覆盖",
                    details={"component": cid, "version": ver, "variant": var})
            try:
                runtime = self._detect_container_runtime(conf, cancel=cancel)
            except Exception as exc:
                self._audit({
                    "event": "install-failed", "component": cid, "version": ver,
                    "variant": var, "code": getattr(exc, "code", "component_error"),
                    "error": str(exc)[:500],
                })
                raise
            signature_policy = str((conf.get("signature") or {}).get("policy") or "digest")
            if signature_policy == "required" and not callable(self._container_verifier):
                self._audit({
                    "event": "install-failed", "component": cid, "version": ver,
                    "variant": var, "code": ContainerSignatureUnavailable.code,
                    "error": "镜像要求签名校验但没有验证器",
                })
                raise ContainerSignatureUnavailable(
                    f"镜像要求签名校验（policy=required），但没有注入容器镜像签名验证器；"
                    f"拒绝安装 {image}，不会降级为仅摘要校验",
                    details={"image": image, "policy": signature_policy})
            runtime_path = runtime["path"]
            runtime_name = runtime["name"]
            log_path = self.store.component_dir(cid) / "logs" / f"container-{ver}-{var}.log"
            self._write_log_header(log_path, [runtime_path, "--version", runtime["version"]])
            reuse_dir = bool(existing is not None and target.is_dir()
                             and not target.is_symlink())
            created_dir = False
            pulled = False
            lease = None
            try:
                lease = self._resource_lease(spec, "container", cid)
                data = self._inspect_image(runtime_path, image, conf, cancel, log_path)
                if data is None:
                    raise_if_cancelled(cancel)
                    self._report_container_progress(progress, "download", 0, 0, cid, ver, var)
                    self._container_run(
                        [runtime_path, "pull", image], timeout=conf["pullTimeout"],
                        cancel=cancel, log_path=log_path, label="拉取镜像", capture=False)
                    pulled = True
                    data = self._inspect_image(runtime_path, image, conf, cancel, log_path)
                    if data is None:
                        raise ContainerVerificationError(
                            f"拉取后无法 inspect 镜像：{image}",
                            details={"image": image, "runtime": runtime_name})
                image_size = self._verify_image_digest(data, conf, image)
                signature = self._verify_image_signature(conf, image)
                self._report_container_progress(progress, "verify", 0, image_size, cid, ver, var)
                if reuse_dir:
                    record = existing
                    entry_path = self._verify_container_layout(target, record)
                else:
                    record = self._new_container_record(
                        spec, conf, runtime, image_size, signature, log_path, runtime_name)
                    stage = self.store.new_temp_dir(cid)
                    try:
                        manifest = {
                            "schemaVersion": 1, "component": cid, "version": ver,
                            "variant": var, "installType": "container", "image": image,
                            "imageDigest": "sha256:" + digest, "runtime": runtime_name,
                            "command": list(record.command), "signature": signature,
                        }
                        (stage / CONTAINER_MANIFEST).write_text(
                            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
                        entry_path = self._verify_container_layout(stage, record)
                        if target.exists() or target.is_symlink():
                            raise VersionConflict(
                                f"目标版本目录已存在：{target}；拒绝覆盖",
                                details={"component": cid, "version": ver, "variant": var})
                        target.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(stage, target)
                        created_dir = True
                    finally:
                        if stage.exists():
                            shutil.rmtree(stage, ignore_errors=True)
                    entry_path = target / CONTAINER_MANIFEST
                previous_ref = comp.active if comp is not None else None
                ctx = InstallContext(
                    component_id=cid, version=ver, variant=var, root=target, entry=entry_path,
                    install_type="container", verified=record.verified, previous=previous_ref,
                    required_files=tuple(record.files), command=tuple(record.command))
                self._run_post_install(spec, ctx, post_install, cancel)
                self._report_container_progress(progress, "install", 0, image_size, cid, ver, var)
                new_state = copy.deepcopy(state)
                new_comp = new_state.components.get(cid)
                if new_comp is None:
                    new_comp = ComponentState()
                    new_state.components[cid] = new_comp
                new_comp.put(ver, var, record)
                old_active = new_comp.active
                switched = old_active != ActiveRef(ver, var)
                if old_active is not None and switched:
                    new_comp.previous = old_active
                new_comp.active = ActiveRef(ver, var)
                new_comp.variant = var
                new_comp.verified = bool(record.verified)
                new_comp.source = dict(record.source)
                self.store.save_state(new_state)
                self._audit({
                    "event": "install", "component": cid, "version": ver, "variant": var,
                    "installType": "container", "sha256": record.sha256,
                    "source": dict(record.source), "newDirectory": created_dir,
                    "switched": switched,
                    "previous": old_active.as_dict() if old_active else None,
                })
                self._report_container_progress(progress, "done", 0, image_size, cid, ver, var)
                return InstallResult(
                    cid, ver, var, "container", str(target), str(entry_path),
                    bool(record.verified), installed=created_dir, reused=reuse_dir,
                    switched=switched, already_active=(reuse_dir and not switched),
                    previous=old_active if switched else new_comp.previous,
                    source=dict(record.source))
            except Exception as exc:
                if created_dir:
                    self._cleanup_created(target)
                if pulled and not self._image_referenced(state, digest):
                    self._remove_image(runtime_path, image, conf, log_path)
                self._audit({
                    "event": "install-failed", "component": cid, "version": ver,
                    "variant": var, "code": getattr(exc, "code", "component_error"),
                    "error": str(exc)[:500],
                })
                raise
            finally:
                if lease is not None:
                    lease.release()

    @staticmethod
    def _verify_container_layout(base: Path, record) -> Path:
        from .component_archive import verify_layout
        return verify_layout(base, files=tuple(record.files), entry=record.entry,
                             command=tuple(record.command))

    @staticmethod
    def _report_container_progress(progress, stage, downloaded, total, cid, version,
                                   variant) -> None:
        if progress is None:
            return
        try:
            progress({"stage": stage, "downloaded": int(downloaded or 0),
                      "total": int(total or 0), "component": cid, "version": version,
                      "variant": variant})
        except Exception:  # noqa: BLE001 - 进度回调异常不影响安装
            pass


def _default_container_exec(argv, *, timeout, cancel, log_path, capture):
    return run_process(argv, timeout=timeout, cancel=cancel, log_path=log_path,
                       capture=capture)


__all__ = ["CONTAINER_MANIFEST", "ComponentContainerMixin", "_default_container_exec"]
