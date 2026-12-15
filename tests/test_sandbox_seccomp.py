# -*- coding: utf-8 -*-
"""Linux seccomp 拒绝表的纯 Python 测试（Windows / 非 x86_64 也能跑）。

用极简 classic BPF 解释器执行 `linux._seccomp_program()` 生成的过滤器，验证：
- 非 x86_64 arch 一律拒绝（原有逻辑）；
- x32 ABI 号（`__X32_SYSCALL_BIT = 0x40000000`）在 arch 检查之后、原生号比较之前被拒；
- L2 拦网络 + io_uring + ptrace/process_vm_* + setsid/setpgid；
- L3 保留原有拒绝项，并补上 pidfd_* 与 process_madvise；`clone3` 有意不拦；
- L1 仍只拦 setsid/setpgid。

真实内核里的 Landlock/seccomp 行为在 `test_sandbox_linux.py`（仅 Linux）验证。
"""
import errno
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.sandbox import linux as sandbox_linux  # noqa: E402

L = sandbox_linux

# 独立于被测模块写死内核 ABI 常量，避免“模块常量写错、测试跟着错”。
ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_I386 = 0x40000003
AUDIT_ARCH_AARCH64 = 0xC00000B7
X32_BIT = 0x40000000
ALLOW = 0x7FFF0000
EPERM = 0x00050000 | errno.EPERM

# 当前模块只提供 x86_64 过滤表；其他架构（如 aarch64）由 probe 报告不可用。
_ARCH_READY = (
    L._AUDIT_ARCH == ARCH_X86_64 and L._TABLE_KEY == "x86_64"
)

# 修改前 L3 的原有用例；本次只允许新增，不允许悄悄移除。
_ORIGINAL_L3 = (
    "ptrace", "process_vm_readv", "process_vm_writev", "mount", "umount2",
    "pivot_root", "chroot", "unshare", "setns", "keyctl", "add_key",
    "request_key", "bpf", "perf_event_open", "userfaultfd", "reboot",
    "kexec_load", "kexec_file_load", "init_module", "finit_module",
    "delete_module", "open_by_handle_at", "name_to_handle_at", "setuid",
    "setgid", "setreuid", "setregid", "setresuid", "setresgid", "setfsuid",
    "setfsgid", "capset", "acct", "swapon", "swapoff", "sethostname",
    "setdomainname", "iopl", "ioperm", "personality", "syslog", "vhangup",
    "uselib", "modify_ldt", "io_uring_setup", "io_uring_enter",
    "io_uring_register", "open_tree", "move_mount", "fsopen", "fsconfig",
    "fsmount", "fspick", "process_mrelease",
)

_SUPPORTED_CODES = {
    L._BPF_LD | L._BPF_W | L._BPF_ABS,
    L._BPF_JMP | L._BPF_JEQ | L._BPF_K,
    L._BPF_JMP | L._BPF_JSET | L._BPF_K,
    L._BPF_RET | L._BPF_K,
}


def _run_bpf(insns, *, nr, arch=ARCH_X86_64):
    """极简 classic BPF 解释器：只实现本模块 seccomp 程序用到的指令子集。

    seccomp_data：offset 0 = nr，offset 4 = arch（x86_64 / Windows 均为小端）。
    跳转语义与内核一致：目标 = pc + 1 + jt/jf；返回 RET 的 k。
    """
    data = struct.pack("<II", nr & 0xFFFFFFFF, arch & 0xFFFFFFFF)
    a = 0
    pc = 0
    for _ in range(10000):
        ins = insns[pc]
        if ins.code == (L._BPF_LD | L._BPF_W | L._BPF_ABS):
            if ins.k not in (0, 4):
                raise AssertionError(f"解释器只支持 nr/arch 偏移，收到 {ins.k}")
            a = struct.unpack_from("<I", data, ins.k)[0]
            pc += 1
        elif ins.code == (L._BPF_JMP | L._BPF_JEQ | L._BPF_K):
            pc += 1 + (ins.jt if a == ins.k else ins.jf)
        elif ins.code == (L._BPF_JMP | L._BPF_JSET | L._BPF_K):
            pc += 1 + (ins.jt if (a & ins.k) else ins.jf)
        elif ins.code == (L._BPF_RET | L._BPF_K):
            return ins.k
        else:
            raise AssertionError(f"不支持的 BPF 指令 @{pc}: code=0x{ins.code:04x}")
        if not 0 <= pc < len(insns):
            raise AssertionError(f"BPF 跳转越界：pc={pc}，程序长度={len(insns)}")
    raise AssertionError("BPF 程序在 10000 步内没有 RET，疑似死循环")


def _action(level, nr, arch=ARCH_X86_64):
    """按级别生成过滤器并解释执行，返回 seccomp 动作值。"""
    return _run_bpf(L._seccomp_program(L._blocked_syscalls(level)), nr=nr, arch=arch)


class SeccompAbiConstantsTest(unittest.TestCase):
    """防止常量写错：这些值必须与内核 seccomp/BPF ABI 一致。"""

    def test_kernel_abi_constants(self):
        self.assertEqual(L._SECCOMP_RET_ALLOW, 0x7FFF0000)
        self.assertEqual(L._SECCOMP_RET_ERRNO, 0x00050000)
        self.assertEqual(L._BPF_JSET, 0x40)
        self.assertEqual(L._X32_SYSCALL_BIT, 0x40000000)
        self.assertEqual(L._BPF_LD | L._BPF_W | L._BPF_ABS, 0x20)
        self.assertEqual(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, 0x15)
        self.assertEqual(L._BPF_JMP | L._BPF_JSET | L._BPF_K, 0x45)
        self.assertEqual(L._BPF_RET | L._BPF_K, 0x06)

    def test_x32_bit_is_bit_30(self):
        self.assertEqual(X32_BIT, 1 << 30)
        self.assertEqual(L._X32_SYSCALL_BIT, X32_BIT)


class BpfInterpreterSelfTest(unittest.TestCase):
    """先证明解释器本身按 classic BPF 语义执行，避免行为测试空转。"""

    def test_jset_true_and_false_paths(self):
        prog = [
            L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 0),
            L._bpf_insn(L._BPF_JMP | L._BPF_JSET | L._BPF_K, X32_BIT, jt=1, jf=0),
            L._bpf_insn(L._BPF_RET | L._BPF_K, ALLOW),
            L._bpf_insn(L._BPF_RET | L._BPF_K, EPERM),
        ]
        self.assertEqual(_run_bpf(prog, nr=0), ALLOW)
        self.assertEqual(_run_bpf(prog, nr=39), ALLOW)
        self.assertEqual(_run_bpf(prog, nr=X32_BIT), EPERM)
        self.assertEqual(_run_bpf(prog, nr=X32_BIT | 41), EPERM)

    def test_jset_jf_path(self):
        prog = [
            L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 0),
            L._bpf_insn(L._BPF_JMP | L._BPF_JSET | L._BPF_K, X32_BIT, jt=0, jf=1),
            L._bpf_insn(L._BPF_RET | L._BPF_K, EPERM),
            L._bpf_insn(L._BPF_RET | L._BPF_K, ALLOW),
        ]
        self.assertEqual(_run_bpf(prog, nr=X32_BIT | 1), EPERM)
        self.assertEqual(_run_bpf(prog, nr=1), ALLOW)

    def test_jeq_and_arch_load(self):
        prog = [
            L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 4),
            L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, ARCH_X86_64, jt=1, jf=0),
            L._bpf_insn(L._BPF_RET | L._BPF_K, EPERM),
            L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 0),
            L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, 41, jt=1, jf=0),
            L._bpf_insn(L._BPF_RET | L._BPF_K, ALLOW),
            L._bpf_insn(L._BPF_RET | L._BPF_K, EPERM),
        ]
        self.assertEqual(_run_bpf(prog, nr=41, arch=ARCH_X86_64), EPERM)
        self.assertEqual(_run_bpf(prog, nr=0, arch=ARCH_X86_64), ALLOW)
        self.assertEqual(_run_bpf(prog, nr=0, arch=AUDIT_ARCH_I386), EPERM)


@unittest.skipUnless(_ARCH_READY, "当前架构没有 x86_64 seccomp 过滤表")
class SeccompProgramStructureTest(unittest.TestCase):
    """检查 BPF 程序的指令布局与跳转补丁（经典 BPF 的 8 位偏移约束）。"""

    def test_header_order_arch_then_nr_then_x32_then_compares(self):
        for level in ("L1", "L2", "L3"):
            blocked = sorted(set(L._blocked_syscalls(level)))
            prog = L._seccomp_program(blocked)
            self.assertEqual(prog[0].code, L._BPF_LD | L._BPF_W | L._BPF_ABS)
            self.assertEqual(prog[0].k, 4, "必须先取 seccomp_data.arch")
            self.assertEqual(prog[1].code, L._BPF_JMP | L._BPF_JEQ | L._BPF_K)
            self.assertEqual(prog[1].k, ARCH_X86_64)
            self.assertEqual((prog[1].jt, prog[1].jf), (1, 0), "arch 正确跳到取 nr")
            self.assertEqual(prog[2].code, L._BPF_RET | L._BPF_K)
            self.assertEqual(prog[2].k, EPERM, "arch 不匹配直接拒绝")
            self.assertEqual(prog[3].code, L._BPF_LD | L._BPF_W | L._BPF_ABS)
            self.assertEqual(prog[3].k, 0, "arch 通过后才取 nr")
            self.assertEqual(prog[4].code, L._BPF_JMP | L._BPF_JSET | L._BPF_K)
            self.assertEqual(prog[4].k, X32_BIT, "JSET 检查 __X32_SYSCALL_BIT")
            # 前 4 条（arch 检查 + 取 nr）之后、任何 syscall 号比较之前。
            compares = [
                i for i in range(5, len(prog))
                if prog[i].code == (L._BPF_JMP | L._BPF_JEQ | L._BPF_K)
                and prog[i].k in set(blocked)
            ]
            self.assertEqual(len(compares), len(blocked), level)
            self.assertEqual(compares[0], 5, "x32 检查后紧跟黑名单比较")

    def test_x32_jset_jumps_to_shared_deny(self):
        for level in ("L1", "L2", "L3"):
            prog = L._seccomp_program(L._blocked_syscalls(level))
            jset = prog[4]
            self.assertEqual(jset.k, X32_BIT)
            self.assertEqual(jset.jf, 0, "非 x32 号继续走黑名单比较")
            dest = 4 + 1 + jset.jt
            self.assertLess(dest, len(prog))
            self.assertEqual(prog[dest].code, L._BPF_RET | L._BPF_K)
            self.assertEqual(prog[dest].k, EPERM, "x32 号跳到共享 EPERM 拒绝块")

    def test_every_compare_jumps_to_shared_deny(self):
        for level in ("L1", "L2", "L3"):
            blocked = sorted(set(L._blocked_syscalls(level)))
            prog = L._seccomp_program(blocked)
            deny_at = len(prog) - 1
            compares = [
                i for i in range(5, deny_at)
                if prog[i].code == (L._BPF_JMP | L._BPF_JEQ | L._BPF_K)
            ]
            self.assertEqual([prog[i].k for i in compares], blocked, level)
            for i in compares:
                self.assertEqual(prog[i].jf, 0, f"{level} #{i}")
                self.assertEqual(i + 1 + prog[i].jt, deny_at, f"{level} #{i}")

    def test_program_satisfies_basic_classic_bpf_constraints(self):
        allowed_ret = {ALLOW, EPERM}
        for level in ("L1", "L2", "L3"):
            prog = L._seccomp_program(L._blocked_syscalls(level))
            n = len(prog)
            self.assertLessEqual(n, 4096, "seccomp BPF 指令数上限")
            self.assertLess(n, 256, "经典 BPF 跳转偏移只有 8 位，黑名单需 < 255 项")
            self.assertEqual(prog[-1].code, L._BPF_RET | L._BPF_K)
            self.assertEqual(prog[-1].k, EPERM)
            for i, ins in enumerate(prog):
                self.assertIn(ins.code, _SUPPORTED_CODES, f"{level} #{i}")
                if ins.code == (L._BPF_LD | L._BPF_W | L._BPF_ABS):
                    self.assertIn(ins.k, (0, 4), f"{level} #{i}")
                elif ins.code in (
                    L._BPF_JMP | L._BPF_JEQ | L._BPF_K,
                    L._BPF_JMP | L._BPF_JSET | L._BPF_K,
                ):
                    for off in (ins.jt, ins.jf):
                        self.assertGreaterEqual(off, 0)
                        self.assertLess(i + 1 + off, n, f"{level} #{i} 跳转越界")
                else:
                    self.assertIn(ins.k, allowed_ret, f"{level} #{i}")

    def test_empty_blocklist_still_has_arch_and_x32_checks(self):
        prog = L._seccomp_program([])
        self.assertEqual(_run_bpf(prog, nr=0), ALLOW)
        self.assertEqual(_run_bpf(prog, nr=41), ALLOW)
        self.assertEqual(_run_bpf(prog, nr=X32_BIT), EPERM)
        self.assertEqual(_run_bpf(prog, nr=X32_BIT | 41), EPERM)
        self.assertEqual(_run_bpf(prog, nr=0, arch=AUDIT_ARCH_I386), EPERM)

    def test_oversized_blocklist_raises_instead_of_silent_wrap(self):
        # 共享 deny 目标的 8 位跳转最多覆盖 254 个比较；溢出必须显式报错。
        with self.assertRaises(ValueError):
            L._seccomp_program(list(range(300)))


@unittest.skipUnless(_ARCH_READY, "当前架构没有 x86_64 seccomp 过滤表")
class SyscallPolicyTableTest(unittest.TestCase):
    """策略表本身：L1/L2/L3 各拦什么、syscall 号定义齐全、clone3 有意不拦。"""

    def test_every_named_syscall_has_definition(self):
        table = L._SYSCALL_TABLE["x86_64"]
        names = (set(L._NET_SYSCALLS) | set(L._GROUP_HARDENING)
                 | set(L._L2_HARDENING) | set(L._L3_DANGEROUS))
        for name in sorted(names):
            self.assertIn(name, table, f"缺少 syscall 号定义：{name}")
            self.assertIsInstance(table[name], int, name)
            self.assertGreaterEqual(table[name], 0, name)
            self.assertLess(table[name], X32_BIT, name)

    def test_l2_hardening_mapping(self):
        expected = {
            "io_uring_setup": 425,
            "io_uring_enter": 426,
            "io_uring_register": 427,
            "ptrace": 101,
            "process_vm_readv": 310,
            "process_vm_writev": 311,
        }
        table = L._SYSCALL_TABLE["x86_64"]
        self.assertEqual(set(L._L2_HARDENING), set(expected))
        for name, nr in expected.items():
            self.assertEqual(table[name], nr, name)

    def test_l1_only_blocks_group_hardening(self):
        self.assertEqual(set(L._blocked_syscalls("L1")), {112, 109})
        # 网络 / io_uring / ptrace 均不在 L1（保持既有 L1 语义与文档一致）。
        for nr in (41, 42, 53, 101, 310, 311, 425, 426, 427, 438):
            self.assertNotIn(nr, L._blocked_syscalls("L1"))

    def test_l2_blocks_network_io_uring_ptrace_and_process_vm(self):
        blocked = set(L._blocked_syscalls("L2"))
        for nr in (
            41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55,
            288, 299, 307,  # accept4 / recvmmsg / sendmmsg
            112, 109,        # setsid / setpgid
            425, 426, 427,   # io_uring_*
            101, 310, 311,   # ptrace / process_vm_*
        ):
            self.assertIn(nr, blocked, f"L2 应拒绝 {nr}")
        self.assertLessEqual(set(L._blocked_syscalls("L1")), blocked)

    def test_l3_keeps_original_entries_and_adds_pidfd(self):
        self.assertTrue(set(_ORIGINAL_L3) <= set(L._L3_DANGEROUS))
        table = L._SYSCALL_TABLE["x86_64"]
        added = {
            "pidfd_send_signal": 424,
            "pidfd_open": 434,
            "pidfd_getfd": 438,
            "process_madvise": 440,
        }
        for name, nr in added.items():
            self.assertIn(name, L._L3_DANGEROUS, name)
            self.assertEqual(table[name], nr, name)
        blocked = set(L._blocked_syscalls("L3"))
        self.assertLessEqual(set(L._blocked_syscalls("L2")), blocked)
        for nr in (424, 434, 438, 440):
            self.assertIn(nr, blocked, f"L3 应拒绝 {nr}")

    def test_clone3_is_defined_but_intentionally_not_blocked(self):
        # 不盲禁 clone3：glibc 只在 ENOSYS 时回退 clone，EPERM 会打断 fork/线程。
        self.assertEqual(L._SYSCALL_TABLE["x86_64"]["clone3"], 435)
        self.assertNotIn("clone3", L._L3_DANGEROUS)
        for level in ("L1", "L2", "L3"):
            self.assertNotIn(435, L._blocked_syscalls(level), level)


@unittest.skipUnless(_ARCH_READY, "当前架构没有 x86_64 seccomp 过滤表")
class SeccompLevelBehaviorTest(unittest.TestCase):
    """用解释器跑真实生成的过滤器，验证各原生号 / x32 号 / 错误 arch 的动作。"""

    def test_wrong_arch_denied_at_every_level(self):
        for level in ("L1", "L2", "L3"):
            for arch in (AUDIT_ARCH_I386, AUDIT_ARCH_AARCH64, 0, ARCH_X86_64 ^ 1):
                self.assertEqual(_action(level, 0, arch), EPERM, (level, hex(arch)))
                self.assertEqual(_action(level, 39, arch), EPERM, (level, hex(arch)))
                self.assertEqual(_action(level, 41, arch), EPERM, (level, hex(arch)))
                self.assertEqual(_action(level, X32_BIT | 39, arch), EPERM,
                                 (level, hex(arch)))

    def test_l2_native_blocks_network_io_uring_ptrace_and_group(self):
        for nr in (41, 42, 43, 44, 53, 101, 310, 311, 425, 426, 427, 112, 109):
            self.assertEqual(_action("L2", nr), EPERM, f"L2 应拒绝 {nr}")

    def test_l2_allows_normal_syscalls(self):
        for nr in (0, 1, 3, 39, 60, 102, 231, 257, 435):
            self.assertEqual(_action("L2", nr), ALLOW, f"L2 不应拒绝 {nr}")

    def test_l2_x32_syscalls_all_denied(self):
        # 原生允许的 read(0)/getpid(39) 带上 x32 位也必须拒绝。
        self.assertEqual(_action("L2", 0), ALLOW)
        self.assertEqual(_action("L2", 39), ALLOW)
        for nr in (0, 1, 39, 41, 101, 425, 438):
            self.assertEqual(_action("L2", X32_BIT | nr), EPERM, f"x32|{nr}")

    def test_l3_blocks_dangerous_pidfd_and_process_madvise(self):
        for nr in (101, 105, 106, 165, 310, 311, 321, 424, 425, 434, 438, 440, 448):
            self.assertEqual(_action("L3", nr), EPERM, f"L3 应拒绝 {nr}")

    def test_l3_allows_normal_syscalls_and_clone3(self):
        for nr in (0, 1, 3, 39, 60, 231, 257, 435):
            self.assertEqual(_action("L3", nr), ALLOW, f"L3 不应拒绝 {nr}")

    def test_l3_x32_syscalls_all_denied(self):
        for nr in (0, 39, 101, 105, 438):
            self.assertEqual(_action("L3", X32_BIT | nr), EPERM, f"x32|{nr}")

    def test_l1_keeps_network_and_hardening_allowed(self):
        for nr in (41, 42, 53, 101, 310, 311, 425, 426, 427, 435):
            self.assertEqual(_action("L1", nr), ALLOW, f"L1 不应拒绝 {nr}")
        for nr in (109, 112):
            self.assertEqual(_action("L1", nr), EPERM, f"L1 应拒绝 {nr}")
        # 拒绝 x32 位是过滤器级行为，L1 也生效（否则 x32|112 可绕过 setsid 拒绝）。
        self.assertEqual(_action("L1", X32_BIT | 112), EPERM)

    def test_every_blocked_number_denied_native_and_x32(self):
        for level in ("L1", "L2", "L3"):
            blocked = L._blocked_syscalls(level)
            self.assertTrue(blocked, level)
            prog = L._seccomp_program(blocked)
            for nr in blocked:
                self.assertEqual(_run_bpf(prog, nr=nr), EPERM,
                                 f"{level} 原生号 {nr}")
                self.assertEqual(_run_bpf(prog, nr=X32_BIT | nr), EPERM,
                                 f"{level} x32 号 {nr}")

    def test_unblocked_syscalls_are_allowed(self):
        for level in ("L1", "L2", "L3"):
            blocked = set(L._blocked_syscalls(level))
            for nr in (0, 1, 3, 39, 60, 231, 257, 435):
                self.assertNotIn(nr, blocked, f"{level} 不应拒绝 {nr}")
                self.assertEqual(_action(level, nr), ALLOW, f"{level} {nr}")

    def test_jset_is_bit_test_not_equality(self):
        # 只有 bit 30 被置位的号才触发 x32 拒绝；0x40000000|N 的 N 不影响判断。
        for nr in (0x40000000, 0x40000001, 0x40000027, 0x400001A9, 0x7FFFFFFF):
            self.assertEqual(_action("L2", nr), EPERM, hex(nr))
        # 没有 bit 30 的普通号走黑名单逻辑。
        self.assertEqual(_action("L2", 39), ALLOW)
        self.assertEqual(_action("L2", 41), EPERM)


if __name__ == "__main__":
    unittest.main()
