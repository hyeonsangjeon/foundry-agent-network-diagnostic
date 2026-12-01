"""
Shared infrastructure for the diagnostic checks.

Design constraints (see ``docs/PLATFORM_PATTERN.md`` and the repo README):
  * READ-ONLY. Helpers here only *read* — they never create, update, or delete.
  * No third-party dependencies. Standard library only, so the tool runs in
    closed/air-gapped networks.
  * Never crash on missing permissions or tools. Fall back to SKIPPED with a clear,
    actionable message and (where relevant) a manual-input path.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

# --- Status vocabulary -------------------------------------------------------
PASS = "PASS"        # behaved as the healthy baseline expects
WARN = "WARN"        # works but diverges from the recommended/official pattern
FAIL = "FAIL"        # a concrete break was observed
SKIPPED = "SKIPPED"  # could not run (missing perms/tools/inputs) — not a failure
INFO = "INFO"        # neutral context, no pass/fail meaning

ALL_STATUSES = (PASS, WARN, FAIL, SKIPPED, INFO)


# --- Security & validation exceptions ---------------------------------------
class ReadOnlyViolationError(RuntimeError):
    """Raised when a command violates the strict read-only execution allowlist."""


class InputValidationError(ValueError):
    """Raised when an untrusted hostname, CLI argument, port, or KQL literal is invalid."""


# --- Read-only command allowlists -------------------------------------------
_ALLOWED_BINARIES = frozenset({"az", "dig", "nslookup"})

_ALLOWED_AZ_COMMANDS = frozenset({
    ("account", "show"),
    ("cognitiveservices", "account", "connection", "list"),
    ("monitor", "log-analytics", "query"),
    ("network", "vnet", "subnet", "show"),
    ("network", "private-endpoint", "show"),
    ("network", "nsg", "show"),
    ("network", "route-table", "show"),
    ("network", "firewall", "show"),
    ("network", "firewall", "policy", "show"),
    ("network", "firewall", "policy", "rule-collection-group", "show"),
    ("network", "firewall", "policy", "rule-collection-group", "list"),
    ("network", "private-dns", "zone", "list"),
    ("network", "private-dns", "link", "vnet", "list"),
    ("network", "nic", "show-effective-route-table"),
    ("network", "nic", "list-effective-nsg"),
})

_ALLOWED_AZ_FLAGS = frozenset({
    "--name",
    "--resource-group",
    "--ids",
    "--workspace",
    "--analytics-query",
    "--vnet-name",
    "--route-table-name",
    "--nsg-name",
    "--policy-name",
    "--firewall-name",
    "--zone-name",
    "--subscription",
    "-o",
    "--output",
    "-n",
    "-g",
})

_SHORT_AZ_FLAGS = frozenset({"-o", "-n", "-g"})

_RFC1123_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_KQL_LITERAL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}")
_GUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_ARM_RESOURCE_ID_RE = re.compile(
    r"(?i)/subscriptions/[A-Za-z0-9-]+(?:/[A-Za-z0-9._-]+)+"
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


# --- Input validation helpers -----------------------------------------------
def validate_hostname(host: str) -> str:
    """
    Validate a strict RFC 1123 hostname (strips optional trailing dot).

    Rejects empty strings, leading ``-``, quotes, whitespace, ``;``, ``|``,
    control characters, length > 253, and invalid labels.
    """
    if not isinstance(host, str):
        raise InputValidationError("hostname must be a string")
    if not host:
        raise InputValidationError("hostname must not be empty")
    if _has_control_chars(host) or any(ch.isspace() for ch in host):
        raise InputValidationError("hostname must not contain whitespace or control characters")
    if host.startswith("-"):
        raise InputValidationError("hostname must not start with '-'")
    if host.endswith(".."):
        raise InputValidationError("hostname contains empty label")

    cleaned = host[:-1] if host.endswith(".") else host
    if not cleaned or len(cleaned) > 253:
        raise InputValidationError("hostname length must be 1..253 characters")

    labels = cleaned.split(".")
    for label in labels:
        if not _RFC1123_LABEL_RE.fullmatch(label):
            raise InputValidationError(f"invalid hostname label: {label!r}")
    return cleaned


def validate_cli_arg(value: str, *, field_name: str = "argument") -> str:
    """
    Validate a CLI argument value against empty values, control chars,
    leading-``-`` option injection, and leading-``@`` file-expansion injection.
    """
    if not isinstance(value, str):
        raise InputValidationError(f"{field_name} must be a string")
    if not value or not value.strip():
        raise InputValidationError(f"{field_name} must not be empty")
    if _has_control_chars(value):
        raise InputValidationError(f"{field_name} must not contain control characters")
    stripped = value.lstrip()
    if value.startswith("-") or stripped.startswith("-"):
        raise InputValidationError(f"{field_name} must not start with '-' (CLI flag injection guard)")
    if value.startswith("@") or stripped.startswith("@"):
        raise InputValidationError(f"{field_name} must not start with '@' (Azure CLI @file expansion guard)")
    return value


def validate_azure_resource_id(resource_id: str) -> str:
    """Validate an Azure ARM resource ID (``/subscriptions/...``)."""
    if not isinstance(resource_id, str):
        raise InputValidationError("Azure resource ID must be a string")
    if not resource_id:
        raise InputValidationError("Azure resource ID must not be empty")
    if _has_control_chars(resource_id) or any(ch.isspace() for ch in resource_id):
        raise InputValidationError("Azure resource ID must not contain whitespace or control characters")
    if resource_id.startswith("-"):
        raise InputValidationError("Azure resource ID must not start with '-'")
    if resource_id.startswith("@"):
        raise InputValidationError("Azure resource ID must not start with '@'")
    if not _ARM_RESOURCE_ID_RE.fullmatch(resource_id):
        raise InputValidationError(
            "Azure resource ID must match '/subscriptions/<sub-id>/...' with safe characters only"
        )
    if ".." in resource_id.split("/"):
        raise InputValidationError("Azure resource ID must not contain '..' path segments")
    return resource_id


def validate_workspace_id(workspace_id: str) -> str:
    """Validate a Log Analytics workspace identifier (GUID or Azure resource ID)."""
    if not isinstance(workspace_id, str):
        raise InputValidationError("workspace_id must be a string")
    if not workspace_id:
        raise InputValidationError("workspace_id must not be empty")
    if _has_control_chars(workspace_id) or any(ch.isspace() for ch in workspace_id):
        raise InputValidationError("workspace_id must not contain whitespace or control characters")
    if workspace_id.startswith("-"):
        raise InputValidationError("workspace_id must not start with '-'")
    if workspace_id.startswith("@"):
        raise InputValidationError("workspace_id must not start with '@'")
    if _GUID_RE.fullmatch(workspace_id):
        return workspace_id
    try:
        return validate_azure_resource_id(workspace_id)
    except InputValidationError as exc:
        raise InputValidationError(
            "workspace_id must be a valid GUID or Azure resource ID"
        ) from exc


def validate_port(port: Any) -> int:
    """Validate a TCP/UDP port integer in range 1..65535 (rejects booleans)."""
    if isinstance(port, bool):
        raise InputValidationError("port must be an integer, not a boolean")
    if isinstance(port, int):
        val = port
    elif isinstance(port, str) and port.isdigit():
        val = int(port)
    else:
        raise InputValidationError(f"invalid port: {port!r}")
    if not (1 <= val <= 65535):
        raise InputValidationError(f"port must be in 1..65535, got {val}")
    return val


def sanitize_kql_literal(value: str, *, field_name: str = "value") -> str:
    """
    Validate a safe KQL string literal against ``^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$``.

    Rejects leading ``-``, quotes, ``;``, ``|``, ``\\``, whitespace, and control chars.
    """
    if not isinstance(value, str):
        raise InputValidationError(f"{field_name} must be a string")
    if not _KQL_LITERAL_RE.fullmatch(value):
        raise InputValidationError(
            f"{field_name} contains disallowed characters for KQL query literal"
        )
    return value


def parse_endpoint_target(
    raw: str,
    default_port: int = 443,
    default_path: str = "/mcp",
) -> tuple[str, int, str]:
    """
    Parse ``host``, ``host:port``, ``host:port/path``, or ``https://host:port/path``
    into ``(hostname, port, path)``.

    Validates hostname via ``validate_hostname`` and port via ``validate_port``,
    strips any ``http://`` or ``https://`` scheme, and rejects embedded credentials
    or control characters.
    """
    if not isinstance(raw, str) or not raw:
        raise InputValidationError("endpoint target must be a non-empty string")
    if _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise InputValidationError("endpoint target must not contain whitespace or control characters")

    rest = raw
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
        if scheme.lower() not in ("https", "http"):
            raise InputValidationError(f"unsupported URL scheme: {scheme!r}")
        if not rest:
            raise InputValidationError("endpoint target is missing a hostname")

    if "/" in rest:
        authority, path_tail = rest.split("/", 1)
        path = "/" + path_tail
    else:
        authority = rest
        path = default_path

    if "?" in authority or "#" in authority:
        raise InputValidationError("endpoint authority must not contain query or fragment delimiters")
    if "@" in authority:
        raise InputValidationError("embedded credentials are not permitted in endpoint target")

    if ":" in authority:
        if authority.count(":") > 1:
            raise InputValidationError(f"invalid host:port authority: {authority!r}")
        host_part, port_part = authority.split(":", 1)
        if not port_part:
            raise InputValidationError("endpoint port must not be empty")
        port = validate_port(port_part)
    else:
        host_part = authority
        port = validate_port(default_port)

    host = validate_hostname(host_part)
    if _has_control_chars(path) or any(ch.isspace() for ch in path):
        raise InputValidationError("endpoint path must not contain whitespace or control characters")
    if path and not path.startswith("/"):
        path = "/" + path
    return host, port, path


@dataclass
class CheckResult:
    """Structured, machine-readable result for a single check."""

    id: str
    name: str
    status: str = SKIPPED
    summary: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    remediation: str = ""
    category: str = ""
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "summary": self.summary,
            "evidence": self.evidence,
            "remediation": self.remediation,
            "category": self.category or "general",
            "timestamp": self.timestamp,
        }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Read-only command execution --------------------------------------------
def have_tool(name: str) -> bool:
    """True if an executable is on PATH."""
    return shutil.which(name) is not None


def _validate_dig_args(args: list[str]) -> None:
    idx = 1
    if idx < len(args) and args[idx] == "+short":
        idx += 1
    if idx < len(args) and args[idx] == "--":
        idx += 1
    rest = args[idx:]
    if len(rest) != 1:
        raise ReadOnlyViolationError(
            "dig only permits optional '+short'/'--' and a single validated hostname"
        )
    target = rest[0]
    if target.startswith(("+", "@")):
        raise ReadOnlyViolationError(f"disallowed dig option: {target!r}")
    validate_hostname(target)


def _validate_nslookup_args(args: list[str]) -> None:
    if len(args) != 2:
        raise ReadOnlyViolationError("nslookup only permits a single validated hostname argument")
    if args[1].startswith("-"):
        raise ReadOnlyViolationError(f"disallowed nslookup option: {args[1]!r}")
    validate_hostname(args[1])


def _validate_az_args(args: list[str]) -> None:
    cmd_tokens: list[str] = []
    idx = 1
    while idx < len(args) and not args[idx].startswith("-"):
        tok = args[idx]
        if tok.lstrip().startswith("@") or "=@" in tok:
            raise InputValidationError(
                f"disallowed '@' file-expansion token in az command: {tok!r}"
            )
        cmd_tokens.append(tok)
        idx += 1

    if not cmd_tokens:
        raise ReadOnlyViolationError("az command is missing subcommand tokens")

    cmd_path = tuple(tok.lower() for tok in cmd_tokens)
    if cmd_path not in _ALLOWED_AZ_COMMANDS:
        raise ReadOnlyViolationError(
            f"az command {' '.join(cmd_tokens)!r} is not in the read-only allowlist"
        )

    flag_tokens = args[idx:]
    i = 0
    while i < len(flag_tokens):
        tok = flag_tokens[i]
        if tok.lstrip().startswith("@"):
            raise InputValidationError(
                f"disallowed '@' file-expansion token in az command: {tok!r}"
            )
        if not tok.startswith("-"):
            raise ReadOnlyViolationError(
                f"unexpected positional argument in az command: {tok!r}"
            )

        if tok in _SHORT_AZ_FLAGS:
            if i + 1 >= len(flag_tokens):
                raise InputValidationError(f"missing value for az flag {tok}")
            flag_name = tok
            flag_val = flag_tokens[i + 1]
            step = 2
        elif tok.startswith("--"):
            if "=" in tok:
                flag_name, _, flag_val = tok.partition("=")
                if flag_name not in _ALLOWED_AZ_FLAGS:
                    raise ReadOnlyViolationError(
                        f"az flag {flag_name!r} is not in the allowlist"
                    )
                step = 1
            else:
                if tok not in _ALLOWED_AZ_FLAGS:
                    raise ReadOnlyViolationError(
                        f"az flag {tok!r} is not in the allowlist"
                    )
                if i + 1 >= len(flag_tokens):
                    raise InputValidationError(f"missing value for az flag {tok}")
                flag_name = tok
                flag_val = flag_tokens[i + 1]
                step = 2
        else:
            raise ReadOnlyViolationError(f"az flag {tok!r} is not in the allowlist")

        validate_cli_arg(flag_val, field_name=flag_name)
        if flag_name != "--analytics-query" and "=@" in flag_val:
            raise InputValidationError(
                f"{flag_name} must not contain '=@' (Azure CLI @file expansion guard)"
            )
        if flag_name in ("-o", "--output") and flag_val != "json":
            raise ReadOnlyViolationError(
                f"az {flag_name} must be 'json', got {flag_val!r}"
            )
        i += step


def _validate_readonly_command(args: list[str]) -> None:
    for arg in args:
        if not isinstance(arg, str):
            raise InputValidationError("command arguments must be strings")
        if "\x00" in arg:
            raise InputValidationError("command arguments must not contain NUL bytes")

    binary = args[0]
    if binary not in _ALLOWED_BINARIES:
        raise ReadOnlyViolationError(
            f"binary {binary!r} is not in the read-only allowlist {sorted(_ALLOWED_BINARIES)}"
        )

    if binary == "dig":
        _validate_dig_args(args)
    elif binary == "nslookup":
        _validate_nslookup_args(args)
    elif binary == "az":
        _validate_az_args(args)


def run_cmd(args: list[str], timeout: int = 20) -> dict[str, Any]:
    """
    Run a read-only allowlisted command and capture output.

    Raises ``ReadOnlyViolationError`` or ``InputValidationError`` if ``args``
    violates the read-only allowlist or input-safety guards. For normal runtime
    failures (missing tool, non-zero exit, timeout), returns
    ``{ok, rc, stdout, stderr, error}`` without raising.
    """
    if not args:
        return {"ok": False, "rc": None, "stdout": "", "stderr": "", "error": "empty command"}
    _validate_readonly_command(args)
    if not have_tool(args[0]):
        return {
            "ok": False,
            "rc": None,
            "stdout": "",
            "stderr": "",
            "error": f"'{args[0]}' not found on PATH",
        }
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "ok": proc.returncode == 0,
            "rc": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
            "error": "" if proc.returncode == 0 else (proc.stderr.strip() or f"exit {proc.returncode}"),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": None, "stdout": "", "stderr": "", "error": f"timed out after {timeout}s"}
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "rc": None, "stdout": "", "stderr": "", "error": str(exc)}


def az_json(args: list[str], timeout: int = 40) -> dict[str, Any]:
    """
    Run a read-only ``az <args> -o json`` command and parse the result.

    Propagates ``ReadOnlyViolationError`` / ``InputValidationError`` for unsafe
    or mutating commands. Returns ``{ok, data, error, raw}`` on normal CLI/JSON
    failures so the caller can SKIP cleanly.
    """
    res = run_cmd(["az", *args, "-o", "json"], timeout=timeout)
    if not res["ok"]:
        return {"ok": False, "data": None, "error": res["error"], "raw": res.get("stdout", "")}
    try:
        data = json.loads(res["stdout"]) if res["stdout"] else None
        return {"ok": True, "data": data, "error": "", "raw": res["stdout"]}
    except json.JSONDecodeError as exc:
        return {"ok": False, "data": None, "error": f"could not parse az output: {exc}", "raw": res["stdout"]}


# --- Context passed to every check ------------------------------------------
@dataclass
class CheckContext:
    """Everything a check needs: the validated config, mock flag, and mock data."""

    config: dict[str, Any]
    mock: bool = False
    mock_data: dict[str, Any] = field(default_factory=dict)
    # Evidence from checks that already ran this session, keyed by check id.
    prior: dict[str, Any] = field(default_factory=dict)

    def cfg(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def mock_for(self, check_id: str) -> dict[str, Any]:
        return self.mock_data.get(check_id, {})

    def prior_evidence(self, check_id: str) -> dict[str, Any]:
        return self.prior.get(check_id, {})


# A check is a callable taking a context and returning a CheckResult.
CheckFn = Callable[[CheckContext], CheckResult]
