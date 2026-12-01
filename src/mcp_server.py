#!/usr/bin/env python3
"""
Read-only MCP (Model Context Protocol) JSON-RPC 2.0 stdio server for
foundry-agent-network-diagnostic.

Exposes 5 strictly read-only, strictly redacted diagnostic tools over stdio:
  1. list_diagnostic_checks
  2. run_network_diagnostic
  3. check_private_mcp_endpoint
  4. check_outbound_egress
  5. diff_template16_topology

Design invariants:
  * Python 3.10+ standard library only (zero third-party dependencies).
  * Strict read-only: every tool declares readOnlyHint=True, destructiveHint=False,
    idempotentHint=True; no write/mutate operations exist.
  * Mandatory redaction: every tool response and error message is scrubbed with
    mask_private=True; no parameter to disable redaction is accepted or exposed.
  * Dual stdio framing: auto-detects newline-delimited JSON-RPC (MCP 2025-03-26 /
    2025-11-25) and Content-Length: N framed JSON-RPC, replying in the matching framing.
  * Pure stdout discipline: only JSON-RPC 2.0 wire frames are written to stdout.

Usage:
  python3 -m src.mcp_server
  python3 src/mcp_server.py
"""

from __future__ import annotations

import copy
import ipaddress
import json
import math
import os
import re
import stat
import sys
from typing import Any, BinaryIO, Callable

# Make 'src' importable whether run as 'python3 src/mcp_server.py' or 'python3 -m src.mcp_server'.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src import diagnose  # noqa: E402
from src.checks import (  # noqa: E402
    check4_topology_diff,
    check7_private_mcp,
    check8_outbound_egress,
)
from src.checks.common import (  # noqa: E402
    INFO,
    PASS,
    WARN,
    CheckContext,
    InputValidationError,
    ReadOnlyViolationError,
    parse_endpoint_target,
    sanitize_kql_literal,
    validate_azure_resource_id,
    validate_cli_arg,
    validate_hostname,
    validate_port,
    validate_workspace_id,
)
from src.checks.mock_data import MOCK_SCENARIO  # noqa: E402
from src.config_loader import ConfigError, load_config, load_raw  # noqa: E402
from src.redaction import redact_report, redact_text, strip_url_scheme  # noqa: E402

SERVER_NAME = "foundry-agent-network-diagnostic"
SERVER_VERSION = diagnose.VERSION
SCHEMA_VERSION = diagnose.SCHEMA_VERSION

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

# JSON-RPC 2.0 standard error codes
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603

_MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MiB safety ceiling
_MAX_HEADER_LINE_LENGTH = 8192
_MAX_HEADER_COUNT = 64
_HEADER_NAME_RE = re.compile(rb"^[A-Za-z0-9-]+$")

_MAX_CONFIG_BYTES = 1_048_576  # 1 MiB safety ceiling
_CONFIG_PATH_ERROR = (
    "config_path must be a readable .json file within the allowed workspace directory"
)

_DISALLOWED_REDACTION_KEYS = frozenset({
    "redact",
    "no_redact",
    "mask_private",
    "disable_redaction",
    "unredacted",
})

_VALID_APIM_MODES = frozenset({"internal", "external", "pe", "unknown"})
_KQL_METACHAR_RE = re.compile(r"['\"`$;|\\]|//|/\*|\*/")
_NO_PROXY_BAD_RE = re.compile(r"['\"`$;|\\@]|//|/\*|\*/")
_DELEGATION_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)+$"
)
_DNS_ZONE_LINK_DIMENSION = "Private DNS zone link to resolver path"
_CONN_CATEGORY_DIMENSION = "Foundry connection category"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_diagnostic_checks",
        "description": (
            "List all registered read-only network diagnostic checks (Checks 1..8) "
            "with their categories, required permissions, and optional configuration keys."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "run_network_diagnostic",
        "description": (
            "Run the read-only Foundry Agent BYO VNet diagnostic suite (all checks or a "
            "selected subset 1..8) and return a strictly redacted v2.0 diagnostic report."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mock": {
                    "type": "boolean",
                    "description": (
                        "Run against built-in mock scenario data without Azure CLI or "
                        "network access (default: false)."
                    ),
                },
                "config_path": {
                    "type": "string",
                    "description": (
                        "Optional path to a local diagnostic config JSON file "
                        "(defaults to 'config.json' in live mode)."
                    ),
                },
                "checks": {
                    "oneOf": [
                        {
                            "type": "array",
                            "items": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 8,
                            },
                            "minItems": 1,
                        },
                        {
                            "type": "string",
                        },
                    ],
                    "description": (
                        "Optional subset of check IDs (1..8) as an integer list "
                        "(e.g. [1, 2, 7, 8]) or comma-separated string (e.g. '1,2,7,8')."
                    ),
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "check_private_mcp_endpoint",
        "description": (
            "Run Check 7 (private MCP server endpoint readiness): checks split-horizon "
            "DNS private-IP leaks, Private Endpoint approval state, passive TLS/SNI "
            "certificate trust, and NSG rules. Strictly read-only and always redacted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mock": {
                    "type": "boolean",
                    "description": "Run with built-in mock scenario data (default: false).",
                },
                "endpoint_host": {
                    "type": "string",
                    "description": "Scheme-free RFC 1123 hostname of the private MCP endpoint.",
                },
                "port": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 65535,
                    "description": "TCP port of the private MCP endpoint (default: 443).",
                },
                "path": {
                    "type": "string",
                    "description": "URL path of the private MCP endpoint (default: '/mcp').",
                },
                "expected_private_ip": {
                    "type": "string",
                    "description": "Expected private RFC1918/ULA IP address for DNS verification.",
                },
                "private_endpoint_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the Private Endpoint.",
                },
                "private_dns_zone": {
                    "type": "string",
                    "description": "Expected Private DNS zone (e.g. 'privatelink.azure-api.net').",
                },
                "pe_subnet_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the Private Endpoint subnet.",
                },
                "agent_subnet_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the managed agent subnet.",
                },
                "config_path": {
                    "type": "string",
                    "description": "Optional path to a local diagnostic config JSON file.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "check_outbound_egress",
        "description": (
            "Run Check 8 (outbound egress path readiness): audits agent subnet outbound "
            "posture, UDR forced tunneling, Azure Firewall FQDN/TLS rules, NSG outbound "
            "service tags, and explicit proxy NO_PROXY coverage. Read-only and always redacted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mock": {
                    "type": "boolean",
                    "description": "Run with built-in mock scenario data (default: false).",
                },
                "agent_subnet_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the managed agent subnet.",
                },
                "route_table_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the subnet route table.",
                },
                "nsg_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the subnet NSG.",
                },
                "firewall_id": {
                    "type": "string",
                    "description": "Optional Azure ARM resource ID of the egress Azure Firewall.",
                },
                "proxy_host": {
                    "type": "string",
                    "description": (
                        "Optional explicit proxy host or host:port (embedded credentials "
                        "are rejected)."
                    ),
                },
                "no_proxy": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional NO_PROXY bypass entries to audit.",
                },
                "required_fqdns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of required outbound FQDNs.",
                },
                "required_service_tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of required Azure service tags.",
                },
                "config_path": {
                    "type": "string",
                    "description": "Optional path to a local diagnostic config JSON file.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "diff_template16_topology",
        "description": (
            "Run Check 4 offline to diff observed APIM exposure, backend DNS zone, "
            "Foundry connection category, agent subnet delegation, and DNS zone link "
            "against the official Template 16 private-APIM pattern. Always redacted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mock": {
                    "type": "boolean",
                    "description": "Run with built-in mock scenario data (default: false).",
                },
                "apim_mode": {
                    "type": "string",
                    "enum": ["internal", "external", "PE", "unknown"],
                    "description": "Observed APIM exposure mode (internal, external, PE, unknown).",
                },
                "backend_fqdn": {
                    "type": "string",
                    "description": "Observed backend APIM FQDN.",
                },
                "connection_category": {
                    "type": "string",
                    "description": (
                        "Observed Foundry gateway connection category "
                        "(e.g. 'ApiManagement' or 'ModelGateway')."
                    ),
                },
                "agent_subnet_delegation": {
                    "type": "string",
                    "description": (
                        "Observed agent subnet delegation "
                        "(e.g. 'Microsoft.App/environments' or 'none')."
                    ),
                },
                "dns_zone_linked": {
                    "type": "boolean",
                    "description": (
                        "Whether the backend private DNS zone is linked to the resolver "
                        "path used by the managed agent."
                    ),
                },
                "config_path": {
                    "type": "string",
                    "description": "Optional path to a local diagnostic config JSON file.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


def get_tool_definitions() -> list[dict[str, Any]]:
    """Return a fresh copy of the declared MCP tool definitions."""
    return copy.deepcopy(TOOL_DEFINITIONS)


# --- Safe error formatting & redaction helpers -------------------------------
def _safe_error_message(text: str) -> str:
    """Strictly redact and strip URL schemes from any error message sent over MCP."""
    redacted = redact_text(str(text), mask_private=True)
    return strip_url_scheme(redacted)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return text == "" or ("<" in text and ">" in text)


def _check_allowed_args(arguments: dict[str, Any], allowed: frozenset[str]) -> None:
    for key in arguments:
        norm = str(key).strip().lower().replace("-", "_")
        if norm in _DISALLOWED_REDACTION_KEYS:
            raise InputValidationError(
                "redaction is mandatory over MCP and cannot be disabled or configured"
            )
    unknown = sorted(set(arguments.keys()) - allowed)
    if unknown:
        raise InputValidationError(f"unsupported argument(s): {', '.join(unknown)}")


def _validate_optional_bool(
    arguments: dict[str, Any],
    key: str,
    *,
    default: bool | None = None,
) -> bool | None:
    if key not in arguments or arguments[key] is None:
        return default
    val = arguments[key]
    if not isinstance(val, bool):
        raise InputValidationError(f"'{key}' must be a boolean")
    return val


def _allowed_config_roots() -> list[str]:
    roots: list[str] = []
    candidates: list[str] = [os.getcwd(), _REPO_ROOT]
    extra_dirs = os.environ.get("FAND_ALLOWED_CONFIG_DIRS", "")
    if extra_dirs:
        for entry in extra_dirs.split(os.pathsep):
            cleaned = entry.strip()
            if cleaned:
                candidates.append(cleaned)
    for candidate in candidates:
        try:
            real = os.path.realpath(os.path.abspath(candidate))
        except OSError:
            continue
        if real and real not in roots:
            roots.append(real)
    return roots


def _is_within_allowed_roots(resolved_path: str, roots: list[str]) -> bool:
    for base in roots:
        try:
            if os.path.commonpath([base, resolved_path]) == base:
                return True
        except ValueError:
            continue
    return False


def _sanitize_config_error_path(message: str, resolved_path: str) -> str:
    if resolved_path and resolved_path in message:
        return message.replace(resolved_path, "config_path")
    return message


def _validate_config_path_arg(raw: Any, *, require_exists: bool = True) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError("'config_path' must be a string")
    if not raw or not raw.strip():
        raise InputValidationError("'config_path' must not be empty")
    if _has_control_chars(raw):
        raise InputValidationError("'config_path' must not contain NUL or control characters")
    if raw.startswith("-") or raw.lstrip().startswith("-"):
        raise InputValidationError("'config_path' must not start with '-' (flag injection guard)")
    if "://" in raw:
        raise InputValidationError("'config_path' must be a local file path, not a URL")

    try:
        resolved = os.path.realpath(os.path.abspath(raw))
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc

    if not _is_within_allowed_roots(resolved, _allowed_config_roots()):
        raise InputValidationError(_CONFIG_PATH_ERROR)

    if not resolved.lower().endswith(".json"):
        raise InputValidationError(_CONFIG_PATH_ERROR)

    try:
        st = os.stat(resolved)
    except FileNotFoundError as exc:
        if not require_exists:
            return None
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc

    if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_CONFIG_BYTES:
        raise InputValidationError(_CONFIG_PATH_ERROR)

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(resolved, open_flags)
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > _MAX_CONFIG_BYTES:
            raise InputValidationError(_CONFIG_PATH_ERROR)
    except InputValidationError:
        raise
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc
    finally:
        os.close(fd)

    return resolved


def _load_mcp_config(resolved_path: str, *, live_validate: bool = False) -> dict[str, Any]:
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(resolved_path, open_flags)
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > _MAX_CONFIG_BYTES:
            raise InputValidationError(_CONFIG_PATH_ERROR)
    except InputValidationError:
        raise
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc
    finally:
        os.close(fd)

    try:
        if live_validate:
            return load_config(resolved_path, mock=False)
        return load_raw(resolved_path)
    except OSError as exc:
        raise InputValidationError(_CONFIG_PATH_ERROR) from exc
    except ConfigError as exc:
        msg = str(exc)
        if "Config file not found:" in msg:
            raise InputValidationError(_CONFIG_PATH_ERROR) from exc
        raise ConfigError(_sanitize_config_error_path(msg, resolved_path)) from exc


def _validate_checks_arg(raw: Any) -> list[int] | None:
    if raw is None:
        return None
    valid_nums = {num for num, _ in diagnose.CHECKS}
    min_id, max_id = min(valid_nums), max(valid_nums)

    if isinstance(raw, bool):
        raise InputValidationError(
            f"'checks' must be a list of integers ({min_id}..{max_id}) or comma-separated string"
        )

    out: list[int] = []
    seen: set[int] = set()

    if isinstance(raw, str):
        if _has_control_chars(raw):
            raise InputValidationError("'checks' must not contain NUL or control characters")
        stripped = raw.strip()
        if not stripped:
            raise InputValidationError("'checks' must not be empty")
        if stripped.startswith("-"):
            raise InputValidationError("'checks' must not start with '-' (flag injection guard)")
        if _KQL_METACHAR_RE.search(stripped):
            raise InputValidationError("'checks' contains disallowed characters")
        for part in stripped.split(","):
            token = part.strip()
            if not token or not token.isascii() or not token.isdigit():
                raise InputValidationError(
                    f"invalid check ID in 'checks'; valid check IDs are {min_id}..{max_id}"
                )
            num = int(token)
            if num not in valid_nums:
                raise InputValidationError(
                    f"check ID {num} is out of range; valid check IDs are {min_id}..{max_id}"
                )
            if num not in seen:
                out.append(num)
                seen.add(num)
        return out

    if isinstance(raw, list):
        if not raw:
            raise InputValidationError("'checks' list must not be empty")
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, int):
                raise InputValidationError(
                    f"every item in 'checks' list must be an integer ({min_id}..{max_id})"
                )
            if item not in valid_nums:
                raise InputValidationError(
                    f"check ID {item} is out of range; valid check IDs are {min_id}..{max_id}"
                )
            if item not in seen:
                out.append(item)
                seen.add(item)
        return out

    raise InputValidationError(
        f"'checks' must be a list of integers ({min_id}..{max_id}) or comma-separated string"
    )


def _validate_hostname_arg(raw: Any, field_name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError(f"'{field_name}' must be a string")
    if not raw:
        raise InputValidationError(f"'{field_name}' must not be empty")
    if _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            f"'{field_name}' must not contain whitespace or control characters"
        )
    if "@" in raw:
        raise InputValidationError(f"embedded credentials are not permitted in '{field_name}'")
    if raw.startswith("-"):
        raise InputValidationError(f"'{field_name}' must not start with '-' (flag injection guard)")
    if _KQL_METACHAR_RE.search(raw):
        raise InputValidationError(f"'{field_name}' contains disallowed characters")
    return validate_hostname(raw)


def _validate_port_arg(raw: Any, field_name: str = "port") -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise InputValidationError(f"'{field_name}' must be an integer in 1..65535")
    return validate_port(raw)


def _validate_path_arg(raw: Any, field_name: str = "path") -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError(f"'{field_name}' must be a string")
    if not raw or _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            f"'{field_name}' must be a non-empty path without whitespace or control characters"
        )
    if raw.startswith("-"):
        raise InputValidationError(f"'{field_name}' must not start with '-' (flag injection guard)")
    if "@" in raw or "://" in raw:
        raise InputValidationError(
            f"embedded credentials or URL schemes are not permitted in '{field_name}'"
        )
    if _KQL_METACHAR_RE.search(raw):
        raise InputValidationError(f"'{field_name}' contains disallowed characters")
    return raw if raw.startswith("/") else f"/{raw}"


def _validate_ip_arg(raw: Any, field_name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError(f"'{field_name}' must be an IP address string")
    if not raw or _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            f"'{field_name}' must not be empty or contain whitespace/control characters"
        )
    if raw.startswith("-"):
        raise InputValidationError(f"'{field_name}' must not start with '-' (flag injection guard)")
    if "@" in raw or _KQL_METACHAR_RE.search(raw):
        raise InputValidationError(f"'{field_name}' contains disallowed characters")
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError as exc:
        raise InputValidationError(
            f"'{field_name}' must be a valid IPv4 or IPv6 address"
        ) from exc


def _validate_arm_id_arg(raw: Any, field_name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError(f"'{field_name}' must be a string")
    if not raw or _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            f"'{field_name}' must not be empty or contain whitespace/control characters"
        )
    if raw.startswith("-"):
        raise InputValidationError(f"'{field_name}' must not start with '-' (flag injection guard)")
    if "@" in raw:
        raise InputValidationError(f"embedded credentials are not permitted in '{field_name}'")
    if _KQL_METACHAR_RE.search(raw):
        raise InputValidationError(f"'{field_name}' contains disallowed characters")
    return validate_azure_resource_id(raw)


def _validate_proxy_host_arg(raw: Any, field_name: str = "proxy_host") -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError(f"'{field_name}' must be a string")
    if not raw or _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            f"'{field_name}' must not be empty or contain whitespace/control characters"
        )
    if raw.startswith("-"):
        raise InputValidationError(f"'{field_name}' must not start with '-' (flag injection guard)")
    if "@" in raw:
        raise InputValidationError(f"embedded credentials are not permitted in '{field_name}'")

    rest = raw
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
        if scheme.lower() not in ("http", "https"):
            raise InputValidationError(f"unsupported URL scheme in '{field_name}'")
        if not rest:
            raise InputValidationError(f"'{field_name}' is missing a hostname")
    if "/" in rest or "?" in rest or "#" in rest:
        raise InputValidationError(f"'{field_name}' must specify host or host:port only")
    if _KQL_METACHAR_RE.search(rest):
        raise InputValidationError(f"'{field_name}' contains disallowed characters")

    has_port = ":" in rest
    host, port, _ = parse_endpoint_target(raw, default_port=8080, default_path="")
    return f"{host}:{port}" if has_port else host


def _validate_no_proxy_arg(raw: Any, field_name: str = "no_proxy") -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise InputValidationError(f"'{field_name}' must be a list of strings")
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            raise InputValidationError(f"'{field_name}[{idx}]' must be a string")
        if not item or _has_control_chars(item) or any(ch.isspace() for ch in item):
            raise InputValidationError(
                f"'{field_name}[{idx}]' must not be empty or contain whitespace/control characters"
            )
        if item.startswith("-"):
            raise InputValidationError(
                f"'{field_name}[{idx}]' must not start with '-' (flag injection guard)"
            )
        if _NO_PROXY_BAD_RE.search(item):
            raise InputValidationError(f"'{field_name}[{idx}]' contains disallowed characters")
        if item not in out:
            out.append(item)
    return out


def _validate_required_fqdns_arg(
    raw: Any,
    field_name: str = "required_fqdns",
) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise InputValidationError(f"'{field_name}' must be a list of hostnames")
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            raise InputValidationError(f"'{field_name}[{idx}]' must be a string")
        if not item or _has_control_chars(item) or any(ch.isspace() for ch in item):
            raise InputValidationError(
                f"'{field_name}[{idx}]' must not be empty or contain whitespace/control characters"
            )
        if "@" in item:
            raise InputValidationError(
                f"embedded credentials are not permitted in '{field_name}[{idx}]'"
            )
        if item.startswith("-"):
            raise InputValidationError(
                f"'{field_name}[{idx}]' must not start with '-' (flag injection guard)"
            )
        is_wild = item.startswith("*.")
        candidate = item[2:] if is_wild else item
        clean = validate_hostname(candidate)
        fqdn = f"*.{clean}" if is_wild else clean
        if fqdn not in out:
            out.append(fqdn)
    return out


def _validate_required_service_tags_arg(
    raw: Any,
    field_name: str = "required_service_tags",
) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise InputValidationError(f"'{field_name}' must be a list of strings")
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            raise InputValidationError(f"'{field_name}[{idx}]' must be a string")
        if _has_control_chars(item) or any(ch.isspace() for ch in item):
            raise InputValidationError(
                f"'{field_name}[{idx}]' must not contain whitespace or control characters"
            )
        if item.startswith("-"):
            raise InputValidationError(
                f"'{field_name}[{idx}]' must not start with '-' (flag injection guard)"
            )
        clean = sanitize_kql_literal(item, field_name=f"{field_name}[{idx}]")
        if clean not in out:
            out.append(clean)
    return out


def _validate_apim_mode_arg(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError("'apim_mode' must be a string")
    if _has_control_chars(raw) or raw.startswith("-"):
        raise InputValidationError("'apim_mode' must be one of: internal, external, PE, unknown")
    cleaned = raw.strip()
    if cleaned.lower() not in _VALID_APIM_MODES:
        raise InputValidationError("'apim_mode' must be one of: internal, external, PE, unknown")
    return cleaned


def _validate_connection_category_arg(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError("'connection_category' must be a string")
    if _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            "'connection_category' must not contain whitespace or control characters"
        )
    if raw.startswith("-"):
        raise InputValidationError(
            "'connection_category' must not start with '-' (flag injection guard)"
        )
    return sanitize_kql_literal(raw, field_name="connection_category")


def _validate_delegation_arg(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InputValidationError("'agent_subnet_delegation' must be a string")
    if not raw or _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError(
            "'agent_subnet_delegation' must not be empty or contain whitespace/control characters"
        )
    if raw.startswith("-"):
        raise InputValidationError(
            "'agent_subnet_delegation' must not start with '-' (flag injection guard)"
        )
    if "@" in raw or _KQL_METACHAR_RE.search(raw):
        raise InputValidationError("'agent_subnet_delegation' contains disallowed characters")
    if raw.lower() == "none":
        return "none"
    if not _DELEGATION_RE.fullmatch(raw):
        raise InputValidationError(
            "'agent_subnet_delegation' must be 'none' or a delegation service name "
            "(e.g. 'Microsoft.App/environments')"
        )
    return raw


def _validate_live_config_security(config: dict[str, Any]) -> None:
    """Reject CLI flag injection, KQL injection, and embedded credentials in live configs."""
    for key in (
        "subscription_id",
        "tenant_id",
        "foundry_account",
        "foundry_project",
        "resource_group",
        "region",
    ):
        val = config.get(key)
        if val is not None and not _is_placeholder(val):
            validate_cli_arg(val, field_name=key)
            if "@" in val or _KQL_METACHAR_RE.search(val):
                raise InputValidationError(f"config field '{key}' contains disallowed characters")

    backend_fqdn = config.get("backend_fqdn")
    if backend_fqdn is not None and not _is_placeholder(backend_fqdn):
        _validate_hostname_arg(backend_fqdn, "backend_fqdn")
        sanitize_kql_literal(backend_fqdn.rstrip("."), field_name="backend_fqdn")

    for arm_key in ("agent_subnet_id", "pe_subnet_id", "apim_resource_id"):
        val = config.get(arm_key)
        if val is not None and not _is_placeholder(val):
            _validate_arm_id_arg(val, arm_key)

    for log_key in ("dns_resolver_log", "apim_gateway_log"):
        section = config.get(log_key)
        if isinstance(section, dict):
            ws = section.get("workspace_id")
            if ws is not None and not _is_placeholder(ws):
                validate_workspace_id(ws)


# --- Tool handlers -----------------------------------------------------------
def _wrap_check_envelope(check_dict: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tool": SERVER_NAME,
        "version": SERVER_VERSION,
        "schema_version": SCHEMA_VERSION,
        "read_only": True,
        "redacted": True,
        "check": check_dict,
    }
    return redact_report(payload, mask_private=True)


def _handle_list_diagnostic_checks(arguments: dict[str, Any]) -> dict[str, Any]:
    _check_allowed_args(arguments, frozenset())
    payload: dict[str, Any] = {
        "tool": SERVER_NAME,
        "version": SERVER_VERSION,
        "schema_version": SCHEMA_VERSION,
        "read_only": True,
        "redacted": True,
        "checks": copy.deepcopy(diagnose.CHECK_METADATA),
    }
    return redact_report(payload, mask_private=True)


def _handle_run_network_diagnostic(arguments: dict[str, Any]) -> dict[str, Any]:
    _check_allowed_args(arguments, frozenset({"mock", "config_path", "checks"}))

    mock_flag = bool(_validate_optional_bool(arguments, "mock", default=False))
    parsed_checks = _validate_checks_arg(arguments.get("checks"))
    raw_config_path = arguments.get("config_path")
    require_exists = not (mock_flag and raw_config_path == "config.json")
    config_path = _validate_config_path_arg(raw_config_path, require_exists=require_exists)

    if config_path is not None:
        if mock_flag:
            config = _load_mcp_config(config_path, live_validate=False)
        else:
            config = _load_mcp_config(config_path, live_validate=True)
            _validate_live_config_security(config)
    elif mock_flag:
        config = {}
    else:
        default_config_path = _validate_config_path_arg("config.json", require_exists=True)
        assert default_config_path is not None
        config = _load_mcp_config(default_config_path, live_validate=True)
        _validate_live_config_security(config)

    report = diagnose.run_diagnostic(
        config,
        mock=mock_flag,
        checks=parsed_checks,
        redact=True,
    )
    report["read_only"] = True
    return redact_report(report, mask_private=True)


def _handle_check_private_mcp_endpoint(arguments: dict[str, Any]) -> dict[str, Any]:
    _check_allowed_args(
        arguments,
        frozenset({
            "mock",
            "endpoint_host",
            "port",
            "path",
            "expected_private_ip",
            "private_endpoint_id",
            "private_dns_zone",
            "pe_subnet_id",
            "agent_subnet_id",
            "config_path",
        }),
    )

    # Validate ALL arguments BEFORE loading config or invoking Check 7.
    mock_flag = bool(_validate_optional_bool(arguments, "mock", default=False))
    endpoint_host = _validate_hostname_arg(arguments.get("endpoint_host"), "endpoint_host")
    port = _validate_port_arg(arguments.get("port"), "port")
    path = _validate_path_arg(arguments.get("path"), "path")
    expected_private_ip = _validate_ip_arg(
        arguments.get("expected_private_ip"), "expected_private_ip"
    )
    private_endpoint_id = _validate_arm_id_arg(
        arguments.get("private_endpoint_id"), "private_endpoint_id"
    )
    private_dns_zone = _validate_hostname_arg(
        arguments.get("private_dns_zone"), "private_dns_zone"
    )
    pe_subnet_id = _validate_arm_id_arg(arguments.get("pe_subnet_id"), "pe_subnet_id")
    agent_subnet_id = _validate_arm_id_arg(
        arguments.get("agent_subnet_id"), "agent_subnet_id"
    )
    raw_config_path = arguments.get("config_path")
    require_exists = not (mock_flag and raw_config_path == "config.json")
    config_path = _validate_config_path_arg(raw_config_path, require_exists=require_exists)

    config: dict[str, Any] = (
        _load_mcp_config(config_path, live_validate=False) if config_path is not None else {}
    )
    raw_mcp = config.get("private_mcp")
    mcp_cfg: dict[str, Any] = copy.deepcopy(raw_mcp) if isinstance(raw_mcp, dict) else {}

    if endpoint_host is not None:
        mcp_cfg["endpoint_host"] = endpoint_host
    if port is not None:
        mcp_cfg["port"] = port
    if path is not None:
        mcp_cfg["path"] = path
    if expected_private_ip is not None:
        mcp_cfg["expected_private_ip"] = expected_private_ip
    if private_endpoint_id is not None:
        mcp_cfg["private_endpoint_id"] = private_endpoint_id
    if private_dns_zone is not None:
        mcp_cfg["private_dns_zone"] = private_dns_zone
    if pe_subnet_id is not None:
        mcp_cfg["pe_subnet_id"] = pe_subnet_id
        config["pe_subnet_id"] = pe_subnet_id
    if agent_subnet_id is not None:
        config["agent_subnet_id"] = agent_subnet_id
    if mcp_cfg:
        config["private_mcp"] = mcp_cfg

    mock_data = copy.deepcopy(MOCK_SCENARIO)
    if mock_flag:
        c7_mock = mock_data.setdefault("check7", {})
        if endpoint_host is not None:
            c7_mock["endpoint_host"] = endpoint_host
        if port is not None:
            c7_mock["port"] = port
        if path is not None:
            c7_mock["path"] = path
        if expected_private_ip is not None:
            c7_mock["expected_private_ip"] = expected_private_ip
        if private_dns_zone is not None:
            c7_mock["private_dns_zone"] = private_dns_zone

    ctx = CheckContext(config=config, mock=mock_flag, mock_data=mock_data)
    result = check7_private_mcp.run(ctx)
    if not result.category:
        result.category = check7_private_mcp.CHECK_CATEGORY
    return _wrap_check_envelope(result.to_dict())


def _handle_check_outbound_egress(arguments: dict[str, Any]) -> dict[str, Any]:
    _check_allowed_args(
        arguments,
        frozenset({
            "mock",
            "agent_subnet_id",
            "route_table_id",
            "nsg_id",
            "firewall_id",
            "proxy_host",
            "no_proxy",
            "required_fqdns",
            "required_service_tags",
            "config_path",
        }),
    )

    # Validate ALL arguments BEFORE loading config or invoking Check 8.
    mock_flag = bool(_validate_optional_bool(arguments, "mock", default=False))
    agent_subnet_id = _validate_arm_id_arg(
        arguments.get("agent_subnet_id"), "agent_subnet_id"
    )
    route_table_id = _validate_arm_id_arg(
        arguments.get("route_table_id"), "route_table_id"
    )
    nsg_id = _validate_arm_id_arg(arguments.get("nsg_id"), "nsg_id")
    firewall_id = _validate_arm_id_arg(arguments.get("firewall_id"), "firewall_id")
    proxy_host = _validate_proxy_host_arg(arguments.get("proxy_host"), "proxy_host")
    no_proxy = _validate_no_proxy_arg(arguments.get("no_proxy"), "no_proxy")
    required_fqdns = _validate_required_fqdns_arg(
        arguments.get("required_fqdns"), "required_fqdns"
    )
    required_service_tags = _validate_required_service_tags_arg(
        arguments.get("required_service_tags"), "required_service_tags"
    )
    raw_config_path = arguments.get("config_path")
    require_exists = not (mock_flag and raw_config_path == "config.json")
    config_path = _validate_config_path_arg(raw_config_path, require_exists=require_exists)

    config: dict[str, Any] = (
        _load_mcp_config(config_path, live_validate=False) if config_path is not None else {}
    )
    raw_egress = config.get("egress")
    egress_cfg: dict[str, Any] = (
        copy.deepcopy(raw_egress) if isinstance(raw_egress, dict) else {}
    )

    if agent_subnet_id is not None:
        config["agent_subnet_id"] = agent_subnet_id
    if route_table_id is not None:
        egress_cfg["route_table_id"] = route_table_id
    if nsg_id is not None:
        egress_cfg["nsg_id"] = nsg_id
    if firewall_id is not None:
        egress_cfg["firewall_id"] = firewall_id
    if proxy_host is not None:
        egress_cfg["proxy_host"] = proxy_host
    if no_proxy is not None:
        egress_cfg["no_proxy"] = no_proxy
    if required_fqdns is not None:
        egress_cfg["required_fqdns"] = required_fqdns
    if required_service_tags is not None:
        egress_cfg["required_service_tags"] = required_service_tags
    if egress_cfg:
        config["egress"] = egress_cfg

    mock_data = copy.deepcopy(MOCK_SCENARIO)
    if mock_flag and proxy_host is not None:
        mock_data.setdefault("check8", {})["proxy_host"] = proxy_host

    ctx = CheckContext(config=config, mock=mock_flag, mock_data=mock_data)
    result = check8_outbound_egress.run(ctx)
    if not result.category:
        result.category = check8_outbound_egress.CHECK_CATEGORY
    return _wrap_check_envelope(result.to_dict())


def _recompute_check4_verdict(result: Any) -> None:
    """Recalculate Check 4 status, counts, and summary after offline evidence updates."""
    rows = result.evidence.get("rows") or []
    diverges = sum(1 for r in rows if r.get("verdict") == check4_topology_diff.DIVERGE)
    unknowns = sum(1 for r in rows if r.get("verdict") == check4_topology_diff.UNKNOWN)
    result.evidence["diverge_count"] = diverges
    result.evidence["unknown_count"] = unknowns

    if diverges:
        result.status = WARN
        result.summary = (
            f"{diverges} of {len(rows)} dimensions diverge from the official private-APIM "
            f"pattern (Template 16). These divergences explain why the managed resolver path "
            f"can fail before the backend is reached."
        )
        result.remediation = (
            "Align the divergent dimensions with Template 16, or open a support case citing "
            "this diff (see docs/SUPPORT_CASE_GUIDE.md)."
        )
    elif unknowns == len(rows):
        result.status = INFO
        result.summary = (
            "Could not determine topology automatically — fill config / run Checks 3 first."
        )
        result.remediation = ""
    else:
        result.status = PASS
        result.summary = (
            "Configuration aligns with the official Template 16 private-APIM pattern."
        )
        result.remediation = ""


def _handle_diff_template16_topology(arguments: dict[str, Any]) -> dict[str, Any]:
    _check_allowed_args(
        arguments,
        frozenset({
            "mock",
            "apim_mode",
            "backend_fqdn",
            "connection_category",
            "agent_subnet_delegation",
            "dns_zone_linked",
            "config_path",
        }),
    )

    # Validate ALL arguments BEFORE loading config or invoking Check 4.
    mock_flag = bool(_validate_optional_bool(arguments, "mock", default=False))
    apim_mode = _validate_apim_mode_arg(arguments.get("apim_mode"))
    backend_fqdn = _validate_hostname_arg(arguments.get("backend_fqdn"), "backend_fqdn")
    connection_category = _validate_connection_category_arg(
        arguments.get("connection_category")
    )
    agent_subnet_delegation = _validate_delegation_arg(
        arguments.get("agent_subnet_delegation")
    )
    dns_zone_linked = _validate_optional_bool(arguments, "dns_zone_linked", default=None)
    raw_config_path = arguments.get("config_path")
    require_exists = not (mock_flag and raw_config_path == "config.json")
    config_path = _validate_config_path_arg(raw_config_path, require_exists=require_exists)

    config: dict[str, Any] = (
        _load_mcp_config(config_path, live_validate=False) if config_path is not None else {}
    )
    if apim_mode is not None:
        config["apim_mode"] = apim_mode
    elif not mock_flag and config.get("apim_mode") is not None and not _is_placeholder(config.get("apim_mode")):
        config["apim_mode"] = _validate_apim_mode_arg(config.get("apim_mode"))
    if backend_fqdn is not None:
        config["backend_fqdn"] = backend_fqdn
    elif not mock_flag and config.get("backend_fqdn") is not None and not _is_placeholder(config.get("backend_fqdn")):
        config["backend_fqdn"] = _validate_hostname_arg(config.get("backend_fqdn"), "backend_fqdn")

    prior: dict[str, Any] = {}
    if connection_category is not None or agent_subnet_delegation is not None:
        check3_prior: dict[str, Any] = {}
        if connection_category is not None:
            check3_prior["connection_categories"] = [connection_category]
        if agent_subnet_delegation is not None:
            check3_prior["agent_subnet_delegations"] = (
                [] if agent_subnet_delegation.lower() == "none" else [agent_subnet_delegation]
            )
        prior["check3"] = check3_prior

    ctx = CheckContext(
        config=config,
        mock=mock_flag,
        mock_data=copy.deepcopy(MOCK_SCENARIO),
        prior=prior,
    )
    result = check4_topology_diff.run(ctx)
    result.category = "topology"

    updated = False
    if connection_category is not None and not mock_flag:
        for row in result.evidence.get("rows") or []:
            if (
                row.get("dimension") == _CONN_CATEGORY_DIMENSION
                and row.get("verdict") == check4_topology_diff.UNKNOWN
            ):
                row["observed"] = connection_category
                row["verdict"] = check4_topology_diff.DIVERGE
                updated = True

    if dns_zone_linked is not None:
        result.evidence["dns_zone_linked"] = dns_zone_linked
        for row in result.evidence.get("rows") or []:
            if row.get("dimension") == _DNS_ZONE_LINK_DIMENSION:
                if dns_zone_linked:
                    row["observed"] = (
                        "Linked to the VNet/resolver path the managed agent uses "
                        "(caller-reported)"
                    )
                    row["verdict"] = check4_topology_diff.MATCH
                else:
                    row["observed"] = (
                        "Not linked to the VNet/resolver path the managed agent uses "
                        "(caller-reported)"
                    )
                    row["verdict"] = check4_topology_diff.DIVERGE
                updated = True

    if updated:
        _recompute_check4_verdict(result)

    return _wrap_check_envelope(result.to_dict())


_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "list_diagnostic_checks": _handle_list_diagnostic_checks,
    "run_network_diagnostic": _handle_run_network_diagnostic,
    "check_private_mcp_endpoint": _handle_check_private_mcp_endpoint,
    "check_outbound_egress": _handle_check_outbound_egress,
    "diff_template16_topology": _handle_diff_template16_topology,
}


# --- JSON-RPC 2.0 dispatch ---------------------------------------------------
def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {
            "code": code,
            "message": _safe_error_message(message),
        },
    }


def _is_valid_jsonrpc_id(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (str, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _handle_single_request(req: Any) -> dict[str, Any] | None:
    if not isinstance(req, dict):
        return _jsonrpc_error(None, ERR_INVALID_REQUEST, "Invalid Request: expected JSON object")

    if req.get("jsonrpc") != "2.0":
        return _jsonrpc_error(
            None,
            ERR_INVALID_REQUEST,
            "Invalid Request: jsonrpc version must be '2.0'",
        )

    has_id = "id" in req
    req_id = req.get("id")
    if has_id and not _is_valid_jsonrpc_id(req_id):
        return _jsonrpc_error(
            None,
            ERR_INVALID_REQUEST,
            "Invalid Request: 'id' must be a string, number, or null",
        )

    method = req.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(
            req_id if has_id else None,
            ERR_INVALID_REQUEST,
            "Invalid Request: missing or non-string 'method'",
        )

    # Notifications (no id, or notifications/* without id) never produce a response.
    if not has_id:
        return None
    if method.startswith("notifications/") and req_id is None:
        return None

    params = req.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, "Invalid params: expected JSON object")

    if method == "initialize":
        client_version = params.get("protocolVersion")
        negotiated = (
            client_version
            if isinstance(client_version, str) and client_version in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {
                        "listChanged": False,
                    },
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": get_tool_definitions()})

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _jsonrpc_error(
                req_id,
                ERR_INVALID_PARAMS,
                "Invalid params: missing or invalid tool 'name'",
            )
        if _has_control_chars(tool_name):
            return _jsonrpc_error(
                req_id,
                ERR_INVALID_PARAMS,
                "Invalid params: tool 'name' must not contain control characters",
            )

        raw_args = params.get("arguments")
        if raw_args is None:
            tool_args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            tool_args = raw_args
        else:
            return _jsonrpc_error(
                req_id,
                ERR_INVALID_PARAMS,
                "Invalid params: 'arguments' must be a JSON object",
            )

        handler = _TOOL_HANDLERS.get(tool_name)
        if handler is None:
            return _jsonrpc_error(
                req_id,
                ERR_INVALID_PARAMS,
                f"Unknown tool: {tool_name}",
            )

        try:
            payload = handler(tool_args)
        except (
            InputValidationError,
            ConfigError,
            ReadOnlyViolationError,
            ValueError,
            TypeError,
        ) as exc:
            err_body = {"error": _safe_error_message(str(exc))}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(err_body, ensure_ascii=False),
                        }
                    ],
                    "isError": True,
                },
            )
        except Exception as exc:  # pragma: no cover - defensive server guard
            err_body = {"error": _safe_error_message(f"tool execution failed: {exc}")}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(err_body, ensure_ascii=False),
                        }
                    ],
                    "isError": True,
                },
            )

        return _jsonrpc_result(
            req_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, indent=2, ensure_ascii=False),
                    }
                ],
                "structuredContent": payload,
                "isError": False,
            },
        )

    return _jsonrpc_error(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")


def handle_request(payload: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Process a decoded JSON-RPC 2.0 request object (or batch) and return the reply."""
    if isinstance(payload, list):
        if not payload:
            return _jsonrpc_error(None, ERR_INVALID_REQUEST, "Invalid Request: empty batch")
        responses = []
        for item in payload:
            resp = _handle_single_request(item)
            if resp is not None:
                responses.append(resp)
        return responses if responses else None
    return _handle_single_request(payload)


# --- Dual-framing stdio transport --------------------------------------------
def _read_exact(stream: BinaryIO, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_bounded_line(stream: BinaryIO, limit: int = _MAX_CONTENT_LENGTH) -> tuple[bytes, bool]:
    """Read one line bounded to ``limit + 1`` bytes; return ``(line, exceeded)``."""
    line = stream.readline(limit + 1)
    if not line:
        return b"", False
    if len(line) > limit and not line.endswith(b"\n"):
        return line, True
    if len(line.rstrip(b"\r\n")) > limit:
        return line, True
    return line, False


def _read_message(
    stream: BinaryIO,
    locked_framing: str | None = None,
) -> tuple[str | None, str | None, str | None, bool]:
    """
    Read one framed JSON-RPC message from ``stream``.

    Returns ``(raw_json_text, framing, error_message, is_fatal)``:
      * On clean EOF: ``(None, None, None, False)``
      * On unrecoverable transport framing error: ``(None, framing, error_message, True)``
      * On recoverable payload decoding error: ``(None, framing, error_message, False)``
      * On success: ``(raw_json_text, framing, None, False)`` where framing is
        ``"newline"`` or ``"content-length"``.

    Once ``locked_framing`` is set, the session never switches or falls back to
    the other framing mode.
    """
    while True:
        first_line, exceeded = _read_bounded_line(stream, _MAX_CONTENT_LENGTH)
        if not first_line:
            return None, None, None, False
        if exceeded:
            prefix = first_line[:32].lstrip().lower()
            detected = (
                locked_framing
                if locked_framing is not None
                else (
                    "content-length"
                    if prefix.startswith((b"content-length:", b"content-type:"))
                    else "newline"
                )
            )
            return None, detected, "line exceeds maximum permitted length", True
        stripped = first_line.strip()
        if not stripped:
            continue
        break

    if locked_framing is not None:
        framing = locked_framing
    else:
        lowered = stripped.lower()
        if lowered.startswith(b"content-length:") or lowered.startswith(b"content-type:"):
            framing = "content-length"
        else:
            framing = "newline"

    if framing == "content-length":
        headers: dict[str, str] = {}
        line = first_line
        header_count = 0
        while True:
            if len(line) > _MAX_HEADER_LINE_LENGTH:
                return None, "content-length", "header line exceeds maximum permitted length", True
            clean_line = line.rstrip(b"\r\n")
            if not clean_line:
                break
            header_count += 1
            if header_count > _MAX_HEADER_COUNT:
                return None, "content-length", "too many header lines", True
            if b":" not in clean_line:
                return None, "content-length", "malformed header line", True
            key_b, val_b = clean_line.split(b":", 1)
            key_stripped = key_b.strip()
            if not _HEADER_NAME_RE.fullmatch(key_stripped):
                return None, "content-length", "malformed header name", True
            key = key_stripped.decode("ascii").lower()
            val = val_b.decode("ascii", errors="replace").strip()
            if key == "content-length" and "content-length" in headers:
                return None, "content-length", "duplicate Content-Length header", True
            headers[key] = val

            line, line_exceeded = _read_bounded_line(stream, _MAX_CONTENT_LENGTH)
            if not line:
                return None, "content-length", "unexpected EOF in headers", True
            if line_exceeded:
                return None, "content-length", "header line exceeds maximum permitted length", True

        raw_len = headers.get("content-length")
        if raw_len is None or not raw_len.isascii() or not raw_len.isdigit():
            return None, "content-length", "invalid or missing Content-Length header", True
        content_length = int(raw_len)
        if content_length < 0 or content_length > _MAX_CONTENT_LENGTH:
            return None, "content-length", "Content-Length out of permitted range", True

        body = _read_exact(stream, content_length)
        if len(body) < content_length:
            return (
                None,
                "content-length",
                "unexpected EOF before Content-Length bytes received",
                True,
            )
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            return None, "content-length", f"invalid UTF-8 payload: {exc}", False
        return text, "content-length", None, False

    try:
        text = stripped.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, "newline", f"invalid UTF-8 line: {exc}", False
    return text, "newline", None, False


def _write_message(stream: BinaryIO, response: Any, framing: str) -> None:
    encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve(
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    """Run the JSON-RPC 2.0 MCP stdio loop until EOF, exiting cleanly with 0."""
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer
    session_framing: str | None = None

    try:
        while True:
            raw_text, framing, framing_err, is_fatal = _read_message(
                in_stream,
                locked_framing=session_framing,
            )
            if framing is None:
                return 0
            if session_framing is None:
                session_framing = framing
            if framing_err is not None:
                _write_message(
                    out_stream,
                    _jsonrpc_error(None, ERR_PARSE, f"Parse error: {framing_err}"),
                    session_framing,
                )
                if is_fatal:
                    return 0
                continue

            assert raw_text is not None
            try:
                decoded = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                _write_message(
                    out_stream,
                    _jsonrpc_error(None, ERR_PARSE, f"Parse error: {exc.msg}"),
                    session_framing,
                )
                continue

            reply = handle_request(decoded)
            if reply is not None:
                _write_message(out_stream, reply, session_framing)
    except (BrokenPipeError, KeyboardInterrupt):
        return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
