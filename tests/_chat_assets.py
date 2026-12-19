# -*- coding: utf-8 -*-
"""聊天页脚本清单：解析 chat.html 的标签 + main.js 的 ES module import 图。"""
import posixpath
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT_HTML = ROOT / "web" / "chat.html"
ENTRY_URL = "/assets/chat/main.js"
_SCRIPT_RE = re.compile(r"<script\b([^>]*)>", re.I)
_SRC_RE = re.compile(r'src="([^"]+)"')
_IMPORT_RE = re.compile(r'^\s*import\s+["\']([^"\']+)["\']\s*;?\s*$', re.M)


def url_to_path(url: str) -> Path:
    if url.startswith("/assets/"):
        return ROOT / "web" / "assets" / url[len("/assets/"):]
    if url.startswith("/ui-assets/"):
        return ROOT / "panel" / "assets" / url[len("/ui-assets/"):]
    raise ValueError("未知的脚本 URL：" + url)


def _resolve(base_url: str, spec: str) -> str:
    if spec.startswith("/"):
        return posixpath.normpath(spec)
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_url), spec))


def main_imports() -> list:
    text = url_to_path(ENTRY_URL).read_text(encoding="utf-8")
    return [_resolve(ENTRY_URL, spec) for spec in _IMPORT_RE.findall(text)]


def script_tags(html_path=None) -> list:
    text = (Path(html_path) if html_path else CHAT_HTML).read_text(encoding="utf-8")
    out = []
    for attrs in _SCRIPT_RE.findall(text):
        m = _SRC_RE.search(attrs)
        if m:
            out.append((m.group(1), "module" in attrs))
    return out


def loaded_urls(html_path=None, include_vendor=False) -> list:
    """按实际求值顺序返回页面加载的脚本 URL（模块入口展开成依赖列表）。"""
    out = []
    for src, is_module in script_tags(html_path):
        if not include_vendor and src.startswith("/vendor/"):
            continue
        if is_module and src == ENTRY_URL:
            out.extend(main_imports())
            out.append(src)
        else:
            out.append(src)
    return out


def loaded_scripts(html_path=None, include_vendor=False) -> list:
    """[(URL, 磁盘 Path)]；跳过第三方 vendor。"""
    return [(url, url_to_path(url)) for url in loaded_urls(html_path, include_vendor)
            if url.endswith(".js") and (include_vendor or not url.startswith("/vendor/"))]
