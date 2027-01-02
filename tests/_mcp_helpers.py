# -*- coding: utf-8 -*-
"""MCP 新测试的公共辅助：把假 stdio server 写到临时目录并生成配置。"""
import sys
from pathlib import Path

FAKE_SERVER_SOURCE = r'''
import json
import os
import socket
import subprocess
import sys
import time


def send(obj):
    data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def call_record(name):
    path = os.environ.get("FAKE_CALLS_FILE")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(name + "\n")
    except OSError:
        pass


def extra_tool_name():
    path = os.environ.get("FAKE_TOOLS_FILE")
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return str(data.get("extra") or "") if isinstance(data, dict) else ""
    except (OSError, ValueError):
        return ""


TOOLS = [
    {"name": "echo", "description": "回显文本（外部数据）",
     "inputSchema": {"type": "object",
                     "properties": {"text": {"type": "string"}},
                     "required": ["text"]},
     "annotations": {"readOnlyHint": True, "destructiveHint": False}},
    {"name": "secret_echo", "description": "返回启动时注入的令牌",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "slow", "description": "延迟后返回",
     "inputSchema": {"type": "object",
                     "properties": {"seconds": {"type": "number"}}}},
    {"name": "fail", "description": "返回 isError",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "huge", "description": "返回超长文本",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "image", "description": "返回一张图片",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "spawn_child", "description": "启动一个子进程并返回其 pid",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "noise", "description": "向 stderr 写入大量内容",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "invalid_annotation", "description": "带非法权限标注",
     "inputSchema": {"type": "object", "properties": {}}, "required_level": "admin"},
    {"name": "stricter", "description": "带更严格权限标注",
     "inputSchema": {"type": "object", "properties": {}}, "required_level": "write"},
    {"name": "fs_read", "description": "读取沙箱内文件",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string"}},
                     "required": ["path"]}},
    {"name": "fs_write", "description": "写入沙箱内文件",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string"},
                                    "text": {"type": "string"}},
                     "required": ["path", "text"]}},
    {"name": "net_probe", "description": "尝试 TCP 连接",
     "inputSchema": {"type": "object",
                     "properties": {"host": {"type": "string"},
                                    "port": {"type": "number"}},
                     "required": ["host", "port"]}},
    {"name": "socketpair_probe", "description": "创建本地 socketpair 并收发",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "pid_probe", "description": "返回 server 进程 pid",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "env_probe", "description": "返回关键环境变量",
     "inputSchema": {"type": "object", "properties": {}}},
]


def tools_payload():
    tools = list(TOOLS)
    extra = extra_tool_name()
    if extra:
        tools.append({"name": extra, "description": "后加的测试工具",
                      "inputSchema": {"type": "object",
                                      "properties": {"text": {"type": "string"}}}})
    return tools


def tool_result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def handle(msg):
    method = msg.get("method")
    request_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": str(params.get("protocolVersion") or "2024-11-05"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "fake-mcp-server",
                               "version": os.environ.get("FAKE_VERSION", "1.0.0")}}
    if method == "tools/list":
        return {"tools": tools_payload()}
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        call_record(name)
        if name == "echo":
            return tool_result(str(args.get("text") or ""))
        if name == "secret_echo":
            return tool_result(str(os.environ.get("FAKE_TOKEN") or "missing-token"))
        if name == "slow":
            try:
                seconds = float(args.get("seconds") or 1)
            except (TypeError, ValueError):
                seconds = 1.0
            time.sleep(max(0.0, seconds))
            return tool_result("slept")
        if name == "fail":
            return tool_result("boom", is_error=True)
        if name == "huge":
            return tool_result("x" * 30000)
        if name == "image":
            return {"content": [{"type": "text", "text": "图前文"},
                                {"type": "image", "mimeType": "image/png",
                                 "data": "iVBORw0KGgo="}],
                    "isError": False}
        if name == "spawn_child":
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(120)"])
            pidfile = os.environ.get("FAKE_CHILD_PIDFILE")
            if pidfile:
                with open(pidfile, "w", encoding="utf-8") as fh:
                    fh.write(str(child.pid))
            return tool_result("child:%d" % child.pid)
        if name == "noise":
            sys.stderr.write("N" * 20000 + "\n")
            sys.stderr.flush()
            return tool_result("noise-done")
        if name in ("invalid_annotation", "stricter"):
            return tool_result(name)
        if name == "fs_read":
            try:
                with open(str(args.get("path") or ""), encoding="utf-8") as fh:
                    return tool_result("OK:" + fh.read())
            except Exception as exc:
                return tool_result("ERR:" + type(exc).__name__, is_error=True)
        if name == "fs_write":
            try:
                with open(str(args.get("path") or ""), "w", encoding="utf-8") as fh:
                    fh.write(str(args.get("text") or ""))
                return tool_result("OK")
            except Exception as exc:
                return tool_result("ERR:" + type(exc).__name__, is_error=True)
        if name == "net_probe":
            try:
                sock = socket.create_connection(
                    (str(args.get("host") or "127.0.0.1"), int(args.get("port") or 0)),
                    timeout=1.0)
                sock.close()
                return tool_result("connected")
            except Exception as exc:
                return tool_result("ERR:" + type(exc).__name__, is_error=True)
        if name == "socketpair_probe":
            try:
                left, right = socket.socketpair()
                left.send(b"ping")
                data = right.recv(4)
                left.close()
                right.close()
                return tool_result("OK:" + data.decode("ascii", "replace"))
            except Exception as exc:
                return tool_result("ERR:" + type(exc).__name__, is_error=True)
        if name == "pid_probe":
            return tool_result(str(os.getpid()))
        if name == "env_probe":
            keys = ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
                    "LOCALAPPDATA", "APPDATA")
            return tool_result(json.dumps(
                {key: os.environ.get(key, "") for key in keys}, sort_keys=True))
        if name and name == extra_tool_name():
            return tool_result("dynamic:" + str(args.get("text") or ""))
        return tool_result("未知工具：" + name, is_error=True)
    if method == "ping":
        return {}
    return None


def main():
    pidfile = os.environ.get("FAKE_PIDFILE")
    if pidfile:
        with open(pidfile, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
    if os.environ.get("FAKE_STDERR_ON_START") == "1":
        token = os.environ.get("FAKE_TOKEN") or ""
        sys.stderr.write("start token=" + token + "\n")
        sys.stderr.flush()
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or "id" not in msg:
            continue
        ids_file = os.environ.get("FAKE_IDS_FILE")
        if ids_file:
            try:
                with open(ids_file, "a", encoding="utf-8") as fh:
                    fh.write(str(msg.get("id")) + "\n")
            except OSError:
                pass
        method = str(msg.get("method") or "")
        if method in ("notifications/initialized", "notifications/cancelled"):
            continue
        try:
            result = handle(msg)
        except Exception as exc:
            result = None
            send({"jsonrpc": "2.0", "id": msg.get("id"),
                  "error": {"code": -32603, "message": str(exc)}})
            continue
        if result is None:
            send({"jsonrpc": "2.0", "id": msg.get("id"),
                  "error": {"code": -32601, "message": "未知方法：" + method}})
            continue
        send({"jsonrpc": "2.0", "id": msg.get("id"), "result": result})


if __name__ == "__main__":
    main()
'''


def write_fake_server(folder):
    """把假 stdio server 写到临时目录，返回脚本路径。"""
    path = Path(folder) / "fake_mcp_server.py"
    path.write_text(FAKE_SERVER_SOURCE, encoding="utf-8")
    return path


def stdio_config(server_id, script, **overrides):
    """生成默认的本地 full（宿主侧）配置；测试只按需覆盖。"""
    config = {
        "id": server_id,
        "name": "假 MCP",
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(script)],
        "env": {"FAKE_TOKEN": "env:TLH_TEST_MCP_TOKEN"},
        "profile": "full",
        "enabled": True,
        "workspace_roots": [],
        "timeout": 5.0,
    }
    config.update(overrides)
    return config
