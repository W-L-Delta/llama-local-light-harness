# -*- coding: utf-8 -*-
"""TLH 自更新的外部切换计划（退出后执行），作为 ``UpdateAssistant`` 的 mixin。

只生成计划 JSON 与启动脚本文本，或者把计划写到组件根下的 ``.update-assistant``
目录；不运行健康检查/重启命令，不替换安装根里的任何文件。
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .atomicfile import write_json
from .component_errors import ComponentNotInstalled
from .component_model import normalize_platform, safe_relative_path, validate_variant
from .update_assistant_plan import (
    DEFAULT_HEALTH_TIMEOUT, DEFAULT_WAIT_TIMEOUT, MAX_HEALTH_TIMEOUT, MAX_WAIT_TIMEOUT,
    PLAN_KIND, PLAN_SCHEMA_VERSION, SUPPORTED_INSTALL_TYPES, UpdateAssistantError,
    UpdatePlanError, component_record, plan_json_text, protected_relative_reason,
    render_bash_script, render_powershell_script, sha256_file,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_python_executable() -> Path:
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "pythonw.exe":
        candidate = exe.with_name("python.exe")
        if candidate.is_file():
            return candidate
    return exe


class ExternalPlanMixin:
    # ---- 由宿主 UpdateAssistant 提供：manager/component_id/install_root/root ----
    def _snapshot(self) -> Mapping:
        raise NotImplementedError

    def _platform_name(self) -> str:
        raise NotImplementedError

    # ---- 计划构造辅助 ----
    def _plan_component_state(self) -> tuple[Mapping, Mapping | None]:
        snapshot = self._snapshot()
        components = snapshot.get("components") if isinstance(snapshot, Mapping) else None
        comp = components.get(self.component_id) if isinstance(components, Mapping) else None
        return snapshot, comp if isinstance(comp, Mapping) else None

    def _resolve_install_root(self, install_root: Any) -> Path:
        raw = install_root if install_root is not None else self.install_root
        try:
            target = Path(raw).resolve(strict=False)
        except (TypeError, OSError) as exc:
            raise UpdatePlanError(f"安装根路径无法解析：{raw!r}") from exc
        if not target.is_dir():
            raise UpdatePlanError(f"安装根不存在或不是目录：{target}")
        if not (target / "panel").is_dir():
            raise UpdatePlanError(f"目标不是 TLH 安装根（缺少 panel 目录）：{target}")
        components_root = self.root
        if components_root is None:
            raise UpdateAssistantError("缺少组件根目录，无法生成外部更新计划")
        components_root = components_root.resolve(strict=False)
        if target == components_root or target.is_relative_to(components_root):
            raise UpdatePlanError("安装根不能与组件根相同或位于组件根内")
        return target

    def _walk_staged_files(self, staged_root: Path, install_root: Path,
                           components_root: Path) -> tuple[list[dict], list[dict]]:
        """遍历暂存目录：跳过受保护/忽略路径，拒绝符号链接与非常规文件。"""
        walked: dict[str, Path] = {}
        skipped: list[dict] = []
        stack: list[tuple[str, Path]] = [("", staged_root)]
        while stack:
            rel_dir, directory = stack.pop()
            try:
                entries = sorted(os.scandir(directory), key=lambda item: item.name)
            except OSError as exc:
                raise UpdateAssistantError(f"无法读取暂存目录 {directory}：{exc}") from exc
            for entry in entries:
                rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
                try:
                    if entry.is_symlink():
                        raise UpdatePlanError(f"暂存内容包含符号链接/联接，拒绝生成计划：{rel}")
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError as exc:
                    raise UpdateAssistantError(f"无法检查暂存条目 {rel}：{exc}") from exc
                reason = protected_relative_reason(rel)
                if is_dir:
                    if reason:
                        skipped.append({"path": rel, "reason": reason})
                        continue
                    stack.append((rel, Path(entry.path)))
                elif is_file:
                    if reason:
                        skipped.append({"path": rel, "reason": reason})
                        continue
                    walked[rel] = Path(entry.path)
                else:
                    raise UpdatePlanError(f"暂存内容包含非常规文件，拒绝生成计划：{rel}")
        skipped.sort(key=lambda item: item["path"])
        files: list[dict] = []
        for rel in sorted(walked):
            normalized = safe_relative_path(rel)
            if normalized is None or normalized != rel:
                raise UpdatePlanError(f"暂存文件名不安全或含分隔符歧义，拒绝生成计划：{rel!r}")
            source = walked[rel]
            target = install_root.joinpath(*rel.split("/"))
            try:
                target_resolved = target.resolve(strict=False)
            except OSError as exc:
                raise UpdatePlanError(f"目标路径无法解析：{rel}：{exc}") from exc
            if target_resolved == install_root or not target_resolved.is_relative_to(install_root):
                raise UpdatePlanError(f"目标逃逸出安装根，拒绝生成计划：{rel}")
            if target_resolved.is_relative_to(components_root):
                raise UpdatePlanError(f"目标落在组件目录内，拒绝生成计划：{rel}")
            if target.is_symlink():
                raise UpdatePlanError(f"安装根内的目标已是符号链接，拒绝覆盖：{rel}")
            if target.exists() and not target.is_file():
                raise UpdatePlanError(f"安装根内的目标不是普通文件，拒绝覆盖：{rel}")
            try:
                size = source.stat().st_size
                digest = sha256_file(source)
            except OSError as exc:
                raise UpdateAssistantError(f"无法读取暂存文件 {rel}：{exc}") from exc
            files.append({
                "relativePath": rel, "source": str(source), "target": str(target),
                "sha256": digest, "size": size,
            })
        return files, skipped

    def _normalize_health_command(self, health_check: Any, install_root: Path,
                                  timeout: Any) -> dict:
        if health_check is None:
            return {}
        if isinstance(health_check, (str, bytes)):
            raise UpdatePlanError("health_check 必须是 argv 列表，不接受命令字符串")
        if not isinstance(health_check, (list, tuple)) or not health_check:
            raise UpdatePlanError("health_check 必须是非空 argv 列表")
        argv: list[str] = []
        for index, item in enumerate(health_check):
            if not isinstance(item, str) or not item:
                raise UpdatePlanError(f"health_check[{index}] 必须是非空字符串")
            if "\x00" in item:
                raise UpdatePlanError(f"health_check[{index}] 含 NUL 字符")
            argv.append(item)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in argv[0]):
            raise UpdatePlanError("health_check[0] 含控制字符")
        if not Path(argv[0]).is_absolute():
            raise UpdatePlanError("health_check[0] 必须是可执行文件的绝对路径，不接受 PATH 名称")
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not (0 < float(timeout) <= MAX_HEALTH_TIMEOUT)):
            raise UpdatePlanError("health_timeout 必须是 0..3600 之间的数字")
        return {
            "command": argv, "cwd": str(install_root), "timeoutSeconds": float(timeout),
        }

    def _normalize_restart_override(self, command: Any, install_root: Path) -> dict:
        if command is None:
            return {}
        if isinstance(command, (str, bytes)):
            raise UpdatePlanError("restart_command 必须是 argv 列表，不接受命令字符串")
        if not isinstance(command, (list, tuple)) or not command:
            raise UpdatePlanError("restart_command 必须是非空 argv 列表")
        argv: list[str] = []
        for index, item in enumerate(command):
            if not isinstance(item, str) or not item:
                raise UpdatePlanError(f"restart_command[{index}] 必须是非空字符串")
            if "\x00" in item:
                raise UpdatePlanError(f"restart_command[{index}] 含 NUL 字符")
            argv.append(item)
        exe_text = argv[0]
        if not Path(exe_text).is_absolute():
            raise UpdatePlanError("restart_command[0] 必须是安装根内的绝对路径")
        exe = Path(exe_text).resolve(strict=False)
        if exe == install_root or not exe.is_relative_to(install_root):
            raise UpdatePlanError(f"重启命令不在安装根内，拒绝写入计划：{exe_text!r}")
        return {"command": [str(exe)] + argv[1:], "cwd": str(install_root)}

    def _derive_restart(self, record: Mapping, install_root: Path) -> dict | None:
        entry_rel = safe_relative_path(record.get("entry") or "")
        if entry_rel is None:
            return None
        if protected_relative_reason(entry_rel):
            raise UpdatePlanError(f"组件入口位于受保护路径，拒绝生成重启命令：{entry_rel}")
        entry_path = install_root.joinpath(*entry_rel.split("/"))
        if not entry_path.resolve(strict=False).is_relative_to(install_root):
            raise UpdatePlanError(f"组件入口逃逸出安装根，拒绝生成重启命令：{entry_rel}")
        template = record.get("command") or ["{entry}"]
        if not isinstance(template, list) or not template:
            template = ["{entry}"]
        expanded: list[str] = []
        for token in template:
            if not isinstance(token, str):
                raise UpdatePlanError("组件 command 记录不合法")
            expanded.append(token.replace("{entry}", str(entry_path))
                            .replace("{dir}", str(entry_path.parent)))
        exe = Path(expanded[0]).resolve(strict=False)
        if exe == install_root or not exe.is_relative_to(install_root):
            expanded = [str(entry_path)]
            exe = entry_path
        return {"command": [str(exe)] + expanded[1:], "cwd": str(install_root)}

    # ---- 公开：生成计划（不执行） ----
    def build_plan(self, install_root: Any = None, *, restart_command: Any = None,
                   health_check: Any = None, platform: Any = None,
                   health_timeout: Any = DEFAULT_HEALTH_TIMEOUT,
                   wait_pid: Any = None,
                   wait_timeout: Any = DEFAULT_WAIT_TIMEOUT,
                   derive_restart: bool = True) -> dict:
        snapshot, comp = self._plan_component_state()
        if comp is None or not isinstance(comp.get("active"), Mapping):
            raise ComponentNotInstalled(
                f"组件 {self.component_id} 没有 active 版本，无法生成外部更新计划",
                details={"component": self.component_id})
        active = comp["active"]
        version = str(active.get("version") or "")
        variant = str(active.get("variant") or "")
        try:
            validate_variant(variant)
        except Exception as exc:  # noqa: BLE001 - 状态值不合法时给出计划错误
            raise UpdatePlanError(f"active 变体不合法：{variant!r}") from exc
        sidecar = self._read_stage_record()
        staged = sidecar.get("staged") if isinstance(sidecar, Mapping) else None
        if (not isinstance(sidecar, Mapping) or not isinstance(staged, Mapping)
                or sidecar.get("status") != "staged"
                or str(staged.get("version")) != version
                or str(staged.get("variant")) != variant):
            raise UpdatePlanError(
                f"active（{version}/{variant}）不是本助手暂存的更新；请先调用 stage()，"
                "不要直接对已安装版本生成外部更新计划")
        record = component_record(comp, version, variant)
        if record is None:
            raise UpdateAssistantError(f"组件状态缺少 {version}/{variant} 的安装记录")
        install_type = str(record.get("installType") or "")
        if install_type not in SUPPORTED_INSTALL_TYPES:
            raise UpdatePlanError(f"installType={install_type!r} 不支持生成外部更新计划")
        target_root = self._resolve_install_root(install_root)
        components_root = self.root
        if components_root is None:
            raise UpdateAssistantError("缺少组件根目录，无法生成外部更新计划")
        components_root = components_root.resolve(strict=False)
        previous = comp.get("previous")
        previous_ref = ({"version": str(previous.get("version") or ""),
                         "variant": str(previous.get("variant") or "")}
                        if isinstance(previous, Mapping) else None)

        if install_type == "link-only":
            link_raw = record.get("linkPath")
            if not link_raw:
                raise UpdatePlanError("link-only 记录缺少 linkPath，无法生成计划")
            staged_path = Path(str(link_raw)).resolve(strict=False)
            if not staged_path.exists():
                raise UpdatePlanError(f"link-only 绑定路径不存在：{staged_path}")
            mode = "state-only"
            files: list[dict] = []
            skipped: list[dict] = []
        else:
            expected = (components_root / self.component_id / "versions"
                        / version / variant).resolve(strict=False)
            versions_dir = (components_root / self.component_id / "versions").resolve(strict=False)
            if expected == versions_dir or not expected.is_relative_to(versions_dir):
                raise UpdatePlanError(f"active 暂存路径不在组件版本目录内：{expected}")
            if not expected.is_dir():
                raise UpdatePlanError(f"暂存版本目录不存在：{expected}")
            staged_path = expected
            mode = "files"
            files, skipped = self._walk_staged_files(staged_path, target_root, components_root)
            declared = record.get("files") or []
            if not isinstance(declared, list) or not all(isinstance(x, str) for x in declared):
                raise UpdatePlanError("组件状态 files 字段不合法")
            walked = {item["relativePath"] for item in files}
            for rel in declared:
                normalized = safe_relative_path(rel)
                if normalized is None:
                    raise UpdatePlanError(f"组件登记的文件路径不安全：{rel!r}")
                reason = protected_relative_reason(normalized)
                if reason:
                    raise UpdatePlanError(f"组件登记文件位于受保护路径（{reason}）：{normalized}")
                if normalized not in walked:
                    raise UpdatePlanError(f"暂存内容缺少组件登记文件：{normalized}")
            entry_rel = safe_relative_path(record.get("entry") or "")
            if entry_rel is None:
                raise UpdatePlanError("组件记录缺少安全的入口路径")
            if protected_relative_reason(entry_rel):
                raise UpdatePlanError(f"组件入口位于受保护路径：{entry_rel}")
            if entry_rel not in walked:
                raise UpdatePlanError(f"暂存内容缺少组件入口：{entry_rel}")

        platform_name = normalize_platform(platform if platform is not None
                                           else self._platform_name())
        if platform_name not in ("win32", "linux", "darwin"):
            raise UpdatePlanError(f"计划平台不支持：{platform_name!r}")
        wait: dict[str, Any] | None = None
        if wait_pid is not None:
            if (isinstance(wait_pid, bool) or not isinstance(wait_pid, int)
                    or wait_pid <= 0):
                raise UpdatePlanError("wait_pid 必须是正整数进程号")
            if (isinstance(wait_timeout, bool)
                    or not isinstance(wait_timeout, (int, float))
                    or not (0 < float(wait_timeout) <= MAX_WAIT_TIMEOUT)):
                raise UpdatePlanError("wait_timeout 必须是 0..3600 之间的数字")
            wait = {"pid": int(wait_pid), "timeoutSeconds": float(wait_timeout)}
        plan_id = uuid.uuid4().hex[:12]
        backup_dir = (components_root / ".update-assistant" / "backups"
                      / plan_id).resolve(strict=False)
        if health_check is not None:
            health = self._normalize_health_command(health_check, target_root, health_timeout)
        else:
            health = None
        if restart_command is not None:
            restart = self._normalize_restart_override(restart_command, target_root) or None
        elif getattr(self, "_restart_command", None) is not None:
            restart = self._normalize_restart_override(self._restart_command, target_root) or None
        elif not derive_restart:
            # 调用方明确要求不按组件 entry 派生重启命令（例如源码发布包的 entry 只是
            # 安装/检查脚本，不能当作退出后的启动器）。
            restart = None
        elif install_type == "link-only":
            # link-only 的外部入口可能在安装根之外；默认不生成重启命令。
            restart = None
        else:
            restart = self._derive_restart(record, target_root)
        notes = [
            "先完全退出 TLH（外壳与面板进程），再由操作者运行更新助手；运行中的 exe/DLL 不能被覆盖。",
            "助手先校验计划与源文件哈希，再把将被替换的目标文件备份到 backupDir，最后逐个原子替换。",
            "任一步失败时助手恢复备份文件，并尝试把组件状态 active 切回 previous；回滚后不会自动重启旧版本。",
            "没有 healthCheck 时不会宣称更新健康；有 healthCheck 但退出码非 0 时按失败回滚。",
            "执行前不要修改暂存目录或安装根中的目标文件；计划过期或路径不一致会被拒绝。",
            "计划带 waitForExit 时，助手先等待该进程退出再重新校验/备份/替换；等待超时不修改任何文件。",
            "本计划只覆盖文件与组件状态，不触碰 panel/data、模型、会话、配置、日志、备份与组件根。",
        ]
        return {
            "schemaVersion": PLAN_SCHEMA_VERSION,
            "kind": PLAN_KIND,
            "planId": plan_id,
            "createdAt": _utc_now(),
            "component": self.component_id,
            "fromVersion": previous_ref["version"] if previous_ref else None,
            "toVersion": version,
            "variant": variant,
            "installType": install_type,
            "mode": mode,
            "stagedSha256": str(record.get("sha256") or ""),
            "platform": platform_name,
            "installRoot": str(target_root),
            "componentsRoot": str(components_root),
            "stagedPath": str(staged_path),
            "backupDir": str(backup_dir),
            "files": files,
            "skipped": skipped,
            "state": {
                "statePath": str((components_root / "state.json").resolve(strict=False)),
                "previous": previous_ref,
                "rollbackComponent": True,
            },
            "healthCheck": health,
            "restart": restart,
            "waitForExit": wait,
            "requiresFullExit": True,
            "notes": notes,
        }

    # ---- 公开：输出计划/脚本（默认只返回，不落地；write=True 或 plan_dir 才写盘） ----
    def apply_after_exit(self, install_root: Any = None, *, restart_command: Any = None,
                         health_check: Any = None, platform: Any = None,
                         write: bool = False, plan_dir: Any = None,
                         helper_path: Any = None, python_executable: Any = None,
                         health_timeout: Any = DEFAULT_HEALTH_TIMEOUT,
                         wait_pid: Any = None,
                         wait_timeout: Any = DEFAULT_WAIT_TIMEOUT,
                         derive_restart: bool = True) -> dict:
        plan = self.build_plan(install_root, restart_command=restart_command,
                               health_check=health_check, platform=platform,
                               health_timeout=health_timeout, wait_pid=wait_pid,
                               wait_timeout=wait_timeout,
                               derive_restart=derive_restart)
        target_root = Path(plan["installRoot"])
        helper = (Path(helper_path).resolve(strict=False) if helper_path is not None
                  else (target_root / "scripts" / "apply-tlh-update.py").resolve(strict=False))
        python_exe = (Path(python_executable).resolve(strict=False)
                      if python_executable is not None else _default_python_executable())
        written = False
        plan_path = ps_path = sh_path = None
        if write or plan_dir is not None:
            if plan_dir is not None:
                directory = Path(plan_dir).resolve(strict=False)
            else:
                if self.root is None:
                    raise UpdateAssistantError("缺少组件根目录，无法写入计划文件")
                directory = (self.root / ".update-assistant" / "plans"
                             / plan["planId"]).resolve(strict=False)
            directory.mkdir(parents=True, exist_ok=True)
            plan_path = directory / "plan.json"
            write_json(plan_path, plan)
            ps_text = render_powershell_script(
                python_executable=str(python_exe), helper_path=str(helper),
                plan_path=str(plan_path))
            sh_text = render_bash_script(
                python_executable=str(python_exe), helper_path=str(helper),
                plan_path=str(plan_path))
            ps_path = directory / "apply-tlh-update.ps1"
            sh_path = directory / "apply-tlh-update.sh"
            with open(ps_path, "w", encoding="utf-8-sig", newline="\r\n") as handle:
                handle.write(ps_text)
            with open(sh_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(sh_text)
            if os.name != "nt":
                try:
                    os.chmod(sh_path, 0o755)
                except OSError:
                    pass
            written = True
        else:
            ps_text = render_powershell_script(
                python_executable=str(python_exe), helper_path=str(helper))
            sh_text = render_bash_script(
                python_executable=str(python_exe), helper_path=str(helper))
        language = "powershell" if plan["platform"] == "win32" else "bash"
        return {
            "ok": True,
            "applied": False,
            "executed": False,
            "component": self.component_id,
            "fromVersion": plan["fromVersion"],
            "toVersion": plan["toVersion"],
            "variant": plan["variant"],
            "plan": plan,
            "planJson": plan_json_text(plan),
            "scripts": {"powershell": ps_text, "bash": sh_text},
            "script": ps_text if language == "powershell" else sh_text,
            "scriptLanguage": language,
            "waitForExit": plan["waitForExit"],
            "written": written,
            "planPath": str(plan_path) if plan_path is not None else None,
            "psScriptPath": str(ps_path) if ps_path is not None else None,
            "shScriptPath": str(sh_path) if sh_path is not None else None,
            "helperPath": str(helper),
            "pythonExecutable": str(python_exe),
            "instructions": [
                "先生成/保存计划，再完全退出 TLH；不要在 TLH 运行期间执行助手。",
                "退出后由操作者手动运行生成的 PowerShell/Bash 脚本，或运行 scripts/apply-tlh-update.py --plan <计划 JSON> --apply。",
                "脚本只把计划路径作为 argv 传给 Python 助手，不拼接 shell 命令；助手会再次校验 active/路径/哈希。",
                "没有 healthCheck 的计划不会宣称健康；失败时助手恢复备份并尝试把组件 active 回滚到 previous。",
            ],
        }


__all__ = ["ExternalPlanMixin", "plan_json_text"]
