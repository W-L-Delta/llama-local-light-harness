# -*- coding: utf-8 -*-
"""MCP 子系统的异常类型。

所有可预期失败都用 ``McpError`` 的子类表达，调用方按类型决定拒绝、提示或
转换为工具执行器的错误 dict；不依赖异常文本做安全判断。
"""
from __future__ import annotations

from typing import Any, Mapping


class McpError(RuntimeError):
    """MCP 相关失败基类；``code`` 用于审计摘要和前端错误分类。"""

    code = "mcp_error"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.details = dict(details or {})


class McpConfigError(McpError):
    """配置校验或持久化失败；不猜测、不自动修正。"""

    code = "mcp_config_error"


class McpNotFound(McpError):
    """server 配置不存在。"""

    code = "mcp_not_found"


class McpDisabled(McpError):
    """server 已显式停用；不会拉起进程或发请求。"""

    code = "mcp_disabled"


class McpProfileError(McpError):
    """执行档案无法由平台安全承载，或当前权限不足以调用。"""

    code = "mcp_profile_unavailable"


class McpTransportUnavailable(McpError):
    """传输不受支持或响应形态不支持；必须 fail-closed，不假装成功。"""

    code = "mcp_transport_unavailable"


class McpProtocolError(McpError):
    """对端返回了非法 JSON-RPC、非法工具清单或超限响应。"""

    code = "mcp_protocol_error"


class McpRequestError(McpError):
    """对端返回了 JSON-RPC error 对象。"""

    code = "mcp_request_error"

    def __init__(self, message: str, *, rpc_code: Any = None, rpc_message: str = ""):
        super().__init__(message, details={"rpc_code": rpc_code,
                                           "rpc_message": rpc_message})
        self.rpc_code = rpc_code
        self.rpc_message = rpc_message


class McpTimeoutError(McpError):
    """单次请求超过配置时限；进程树已尽力终止，不自动重试。"""

    code = "mcp_timeout"


class McpCancelled(McpError):
    """调用方取消；进程树已尽力终止，不自动重试。"""

    code = "mcp_cancelled"


class McpConcurrencyError(McpError):
    """同一 server 的并发槽位在等待时限内没有空出。"""

    code = "mcp_busy"


class McpProcessError(McpError):
    """进程启动、通信或退出异常。"""

    code = "mcp_process_error"


class McpNetworkError(McpError):
    """HTTP 连接、DNS 或响应读取失败。"""

    code = "mcp_network_error"


class McpVersionError(McpError):
    """server 自报版本与配置里的 pinned 版本不一致。"""

    code = "mcp_version_mismatch"


class McpToolNotListed(McpError):
    """工具不在已发现的缓存清单里；需要操作者先重新发现工具。"""

    code = "mcp_tool_not_listed"


class McpPermissionError(McpError):
    """有效权限低于工具所需权限。"""

    code = "mcp_permission_denied"
