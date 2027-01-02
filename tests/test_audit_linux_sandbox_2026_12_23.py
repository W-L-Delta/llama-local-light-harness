# -*- coding: utf-8 -*-
"""Linux 沙箱回归：Landlock path-beneath 规则布局、seccomp 架构限制与安全文案同步。

纯函数 + mock，Windows 也跑；真实 Landlock/seccomp 内核行为仍由
`test_sandbox_linux.py` 在 Linux 验证。
"""
import ctypes
import errno
import re
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.sandbox import linux as L  # noqa: E402
from core.sandbox import mcp_linux as ML  # noqa: E402

UI = ROOT / "panel" / "assets" / "ui"
SANDBOX_JS = (UI / "sandbox.js").read_text(encoding="utf-8")
UI_HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ARCH = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
CONFIG = (ROOT / "docs" / "CONFIG.md").read_text(encoding="utf-8")
USAGE = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")
TOOLS = (ROOT / "docs" / "TOOLS.md").read_text(encoding="utf-8")
EXAMPLE = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")


class _AlignedPathBeneath(ctypes.Structure):
    """自然对齐的 16 字节视图：u64 allowed_access、s32 parent_fd、4 字节尾部填充。"""

    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
        ("padding", ctypes.c_uint32),
    ]


class PathBeneathLayoutTest(unittest.TestCase):
    def test_helper_is_sixteen_bytes_with_expected_field_offsets(self):
        self.assertEqual(ctypes.sizeof(_AlignedPathBeneath), 16)
        self.assertEqual(_AlignedPathBeneath.allowed_access.offset, 0)
        self.assertEqual(_AlignedPathBeneath.parent_fd.offset, 8)
        attr = L._path_beneath_attr(0x1FFF, 37)
        self.assertIsInstance(attr, bytes)
        self.assertEqual(len(attr), 16)
        self.assertGreaterEqual(len(attr), ctypes.sizeof(_AlignedPathBeneath))
        self.assertEqual(struct.unpack_from("=Q", attr, 0)[0], 0x1FFF)
        self.assertEqual(struct.unpack_from("=i", attr, 8)[0], 37)
        self.assertEqual(attr[12:], b"\x00\x00\x00\x00")

    def test_helper_matches_ctypes_aligned_structure(self):
        for access, pfd in ((0, 0), (1, 1), (0x1FFF, 37), ((1 << 63) | 1, 123456)):
            attr = L._path_beneath_attr(access, pfd)
            ref = _AlignedPathBeneath(allowed_access=access, parent_fd=pfd)
            self.assertEqual(attr, bytes(ref), f"access={access:#x} pfd={pfd}")

    def test_parent_fd_is_signed_int32(self):
        self.assertEqual(struct.unpack_from("=i", L._path_beneath_attr(0, -1), 8)[0], -1)
        self.assertEqual(struct.unpack_from("=i", L._path_beneath_attr(0, 0x7FFFFFFF), 8)[0],
                         0x7FFFFFFF)
        self.assertEqual(struct.unpack_from("=i", L._path_beneath_attr(0, 3), 8)[0], 3)
        with self.assertRaises(struct.error):
            L._path_beneath_attr(0, 0x80000000)


class _FakeLibc:
    def __init__(self, rc=0):
        self.rc = rc
        self.calls = []

    def syscall(self, *args):
        self.calls.append(args)
        return self.rc


class AddPathRuleCallTest(unittest.TestCase):
    """`_add_path_rule` 传给 libc.syscall 的缓冲、参数与 fd 生命周期。"""

    def _run(self, *, rc=0, err=0, exists=True, permission=True,
             access=0x1FFF, pfd=37, ruleset_fd=11):
        libc = _FakeLibc(rc)
        opens, closes = [], []

        def fake_open(path, flags, *a, **kw):
            opens.append((path, flags))
            return pfd

        with mock.patch.object(L.os.path, "exists", return_value=exists), \
                mock.patch.object(L.os, "open", side_effect=fake_open), \
                mock.patch.object(L.os, "close", side_effect=closes.append):
            exc = None
            try:
                if rc < 0:
                    ctypes.set_errno(err)
                L._add_path_rule(libc, ruleset_fd, "/tmp/ws", access,
                                 permission=permission)
            except OSError as e:
                exc = e
        return libc, opens, closes, exc

    def test_success_passes_16_byte_attr_and_closes_fd(self):
        libc, opens, closes, exc = self._run()
        self.assertIsNone(exc)
        self.assertEqual(opens, [("/tmp/ws", L._O_PATH | getattr(L.os, "O_CLOEXEC", 0))])
        self.assertEqual(closes, [37])
        self.assertEqual(len(libc.calls), 1)
        args = libc.calls[0]
        self.assertEqual(len(args), 5)
        self.assertEqual(args[0].value, L._SYS_LANDLOCK_ADD_RULE)
        self.assertEqual(args[1].value, 11)
        self.assertEqual(args[2].value, L._LANDLOCK_RULE_PATH_BENEATH)
        self.assertEqual(args[4].value, 0)
        ptr = args[3].value
        self.assertIsInstance(ptr, int)
        raw = ctypes.string_at(ptr, 16)
        self.assertEqual(struct.unpack_from("=Q", raw, 0)[0], 0x1FFF)
        self.assertEqual(struct.unpack_from("=i", raw, 8)[0], 37)
        self.assertEqual(raw[12:], b"\x00\x00\x00\x00")

    def test_large_pfd_and_access_survive_the_syscall_buffer(self):
        libc, _, closes, exc = self._run(access=(1 << 31) | 0x1FFF, pfd=0x7FFFFFFF)
        self.assertIsNone(exc)
        self.assertEqual(closes, [0x7FFFFFFF])
        raw = ctypes.string_at(libc.calls[0][3].value, 16)
        self.assertEqual(struct.unpack_from("=Q", raw, 0)[0], (1 << 31) | 0x1FFF)
        self.assertEqual(struct.unpack_from("=i", raw, 8)[0], 0x7FFFFFFF)

    def test_syscall_error_raises_and_still_closes_fd(self):
        libc, _, closes, exc = self._run(rc=-1, err=errno.EPERM)
        self.assertIsInstance(exc, OSError)
        self.assertEqual(exc.errno, errno.EPERM)
        self.assertIn("landlock_add_rule", str(exc))
        self.assertIn("/tmp/ws", str(exc))
        self.assertEqual(closes, [37])
        self.assertEqual(len(libc.calls), 1)

    def test_optional_rule_failure_is_ignored_but_fd_closed(self):
        libc, _, closes, exc = self._run(rc=-1, err=errno.EACCES, permission=False)
        self.assertIsNone(exc)
        self.assertEqual(closes, [37])
        self.assertEqual(len(libc.calls), 1)

    def test_missing_path_skips_open_and_syscall(self):
        libc, opens, closes, exc = self._run(exists=False)
        self.assertIsNone(exc)
        self.assertEqual(opens, [])
        self.assertEqual(closes, [])
        self.assertEqual(libc.calls, [])


class _FakeLandlockLibc:
    def __init__(self):
        self.calls = []

    def syscall(self, *args):
        self.calls.append(args)
        return 123 if len(self.calls) == 1 else 0


class RulesetAttrUntouchedTest(unittest.TestCase):
    def test_abi4_ruleset_attr_stays_16_byte_qq(self):
        """`_path_beneath_attr` 的改动不能波及 ABI>=4 的 ruleset 属性。"""
        libc = _FakeLandlockLibc()
        closed = []
        with mock.patch.object(L, "_libc", return_value=libc), \
                mock.patch.object(L, "_landlock_abi", return_value=4), \
                mock.patch.object(L, "_prctl", return_value=0), \
                mock.patch.object(L, "_add_path_rule") as add_rule, \
                mock.patch.object(L.os, "close", side_effect=closed.append):
            L._apply_landlock("L1", "/tmp/ws", ROOT / "panel", [])
        self.assertEqual(len(libc.calls), 2)
        create = libc.calls[0]
        self.assertEqual(create[0].value, L._SYS_LANDLOCK_CREATE_RULESET)
        self.assertEqual(create[2].value, 16)
        raw = ctypes.string_at(create[1].value, 16)
        self.assertEqual(struct.unpack_from("=QQ", raw, 0), (L._fs_all(4), 0))
        self.assertEqual(closed, [123])
        self.assertTrue(add_rule.called)


class ArchCapabilityTest(unittest.TestCase):
    def test_probe_x86_64_reports_all_features(self):
        with mock.patch.object(L, "_ARCH", "x86_64"), \
                mock.patch.object(L, "_TABLE_KEY", "x86_64"), \
                mock.patch.object(L, "_landlock_abi", return_value=4), \
                mock.patch.object(L, "_seccomp_available", return_value=True):
            probe = L.LinuxBackend().probe()
        self.assertEqual(probe.details["arch"], "x86_64")
        self.assertTrue(all(probe.features.values()))
        self.assertEqual(dict(probe.reasons), {})

    def test_probe_aarch64_marks_seccomp_features_unavailable(self):
        with mock.patch.object(L, "_ARCH", "aarch64"), \
                mock.patch.object(L, "_TABLE_KEY", "aarch64"), \
                mock.patch.object(L, "_landlock_abi", return_value=4), \
                mock.patch.object(L, "_seccomp_available", return_value=True):
            probe = L.LinuxBackend().probe()
        self.assertEqual(probe.details["arch"], "aarch64")
        self.assertTrue(probe.features["fs_isolation"], "aarch64 仍有 Landlock 文件隔离")
        self.assertFalse(probe.features["net_isolation"])
        self.assertFalse(probe.features["privilege_hardening"])
        for name in ("net_isolation", "privilege_hardening"):
            self.assertEqual(probe.reasons[name], "seccomp 不可用或当前架构尚无过滤表")

    def test_engine_degrades_l2_to_l1_on_aarch64(self):
        from core.sandbox import engine
        with mock.patch.object(L, "_ARCH", "aarch64"), \
                mock.patch.object(L, "_TABLE_KEY", "aarch64"), \
                mock.patch.object(L, "_landlock_abi", return_value=4), \
                mock.patch.object(L, "_seccomp_available", return_value=True):
            st = engine._status_dict(L.LinuxBackend().probe(), "L2")
        self.assertEqual(st["supported"], "L1")
        self.assertEqual(st["effective"], "L1")
        self.assertTrue(st["degraded"])
        self.assertEqual(st["missing"], ["net_isolation"])
        self.assertIn("seccomp", st["reasons"]["net_isolation"])
        self.assertEqual(st["details"]["arch"], "aarch64")
        self.assertTrue(st["consent_required"])

    def test_seccomp_table_only_covers_x86_64(self):
        self.assertEqual(set(L._SYSCALL_TABLE), {"x86_64"})

    def test_non_x86_64_l2_l3_seccomp_raise_and_l1_skips(self):
        with mock.patch.object(L, "_ARCH", "aarch64"), \
                mock.patch.object(L, "_TABLE_KEY", "aarch64"):
            for level in ("L2", "L3"):
                with self.assertRaises(OSError) as ctx:
                    L._apply_seccomp(level)
                self.assertIn("seccomp 不支持当前架构", str(ctx.exception))
                self.assertIn("aarch64", str(ctx.exception))
            self.assertEqual(L._blocked_syscalls("L1"), [])
            self.assertEqual(L._blocked_syscalls("L2"), [])
            L._apply_seccomp("L1")


class McpLinuxSandboxPolicyTest(unittest.TestCase):
    def test_workspace_access_is_read_only_for_read_profile(self):
        handled = L._fs_all(4)
        self.assertEqual(ML._workspace_access("read", handled), L._fs_read_exec())
        self.assertEqual(ML._workspace_access("write", handled), handled)
        self.assertNotEqual(ML._workspace_access("read", handled), handled)

    def test_mcp_filter_allows_only_af_unix_socket_and_socketpair(self):
        table = L._SYSCALL_TABLE["x86_64"]
        blocked = L._blocked_syscalls("L2")
        ins = ML._mcp_seccomp_program(table, blocked)
        socket_nr = table["socket"]
        pair_nr = table["socketpair"]
        found = set()
        for index, insn in enumerate(ins[:-4]):
            if insn.code == (L._BPF_JMP | L._BPF_JEQ | L._BPF_K) \
                    and insn.k in (socket_nr, pair_nr):
                found.add(insn.k)
                self.assertEqual(insn.jf, 3)
                self.assertEqual(ins[index + 1].code,
                                 L._BPF_LD | L._BPF_W | L._BPF_ABS)
                self.assertEqual(ins[index + 1].k, 16)
                self.assertEqual(ins[index + 2].k, 1)
                self.assertEqual(ins[index + 3].k,
                                 L._SECCOMP_RET_ERRNO | errno.EPERM)
        self.assertEqual(found, {socket_nr, pair_nr})
        connect_nr = table["connect"]
        self.assertTrue(any(
            insn.code == (L._BPF_JMP | L._BPF_JEQ | L._BPF_K)
            and insn.k == connect_nr for insn in ins))
        self.assertEqual(ins[-2].k, L._SECCOMP_RET_ALLOW)
        self.assertEqual(ins[-1].k, L._SECCOMP_RET_ERRNO | errno.EPERM)

    def test_probe_fails_closed_without_landlock_or_seccomp(self):
        with mock.patch.object(ML.L, "_landlock_abi", return_value=0):
            ok, reason = ML.probe()
        self.assertFalse(ok)
        self.assertIn("Landlock", reason)
        with mock.patch.object(ML.L, "_landlock_abi", return_value=4), \
                mock.patch.object(ML.L, "_seccomp_available", return_value=False):
            ok, reason = ML.probe()
        self.assertFalse(ok)
        self.assertIn("seccomp", reason)


def _plain(text: str) -> str:
    """去掉 Markdown 标记与换行/空白，便于跨行断言文案片段。"""
    return re.sub(r"\s+", "", re.sub(r"[`*]", "", text))


# 旧「L1 未设 token 等同控制面 / 可自行批准」的表述；新文档与 UI 必须已改掉。
OLD_L1_PHRASES = (
    "等同于控制面", "默认未设 [panel] token", "默认无 token 时等于控制面",
    "默认未设 token", "自行批准待审批操作", "默认留空 = 不启用",
    "默认免登录与目录权限实现未改", "默认没有口令", "没设时控制台提示一次",
    "留空 = 不启用，行为与以前完全一致",
)


class CopyChainGuardTest(unittest.TestCase):
    """文档 / 示例配置 / 控制台必须同步 L1 新边界（仍不隔离网络 + 自动口令/自动登录）、x86_64 限制与默认 L2。"""

    def test_config_sandbox_mentions_full_l1_chain_and_arch_limit(self):
        text = _plain(CONFIG)
        for needle in ("不隔离网络", "仍可访问", "127.0.0.1:8090", "自动生成", "自动登录",
                       "沙箱内读不到 token", "401", "不能访问控制面", "L2/L3",
                       "共享主机仍建议自设 [panel] token", "同 OS 账号下未沙箱",
                       "写不进去", "不静默降级"):
            self.assertIn(_plain(needle), text, "CONFIG [sandbox] L1 风险链缺：" + needle)
        for needle in ("seccomp 系统调用表只覆盖 x86_64", "aarch64/arm64", "setsid/setpgid",
                       "Landlock 文件隔离", "seccomp 不支持当前架构"):
            self.assertIn(_plain(needle), text, "CONFIG Linux 架构限制缺：" + needle)

    def test_config_panel_documents_token_auto_generation_login_and_shared_host(self):
        text = _plain(CONFIG)
        self.assertIn("[panel]访问口令与共享主机", text)
        for needle in ("未启用 L1 且未显式设置时默认免登录", "L1 自动口令", "自动登录",
                       "secrets.token_urlsafe(32)", "已有显式 token 保留、不覆盖",
                       "清空后重启或重新选 L1 会重新生成", "写不进去时", "默认 L2 / off 不生成 token",
                       "7 天 HttpOnly cookie", "303", "Set-Cookie", "地址栏不再留 token",
                       "X-Panel-Token", "Authorization: Bearer", "同 OS 账号下未沙箱",
                       "共享主机", "[panel] token", "chmod 700 panel/data", "chmod 600",
                       "umask", "755", "644", "Windows 依赖账号主目录 ACL"):
            self.assertIn(_plain(needle), text, "CONFIG [panel] 缺：" + needle)

    def test_usage_and_tools_warn_l1_chain_and_arch(self):
        for name, text in (("USAGE.md", _plain(USAGE)), ("TOOLS.md", _plain(TOOLS))):
            for needle in ("不隔离网络", "127.0.0.1:8090", "自动生成", "自动登录",
                           "沙箱内读不到", "401", "L2/L3", "[panel] token",
                           "同 OS 账号下未沙箱", "x86_64", "aarch64/arm64",
                           "seccomp 不支持当前架构", "setsid/setpgid"):
                self.assertIn(_plain(needle), text, f"{name} 缺：{needle}")

    def test_architecture_l1_section_updated(self):
        text = _plain(ARCH)
        for needle in ("不隔离网络", "自动生成", "自动登录", "沙箱内读不到 token",
                       "L1 自动口令与自动登录", "secrets.token_urlsafe(32)", "Set-Cookie",
                       "303", "HttpOnly", "不能访问控制面", "401", "显式 [panel] token",
                       "同 OS 账号下未沙箱", "未启用 L1 且未显式设置时默认免登录",
                       "未加 aarch64 表", "共享主机仍建议自设 [panel] token",
                       "seccomp 系统调用表只覆盖 x86_64", "aarch64/arm64", "setsid/setpgid"):
            self.assertIn(_plain(needle), text, "ARCHITECTURE L1 段缺：" + needle)

    def test_example_config_warns_l1_and_panel(self):
        text = _plain(EXAMPLE)
        for needle in ("不隔离网络", "127.0.0.1:8090", "自动生成", "自动登录",
                       "沙箱内读不到", "L1 调面板 API 需要凭据（401）", "L2/L3",
                       "共享主机仍建议自设 [panel] token", "同 OS 账号下未沙箱",
                       "未启用 L1 且未显式设置时默认免登录", "共享主机应设置 [panel] token",
                       "seccomp 系统调用表只覆盖 x86_64", "aarch64/arm64", "setsid/setpgid",
                       "seccomp 不支持当前架构", "chmod 700 panel/data", "chmod 600", "755/644"):
            self.assertIn(_plain(needle), text, "示例配置缺：" + needle)

    def test_docs_make_l2_the_default_sandbox_level(self):
        text = _plain(CONFIG)
        for needle in ("没有[sandbox]段、level留空或写成未知值=默认L2",
                       "只有显式写level=off才关闭",
                       "老配置升级后没有该段也会默认L2",
                       "没写/留空/未知值=L2",
                       "示例配置（scripts/llama.conf.example.ini）里level=L2"):
            self.assertIn(needle, text, "CONFIG 默认 L2 表述缺：" + needle)
        self.assertNotIn("配置文件里没写/留空/未知值=off", text)
        self.assertNotIn("默认仍是off", text)
        self.assertIn("默认值：配置缺[sandbox]/空/未知=L2（显式off才关闭；老配置升级后没有该段也默认L2）",
                      _plain(ARCH))
        usage = _plain(USAGE)
        self.assertIn("沙箱默认L2", usage)
        self.assertIn("没有[sandbox]段、level留空或未知值都默认按L2运行", usage)
        self.assertIn("只有显式level=off才关闭", usage)
        self.assertIn("不要把L1当默认（缺省为L2，显式off才关闭）", _plain(TOOLS))
        self.assertIn("缺省（没有本段/level留空/未知值）=默认L2；显式off才关闭；"
                      "老配置升级后没有本段也默认L2", _plain(EXAMPLE))

    def test_sandbox_ui_has_arch_warning_branch(self):
        for needle in ("function sandboxArchWarning(st)", "details.arch", 'arch === "x86_64"',
                       "T(SANDBOX_ARCH_WARNING, { arch: arch })",
                       "features.net_isolation && features.privilege_hardening",
                       "const archWarning = sandboxArchWarning(st);", "rows.push(archWarning)"):
            self.assertIn(needle, SANDBOX_JS, "sandbox.js 架构提示缺：" + needle)
        for needle in ("L1 只做文件隔离、不隔离网络", "127.0.0.1:8090", "自动生成",
                       "自动登录", "沙箱内读不到", "L2/L3", "共享主机", "[panel] token"):
            self.assertIn(needle, UI_HTML, "ui.html L1 提示缺：" + needle)
        for old in OLD_L1_PHRASES:
            self.assertNotIn(old, UI_HTML, "ui.html 仍残留旧 L1 提示：" + old)

    def test_old_l1_control_plane_claims_removed_everywhere(self):
        for name, text in (("CONFIG", CONFIG), ("USAGE", USAGE), ("TOOLS", TOOLS),
                           ("ARCH", ARCH), ("EXAMPLE", EXAMPLE), ("UI_HTML", UI_HTML),
                           ("SANDBOX_JS", SANDBOX_JS)):
            plain = _plain(text)
            for old in OLD_L1_PHRASES:
                self.assertNotIn(_plain(old), plain, f"{name} 仍残留旧 L1 表述：{old}")


if __name__ == "__main__":
    unittest.main()
