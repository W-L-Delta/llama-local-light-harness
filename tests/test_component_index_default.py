# -*- coding: utf-8 -*-
"""内置组件索引：可解析、变体元数据完整、平台匹配。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.component_index import ComponentIndex  # noqa: E402

INDEX = ROOT / "panel" / "components.index.json"


class DefaultComponentIndexCase(unittest.TestCase):
    def test_index_parses_and_has_llama_variants(self):
        idx = ComponentIndex.from_file(INDEX)
        self.assertIn("llama.cpp", idx.ids())
        spec = idx.component("llama.cpp")
        self.assertEqual(spec.recommended_version, "b13893")
        self.assertEqual(set(spec.versions["b13893"].variants),
                         {"win-x64-cpu", "win-x64-vulkan", "linux-x64-cpu"})
        cpu = spec.versions["b13893"].variants["win-x64-cpu"]
        self.assertEqual(cpu.install_type, "archive")
        self.assertEqual(len(cpu.sha256), 64)
        self.assertEqual(cpu.entry, "llama-server.exe")
        linux = spec.versions["b13893"].variants["linux-x64-cpu"]
        self.assertEqual(linux.strip_components, 1)
        self.assertEqual(linux.entry, "llama-server")

    def test_default_index_has_china_mirrors(self):
        idx = ComponentIndex.from_file(INDEX)
        for cid in ("llama.cpp", "tlh"):
            for version in idx.component(cid).versions.values():
                for variant in version.variants.values():
                    self.assertEqual(len(variant.mirrors), 2)
                    self.assertEqual(variant.mirrors[0], "https://gh-proxy.com/" + variant.url)
                    self.assertEqual(variant.mirrors[1], "https://gh-proxy.org/" + variant.url)
        mcp = idx.variant("mcp.filesystem", "3.0.0", "any-any-node24")
        self.assertEqual(mcp.mirrors,
                         ("https://registry.npmmirror.com/" + mcp.url[len("https://registry.npmjs.org/"):],))
        for dep in mcp.dependencies:
            self.assertEqual(len(dep.mirrors), 1)
            self.assertEqual(dep.mirrors[0], "https://registry.npmmirror.com/" +
                             dep.url[len("https://registry.npmjs.org/"):])

    def test_default_index_has_python_mcp_server_and_node_runtime(self):
        idx = ComponentIndex.from_file(INDEX)
        memory = idx.variant("mcp.episoda", "1.1.2", "any-any-python310")
        self.assertEqual(memory.install_type, "python-package")
        self.assertEqual(memory.size, 19067)
        self.assertEqual(memory.sha256,
                         "7c280f3e662c976b056a717ca2a4242eb390a29307c850a4fb5560d3c81300e3")
        self.assertEqual(memory.package["runtime"], {"python": ">=3.10"})
        self.assertEqual(memory.entry, "site-packages/episoda_core_mcp/server.py")
        node = idx.runtimes["node"]
        self.assertEqual(node.recommended_version, "24.21.0")
        win = node.versions["24.21.0"].variants["win-x64"]
        linux = node.versions["24.21.0"].variants["linux-x64"]
        self.assertEqual(win.size, 37618919)
        self.assertEqual(win.sha256,
                         "158f7685b44de51f6c0df1d153526cbcd3e1bc739a8dfc607721cef75de9e541")
        self.assertEqual(linux.sha256,
                         "fd8e59d5a511510f6a298afb548f18c7d2b1be404d8b4a27d94fbe49f56cb2d6")
        self.assertEqual(linux.entry, "bin/node")


if __name__ == "__main__":
    unittest.main()
