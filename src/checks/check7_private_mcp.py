"""
Check 7 — Private MCP server endpoint readiness.

Validates that a private Model Context Protocol (MCP) server endpoint used by an
Azure AI Foundry Agent is cleanly reachable over private networking and satisfies
the Foundry managed Data Proxy's strict requirements:

  1. DNS & Split-Horizon Private-IP Leak Check:
     Verifies the endpoint FQDN resolves exclusively to RFC1918/ULA private IPs
     (catching split-horizon leaks to public ingress IPs that fail with 403 /
     public-network-access-disabled) and optionally matches ``expected_private_ip``.
  2. Private Endpoint ARM State (optional read-only):
     Reads the Private Endpoint resource via ``az network private-endpoint show``
     and checks that connection state is ``Approved``.
  3. Passive TCP + TLS + SNI + Certificate Trust Inspection:
     Opens a passive TCP connection and performs a verified TLS handshake with
     SNI (real certificate trust and hostname verification enabled), checks TLS
     protocol version (>= TLSv1.2) and remaining certificate validity.
  4. NSG Port Inspection (optional read-only):
     Inspects NSGs attached to ``pe_subnet_id`` and/or ``agent_subnet_id`` for
     explicit ``Deny`` security rules blocking TCP traffic on the MCP port.

READ-ONLY: performs DNS lookup, passive TCP/TLS handshake (no application payload),
and read-only ``az ... show`` commands only.
"""

from __future__ import annotations

import copy
import ipaddress
import re
import socket
import ssl
from datetime import datetime, timezone
from typing import Any

from .common import (
    FAIL,
    PASS,
    SKIPPED,
    WARN,
    CheckContext,
    CheckResult,
    InputValidationError,
    az_json,
    parse_endpoint_target,
    validate_azure_resource_id,
    validate_cli_arg,
    validate_hostname,
    validate_port,
)
from src.redaction import strip_url_scheme

CHECK_ID = "check7"
CHECK_NAME = "Private MCP server endpoint readiness"
CHECK_CATEGORY = "private_mcp"

DEFAULT_PORT = 443
DEFAULT_PATH = "/mcp"
TCP_TIMEOUT_SECONDS = 10
CERT_EXPIRY_WARN_DAYS = 30

# --- Verdict vocabulary ------------------------------------------------------
VERDICT_OK = "ok"
VERDICT_PUBLIC_IP_LEAK = "public_ip_leak"
VERDICT_DNS_FAILED = "dns_resolution_failed"
VERDICT_PRIVATE_DNS_MISMATCH = "private_dns_mismatch"
VERDICT_PE_NOT_APPROVED = "pe_not_approved"
VERDICT_TLS_UNTRUSTED = "tls_untrusted_or_mismatch"
VERDICT_CERT_EXPIRING_SOON = "cert_expiring_soon"
VERDICT_TCP_UNREACHABLE = "tcp_unreachable"
VERDICT_NSG_BLOCKED = "nsg_blocked"
VERDICT_INVALID_CONFIG = "invalid_config"

_FAIL_VERDICTS = frozenset({
    VERDICT_PUBLIC_IP_LEAK,
    VERDICT_DNS_FAILED,
    VERDICT_PE_NOT_APPROVED,
    VERDICT_TLS_UNTRUSTED,
    VERDICT_NSG_BLOCKED,
    VERDICT_TCP_UNREACHABLE,
    VERDICT_INVALID_CONFIG,
})
_WARN_VERDICTS = frozenset({
    VERDICT_PRIVATE_DNS_MISMATCH,
    VERDICT_CERT_EXPIRING_SOON,
})

_WEAK_TLS_VERSIONS = frozenset({"SSLv2", "SSLv3", "TLSv1", "TLSv1.0", "TLSv1.1"})
_RFC1918_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_IPV6_ULA_NETWORK = ipaddress.IPv6Network("fc00::/7")
_IP_PLACEHOLDER_RE = re.compile(r"^(?:\d{1,3}|[xX])(?:\.(?:\d{1,3}|[xX])){3}$")
_SCRIPT_TAG_RE = re.compile(r"(?i)<\s*script")

DEFAULT_MOCK_CHECK7: dict[str, Any] = {
    "endpoint_host": "mcp-tools.privatelink.azure-api.net",
    "port": 443,
    "path": "/mcp",
    "expected_private_ip": "10.20.30.50",
    "resolved_ips": ["20.42.100.15"],
    "is_private_ip": False,
    "private_endpoint_state": "Approved",
    "private_dns_zone": "privatelink.azure-api.net",
    "tcp_ok": True,
    "tls_version": "TLSv1.3",
    "cert_verified": True,
    "cert_san_match": True,
    "cert_days_remaining": 142,
    "tls_error_category": None,
    "nsg_blocking_rules": [],
    "verdict": VERDICT_PUBLIC_IP_LEAK,
}

_SKIP_CONFIG_REMEDIATION = (
    "Add an optional 'private_mcp' block to config.json using scheme-free host targets, "
    "for example: endpoint_host='mcp-tools.privatelink.azure-api.net', port=443, "
    "path='/mcp', expected_private_ip='10.20.30.50', private_endpoint_id='/subscriptions/...', "
    "private_dns_zone='privatelink.azure-api.net' (or an 'endpoints' list with entries such as "
    "'mcp-tools.privatelink.azure-api.net:443/mcp')."
)


def _safe_text(value: Any) -> str:
    """Ensure diagnostic strings never contain URL schemes or active script tags."""
    text = strip_url_scheme(str(value))
    return _SCRIPT_TAG_RE.sub("[filtered-tag]", text)


def _has_control_or_space(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in value)


def _is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    if not text:
        return True
    if "<" in text and ">" in text:
        if _SCRIPT_TAG_RE.search(text) or any(ch in text for ch in ";|@`'\""):
            return False
        return True
    return False


def _is_ip_placeholder(value: Any) -> bool:
    if _is_placeholder(value):
        return True
    text = str(value).strip()
    return ("x" in text.lower()) and bool(_IP_PLACEHOLDER_RE.fullmatch(text))


def _is_private_ip(ip_str: str) -> bool:
    """Return True only for RFC1918 IPv4 or ULA IPv6 private addresses."""
    try:
        addr = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return False
    if not addr.is_private:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in _RFC1918_NETWORKS)
    return addr in _IPV6_ULA_NETWORK


def _validate_path(raw_path: Any, *, field_name: str = "path") -> str:
    if raw_path is None:
        return DEFAULT_PATH
    if not isinstance(raw_path, str):
        raise InputValidationError(f"{field_name} must be a string")
    if _has_control_or_space(raw_path):
        raise InputValidationError(f"{field_name} must not contain whitespace or control characters")
    if not raw_path:
        return DEFAULT_PATH
    return raw_path if raw_path.startswith("/") else f"/{raw_path}"


def _validate_host_field(raw_host: Any, *, field_name: str) -> str:
    if not isinstance(raw_host, str):
        raise InputValidationError(f"{field_name} must be a string")
    if "@" in raw_host:
        raise InputValidationError(f"embedded credentials are not permitted in {field_name}")
    validate_cli_arg(raw_host, field_name=field_name)
    return validate_hostname(raw_host)


def _validate_optional_ip(raw_ip: Any, *, field_name: str) -> str | None:
    if raw_ip is None or _is_ip_placeholder(raw_ip):
        return None
    if not isinstance(raw_ip, str):
        raise InputValidationError(f"{field_name} must be an IP address string")
    cleaned = raw_ip.strip()
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError as exc:
        raise InputValidationError(f"{field_name} is not a valid IP address") from exc


def _validate_optional_arm_id(raw_id: Any, *, field_name: str) -> str | None:
    if raw_id is None or _is_placeholder(raw_id):
        return None
    if not isinstance(raw_id, str):
        raise InputValidationError(f"{field_name} must be a string")
    validate_cli_arg(raw_id, field_name=field_name)
    return validate_azure_resource_id(raw_id)


def _validate_optional_zone(raw_zone: Any, *, field_name: str) -> str | None:
    if raw_zone is None or _is_placeholder(raw_zone):
        return None
    return _validate_host_field(raw_zone, field_name=field_name)


def _format_target(host: str, port: int, path: str) -> str:
    clean_host = strip_url_scheme(str(host))
    clean_path = path if not path or path.startswith("/") else f"/{path}"
    return f"{clean_host}:{port}{clean_path}"


def _parse_single_target(
    entry: dict[str, Any],
    *,
    default_port: int,
    default_path: str,
    default_pe_subnet_id: str | None,
    default_dns_zone: str | None,
    label: str,
) -> tuple[dict[str, Any] | None, bool]:
    """
    Validate and normalize a single endpoint dict.

    Returns ``(target_dict, was_placeholder)``. Raises ``InputValidationError`` on
    any malformed or unsafe input before network/CLI calls occur.
    """
    raw_host = entry.get("endpoint_host")
    if raw_host is None:
        raw_host = entry.get("host")
    raw_url = entry.get("endpoint_url")
    if raw_url is None:
        raw_url = entry.get("url")

    entry_port = (
        validate_port(entry["port"])
        if entry.get("port") is not None
        else default_port
    )
    entry_path = (
        _validate_path(entry["path"], field_name=f"{label}.path")
        if entry.get("path") is not None
        else default_path
    )

    host_is_present = raw_host is not None and str(raw_host).strip() != ""
    url_is_present = raw_url is not None and str(raw_url).strip() != ""
    host_is_placeholder = host_is_present and _is_placeholder(raw_host)
    url_is_placeholder = url_is_present and _is_placeholder(raw_url)

    # Validate any non-placeholder endpoint_host / endpoint_url before deciding skip.
    parsed_host: str | None = None
    parsed_port = entry_port
    parsed_path = entry_path

    if url_is_present and not url_is_placeholder:
        if not isinstance(raw_url, str):
            raise InputValidationError(f"{label}.endpoint_url must be a string")
        u_host, u_port, u_path = parse_endpoint_target(
            raw_url, default_port=entry_port, default_path=entry_path
        )
        parsed_host = u_host
        parsed_port = u_port
        parsed_path = u_path

    if host_is_present and not host_is_placeholder:
        clean_host = _validate_host_field(raw_host, field_name=f"{label}.endpoint_host")
        parsed_host = clean_host

    expected_ip = _validate_optional_ip(
        entry.get("expected_private_ip"), field_name=f"{label}.expected_private_ip"
    )
    pe_id = _validate_optional_arm_id(
        entry.get("private_endpoint_id"), field_name=f"{label}.private_endpoint_id"
    )
    pe_subnet_id = _validate_optional_arm_id(
        entry.get("pe_subnet_id"), field_name=f"{label}.pe_subnet_id"
    ) or default_pe_subnet_id
    dns_zone = _validate_optional_zone(
        entry.get("private_dns_zone"), field_name=f"{label}.private_dns_zone"
    ) or default_dns_zone

    if parsed_host is None:
        if host_is_placeholder or url_is_placeholder:
            return None, True
        return None, False

    return (
        {
            "endpoint_host": parsed_host,
            "port": parsed_port,
            "path": parsed_path,
            "expected_private_ip": expected_ip,
            "private_endpoint_id": pe_id,
            "pe_subnet_id": pe_subnet_id,
            "private_dns_zone": dns_zone,
        },
        False,
    )


def _parse_mcp_targets(
    ctx: CheckContext, mcp_cfg: dict[str, Any]
) -> tuple[list[dict[str, Any]], bool, str | None]:
    """
    Validate all configured MCP targets up front.

    Returns ``(targets, saw_placeholder, agent_subnet_id)``.
    Raises ``InputValidationError`` immediately on any invalid entry.
    """
    default_port = (
        validate_port(mcp_cfg["port"])
        if mcp_cfg.get("port") is not None
        else DEFAULT_PORT
    )
    default_path = _validate_path(mcp_cfg.get("path"), field_name="private_mcp.path")
    default_pe_subnet_id = _validate_optional_arm_id(
        mcp_cfg.get("pe_subnet_id"), field_name="private_mcp.pe_subnet_id"
    ) or _validate_optional_arm_id(
        ctx.cfg("pe_subnet_id"), field_name="pe_subnet_id"
    )
    agent_subnet_id = _validate_optional_arm_id(
        ctx.cfg("agent_subnet_id"), field_name="agent_subnet_id"
    )
    default_dns_zone = _validate_optional_zone(
        mcp_cfg.get("private_dns_zone"), field_name="private_mcp.private_dns_zone"
    )

    targets: list[dict[str, Any]] = []
    saw_placeholder = False

    if "endpoints" in mcp_cfg and mcp_cfg["endpoints"] is not None:
        raw_endpoints = mcp_cfg["endpoints"]
        if not isinstance(raw_endpoints, list):
            raise InputValidationError("private_mcp.endpoints must be a list")

        for idx, item in enumerate(raw_endpoints):
            label = f"private_mcp.endpoints[{idx}]"
            if isinstance(item, str):
                if _is_placeholder(item):
                    saw_placeholder = True
                    continue
                host, port, path = parse_endpoint_target(
                    item, default_port=default_port, default_path=default_path
                )
                targets.append({
                    "endpoint_host": host,
                    "port": port,
                    "path": path,
                    "expected_private_ip": None,
                    "private_endpoint_id": None,
                    "pe_subnet_id": default_pe_subnet_id,
                    "private_dns_zone": default_dns_zone,
                })
            elif isinstance(item, dict):
                target, was_ph = _parse_single_target(
                    item,
                    default_port=default_port,
                    default_path=default_path,
                    default_pe_subnet_id=default_pe_subnet_id,
                    default_dns_zone=default_dns_zone,
                    label=label,
                )
                if was_ph:
                    saw_placeholder = True
                elif target is not None:
                    targets.append(target)
                else:
                    raise InputValidationError(
                        f"{label} must specify endpoint_host or endpoint_url"
                    )
            else:
                raise InputValidationError(f"{label} must be a string or JSON object")

        # Also validate top-level endpoint_host / endpoint_url if present alongside endpoints.
        if mcp_cfg.get("endpoint_host") is not None or mcp_cfg.get("endpoint_url") is not None:
            single, was_ph = _parse_single_target(
                mcp_cfg,
                default_port=default_port,
                default_path=default_path,
                default_pe_subnet_id=default_pe_subnet_id,
                default_dns_zone=default_dns_zone,
                label="private_mcp",
            )
            if was_ph:
                saw_placeholder = True
            elif single is not None and not targets:
                targets.append(single)

        return targets, saw_placeholder, agent_subnet_id

    single, was_ph = _parse_single_target(
        mcp_cfg,
        default_port=default_port,
        default_path=default_path,
        default_pe_subnet_id=default_pe_subnet_id,
        default_dns_zone=default_dns_zone,
        label="private_mcp",
    )
    if was_ph:
        saw_placeholder = True
    elif single is not None:
        targets.append(single)

    return targets, saw_placeholder, agent_subnet_id


# --- Phase 1: DNS & split-horizon private-IP leak check ----------------------
def _resolve_dns(host: str, port: int) -> dict[str, Any]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, OSError) as exc:
        return {
            "dns_ok": False,
            "resolved_ips": [],
            "public_ips": [],
            "is_private_ip": False,
            "dns_error": _safe_text(exc),
        }

    resolved_ips: list[str] = []
    for entry in infos:
        sockaddr = entry[4]
        ip = sockaddr[0]
        if ip not in resolved_ips:
            resolved_ips.append(ip)

    if not resolved_ips:
        return {
            "dns_ok": False,
            "resolved_ips": [],
            "public_ips": [],
            "is_private_ip": False,
            "dns_error": "no DNS A/AAAA records returned",
        }

    public_ips = [ip for ip in resolved_ips if not _is_private_ip(ip)]
    return {
        "dns_ok": True,
        "resolved_ips": resolved_ips,
        "public_ips": public_ips,
        "is_private_ip": len(public_ips) == 0,
        "dns_error": None,
    }


# --- Phase 2: Private Endpoint ARM state (optional read-only) ----------------
def _check_private_endpoint(pe_id: str | None) -> dict[str, Any]:
    if not pe_id:
        return {
            "private_endpoint_state": None,
            "pe_approved": None,
            "pe_lookup_error": None,
        }

    clean_pe_id = validate_azure_resource_id(pe_id)
    res = az_json(["network", "private-endpoint", "show", "--ids", clean_pe_id])
    if not res["ok"] or not isinstance(res["data"], dict):
        return {
            "private_endpoint_state": "unknown",
            "pe_approved": None,
            "pe_lookup_error": _safe_text(res.get("error") or "empty response"),
        }

    data = res["data"]
    props = data.get("properties") if isinstance(data.get("properties"), dict) else {}
    connections: list[dict[str, Any]] = []
    for key in ("privateLinkServiceConnections", "manualPrivateLinkServiceConnections"):
        items = data.get(key)
        if not isinstance(items, list):
            items = props.get(key)
        if isinstance(items, list):
            connections.extend(c for c in items if isinstance(c, dict))

    states: list[str] = []
    for conn in connections:
        conn_props = conn.get("properties") if isinstance(conn.get("properties"), dict) else {}
        state_obj = conn.get("privateLinkServiceConnectionState")
        if not isinstance(state_obj, dict):
            state_obj = conn_props.get("privateLinkServiceConnectionState")
        if isinstance(state_obj, dict) and state_obj.get("status"):
            states.append(str(state_obj["status"]))

    if not states:
        return {
            "private_endpoint_state": "Unknown",
            "pe_approved": None,
            "pe_lookup_error": "no privateLinkServiceConnections found on Private Endpoint",
        }

    non_approved = [s for s in states if s.lower() != "approved"]
    if non_approved:
        return {
            "private_endpoint_state": non_approved[0],
            "pe_approved": False,
            "pe_lookup_error": None,
        }

    return {
        "private_endpoint_state": "Approved",
        "pe_approved": True,
        "pe_lookup_error": None,
    }


# --- Phase 3: Passive TCP + TLS + SNI + certificate trust inspection ---------
def _classify_ssl_error(exc: BaseException) -> str:
    verify_code = getattr(exc, "verify_code", None)
    verify_msg = str(getattr(exc, "verify_message", "") or "").lower()
    raw_msg = str(exc).lower()
    combined = f"{verify_msg} {raw_msg}"

    if verify_code in (62, 63) or any(
        tok in combined
        for tok in (
            "hostname mismatch",
            "ip address mismatch",
            "doesn't match",
            "does not match",
            "subject alternative name",
            "san mismatch",
        )
    ):
        return "hostname_mismatch"

    if verify_code in (9, 10) or any(
        tok in combined
        for tok in ("certificate has expired", "cert has expired", "expired", "not yet valid")
    ):
        return "expired"

    if verify_code in (18, 19, 20, 21, 27) or any(
        tok in combined
        for tok in (
            "self signed",
            "self-signed",
            "unable to get local issuer",
            "unable to verify the first certificate",
            "unknown ca",
            "untrusted",
            "issuer certificate",
            "certificate verify failed",
        )
    ):
        return "untrusted_ca"

    if isinstance(exc, ssl.SSLCertVerificationError):
        return "untrusted_ca"

    return "tls_handshake_failed"


def _compute_cert_days_remaining(cert: dict[str, Any] | None) -> int | None:
    if not isinstance(cert, dict):
        return None
    not_after = cert.get("notAfter")
    if not isinstance(not_after, str) or not not_after.strip():
        return None
    try:
        expiry_ts = ssl.cert_time_to_seconds(not_after)
    except ValueError:
        return None
    now_ts = datetime.now(timezone.utc).timestamp()
    return int((expiry_ts - now_ts) // 86400)


def _probe_tcp_tls(connect_target: str, host: str, port: int) -> dict[str, Any]:
    out: dict[str, Any] = {
        "tcp_ok": False,
        "tls_version": None,
        "cert_verified": False,
        "cert_san_match": False,
        "cert_days_remaining": None,
        "tls_error_category": None,
        "tls_error": None,
        "tcp_error": None,
    }

    try:
        with socket.create_connection((connect_target, port), timeout=TCP_TIMEOUT_SECONDS) as raw_sock:
            out["tcp_ok"] = True
            ssl_ctx = ssl.create_default_context()
            try:
                with ssl_ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock:
                    tls_version = tls_sock.version()
                    out["tls_version"] = tls_version
                    cert = tls_sock.getpeercert()
                    days_remaining = _compute_cert_days_remaining(cert)
                    out["cert_days_remaining"] = days_remaining
                    out["cert_verified"] = True
                    out["cert_san_match"] = True

                    if days_remaining is not None and days_remaining < 0:
                        out["cert_verified"] = False
                        out["tls_error_category"] = "expired"
                        out["tls_error"] = "peer certificate has expired"
                    elif tls_version in _WEAK_TLS_VERSIONS:
                        out["tls_error_category"] = "tls_handshake_failed"
                        out["tls_error"] = (
                            f"negotiated weak TLS protocol version ({tls_version}); TLSv1.2+ required"
                        )
            except ssl.SSLCertVerificationError as exc:
                category = _classify_ssl_error(exc)
                out["cert_verified"] = False
                out["cert_san_match"] = False
                out["tls_error_category"] = category
                out["tls_error"] = _safe_text(exc)
            except ssl.SSLError as exc:
                category = _classify_ssl_error(exc)
                out["cert_verified"] = False
                out["cert_san_match"] = False
                out["tls_error_category"] = category
                out["tls_error"] = _safe_text(exc)
            except (socket.timeout, TimeoutError, OSError) as exc:
                out["cert_verified"] = False
                out["cert_san_match"] = False
                out["tls_error_category"] = "tls_handshake_failed"
                out["tls_error"] = _safe_text(exc)
    except (socket.timeout, TimeoutError, OSError) as exc:
        out["tcp_ok"] = False
        out["tcp_error"] = _safe_text(exc)

    return out


# --- Phase 4: NSG port inspection (optional read-only) -----------------------
def _port_token_matches(token: str, port: int) -> bool:
    cleaned = token.strip()
    if cleaned == "*":
        return True
    if "-" in cleaned:
        start_s, end_s = cleaned.split("-", 1)
        if start_s.strip().isdigit() and end_s.strip().isdigit():
            return int(start_s.strip()) <= port <= int(end_s.strip())
        return False
    if cleaned.isdigit():
        return int(cleaned) == port
    return False


def _rule_targets_port(props: dict[str, Any], port: int) -> bool:
    tokens: list[str] = []
    single = props.get("destinationPortRange")
    if isinstance(single, str) and single.strip():
        tokens.append(single)
    elif isinstance(single, int) and not isinstance(single, bool):
        tokens.append(str(single))

    multi = props.get("destinationPortRanges")
    if isinstance(multi, list):
        for item in multi:
            if isinstance(item, str) and item.strip():
                tokens.append(item)
            elif isinstance(item, int) and not isinstance(item, bool):
                tokens.append(str(item))
    return any(_port_token_matches(tok, port) for tok in tokens)


def _rule_targets_private_destination(props: dict[str, Any], target_ips: list[str]) -> bool:
    prefixes: list[str] = []
    single = props.get("destinationAddressPrefix")
    if isinstance(single, str) and single.strip():
        prefixes.append(single.strip())
    multi = props.get("destinationAddressPrefixes")
    if isinstance(multi, list):
        for item in multi:
            if isinstance(item, str) and item.strip():
                prefixes.append(item.strip())

    if not prefixes:
        return True

    parsed_targets: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for ip_str in target_ips:
        try:
            parsed_targets.append(ipaddress.ip_address(ip_str.split("%", 1)[0]))
        except ValueError:
            continue

    for prefix in prefixes:
        lowered = prefix.lower()
        if lowered in ("*", "any", "virtualnetwork"):
            return True
        if lowered == "internet":
            continue
        try:
            network = ipaddress.ip_network(prefix, strict=False)
        except ValueError:
            # Azure Service Tags (e.g. AzureActiveDirectory, Storage, AzureMonitor,
            # AzureKeyVault, Sql) represent public IP ranges and never match a
            # Private Endpoint's RFC1918/ULA IP.
            continue
        if parsed_targets:
            if any(
                isinstance(ip_obj, type(network.network_address)) and ip_obj in network
                for ip_obj in parsed_targets
            ):
                return True
        elif network.is_private:
            return True

    return False


def _rule_has_broad_source(props: dict[str, Any]) -> bool:
    single = props.get("sourceAddressPrefix")
    if isinstance(single, str) and single.strip():
        return single.strip().lower() in ("*", "any", "virtualnetwork")
    multi = props.get("sourceAddressPrefixes")
    if isinstance(multi, list) and multi:
        return any(
            isinstance(item, str) and item.strip().lower() in ("*", "any", "virtualnetwork")
            for item in multi
        )
    return True


def _extract_blocking_rules(
    nsg_data: dict[str, Any],
    *,
    port: int,
    subnet_role: str,
    target_ips: list[str],
) -> list[dict[str, Any]]:
    nsg_name = str(nsg_data.get("name") or "unknown-nsg")
    nsg_props = nsg_data.get("properties") if isinstance(nsg_data.get("properties"), dict) else {}
    rules = nsg_data.get("securityRules")
    if not isinstance(rules, list):
        rules = nsg_props.get("securityRules")
    if not isinstance(rules, list):
        return []

    directions_to_eval = (
        ("outbound",) if subnet_role == "agent_subnet"
        else ("inbound",) if subnet_role == "pe_subnet"
        else ("inbound", "outbound")
    )
    by_direction: dict[str, list[tuple[int, dict[str, Any], dict[str, Any]]]] = {
        d: [] for d in directions_to_eval
    }

    for rule in rules:
        if not isinstance(rule, dict):
            continue
        props = rule.get("properties") if isinstance(rule.get("properties"), dict) else rule
        protocol = str(props.get("protocol") or "").strip().lower()
        if protocol not in ("tcp", "*"):
            continue
        direction = str(props.get("direction") or "").strip().lower()
        if direction and direction not in by_direction:
            continue
        if not _rule_targets_port(props, port):
            continue
        if not _rule_targets_private_destination(props, target_ips):
            continue
        raw_priority = props.get("priority", rule.get("priority", 65000))
        if isinstance(raw_priority, int) and not isinstance(raw_priority, bool):
            priority = raw_priority
        elif isinstance(raw_priority, str) and raw_priority.strip().isdigit():
            priority = int(raw_priority.strip())
        else:
            priority = 65000
        if direction:
            by_direction[direction].append((priority, rule, props))
        else:
            for bucket in by_direction.values():
                bucket.append((priority, rule, props))

    blocking: list[dict[str, Any]] = []
    seen_entries: set[tuple[str, int, str]] = set()

    for eval_dir in directions_to_eval:
        relevant = by_direction[eval_dir]
        relevant.sort(key=lambda item: item[0])

        for priority, rule, props in relevant:
            access = str(props.get("access") or "").strip().lower()
            if access == "allow" and _rule_has_broad_source(props):
                break
            if access == "deny":
                rule_name = _safe_text(rule.get("name") or props.get("name") or "unnamed-rule")
                direction_display = str(props.get("direction") or "Any")
                dedup_key = (rule_name, priority, direction_display)
                if dedup_key in seen_entries:
                    continue
                seen_entries.add(dedup_key)

                port_display = props.get("destinationPortRange")
                if not port_display and isinstance(props.get("destinationPortRanges"), list):
                    port_display = ",".join(str(p) for p in props["destinationPortRanges"])
                dest_display = props.get("destinationAddressPrefix")
                if not dest_display and isinstance(props.get("destinationAddressPrefixes"), list):
                    dest_display = ",".join(str(p) for p in props["destinationAddressPrefixes"])
                blocking.append({
                    "nsg_name": _safe_text(nsg_name),
                    "subnet_role": subnet_role,
                    "rule_name": rule_name,
                    "priority": priority,
                    "direction": direction_display,
                    "protocol": str(props.get("protocol") or "*"),
                    "destination_port_range": str(port_display or "*"),
                    "destination_address_prefix": str(dest_display or "*"),
                })

    return blocking


def _check_nsg_rules(
    *,
    pe_subnet_id: str | None,
    agent_subnet_id: str | None,
    port: int,
    target_ips: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    subnets: list[tuple[str, str]] = []
    if pe_subnet_id and agent_subnet_id and pe_subnet_id.lower() == agent_subnet_id.lower():
        subnets.append(("shared_subnet", pe_subnet_id))
    else:
        if pe_subnet_id:
            subnets.append(("pe_subnet", pe_subnet_id))
        if agent_subnet_id:
            subnets.append(("agent_subnet", agent_subnet_id))

    blocking_rules: list[dict[str, Any]] = []
    lookup_errors: list[str] = []

    for subnet_role, subnet_id in subnets:
        clean_subnet_id = validate_azure_resource_id(subnet_id)
        sub_res = az_json(["network", "vnet", "subnet", "show", "--ids", clean_subnet_id])
        if not sub_res["ok"] or not isinstance(sub_res["data"], dict):
            lookup_errors.append(
                f"{subnet_role}: {_safe_text(sub_res.get('error') or 'could not read subnet')}"
            )
            continue

        sub_data = sub_res["data"]
        sub_props = sub_data.get("properties") if isinstance(sub_data.get("properties"), dict) else {}
        nsg_ref = sub_data.get("networkSecurityGroup")
        if not isinstance(nsg_ref, dict):
            nsg_ref = sub_props.get("networkSecurityGroup")
        if not isinstance(nsg_ref, dict) or not nsg_ref.get("id"):
            continue

        try:
            clean_nsg_id = validate_azure_resource_id(str(nsg_ref["id"]))
        except InputValidationError as exc:
            lookup_errors.append(f"{subnet_role}: invalid NSG resource ID ({_safe_text(exc)})")
            continue

        nsg_res = az_json(["network", "nsg", "show", "--ids", clean_nsg_id])
        if not nsg_res["ok"] or not isinstance(nsg_res["data"], dict):
            lookup_errors.append(
                f"{subnet_role}: {_safe_text(nsg_res.get('error') or 'could not read NSG')}"
            )
            continue

        blocking_rules.extend(
            _extract_blocking_rules(
                nsg_res["data"],
                port=port,
                subnet_role=subnet_role,
                target_ips=target_ips,
            )
        )

    return blocking_rules, lookup_errors


# --- Verdict synthesis & status mapping --------------------------------------
def _evaluate_endpoint(target: dict[str, Any], agent_subnet_id: str | None) -> dict[str, Any]:
    host = target["endpoint_host"]
    port = target["port"]
    path = target["path"]
    expected_ip = target.get("expected_private_ip")
    pe_id = target.get("private_endpoint_id")
    pe_subnet_id = target.get("pe_subnet_id")
    dns_zone = target.get("private_dns_zone")

    # Phase 1: DNS & split-horizon private-IP leak check
    dns_info = _resolve_dns(host, port)
    resolved_ips: list[str] = dns_info["resolved_ips"]
    public_ips: list[str] = dns_info["public_ips"]
    is_private_ip: bool = dns_info["is_private_ip"]

    # Phase 2: Optional Private Endpoint ARM state
    pe_info = _check_private_endpoint(pe_id)

    # Phase 3: Passive TCP + TLS + SNI + certificate trust inspection
    if dns_info["dns_ok"] and resolved_ips:
        tls_info = _probe_tcp_tls(resolved_ips[0], host, port)
    else:
        tls_info = {
            "tcp_ok": False,
            "tls_version": None,
            "cert_verified": False,
            "cert_san_match": False,
            "cert_days_remaining": None,
            "tls_error_category": None,
            "tls_error": None,
            "tcp_error": None,
        }

    # Phase 4: Optional NSG port inspection
    nsg_target_ips = [ip for ip in resolved_ips if _is_private_ip(ip)]
    if expected_ip and expected_ip not in nsg_target_ips:
        nsg_target_ips.append(expected_ip)
    nsg_blocking_rules, nsg_errors = _check_nsg_rules(
        pe_subnet_id=pe_subnet_id,
        agent_subnet_id=agent_subnet_id,
        port=port,
        target_ips=nsg_target_ips,
    )

    # Verdict precedence: DNS failure -> public IP leak -> PE not approved ->
    # NSG blocked -> TCP unreachable -> TLS untrusted/mismatch/expired/weak ->
    # private DNS mismatch -> cert expiring soon -> ok
    days_remaining = tls_info["cert_days_remaining"]
    if not dns_info["dns_ok"]:
        verdict = VERDICT_DNS_FAILED
    elif public_ips:
        verdict = VERDICT_PUBLIC_IP_LEAK
    elif pe_info["pe_approved"] is False:
        verdict = VERDICT_PE_NOT_APPROVED
    elif nsg_blocking_rules:
        verdict = VERDICT_NSG_BLOCKED
    elif not tls_info["tcp_ok"]:
        verdict = VERDICT_TCP_UNREACHABLE
    elif not tls_info["cert_verified"] or tls_info["tls_error_category"] is not None:
        verdict = VERDICT_TLS_UNTRUSTED
    elif expected_ip and expected_ip not in resolved_ips:
        verdict = VERDICT_PRIVATE_DNS_MISMATCH
    elif (
        isinstance(days_remaining, (int, float))
        and not isinstance(days_remaining, bool)
        and days_remaining <= CERT_EXPIRY_WARN_DAYS
    ):
        verdict = VERDICT_CERT_EXPIRING_SOON
    else:
        verdict = VERDICT_OK

    evidence: dict[str, Any] = {
        "endpoint_host": host,
        "endpoint_target": _format_target(host, port, path),
        "port": port,
        "path": path,
        "expected_private_ip": expected_ip,
        "resolved_ips": resolved_ips,
        "is_private_ip": is_private_ip,
        "private_endpoint_state": pe_info["private_endpoint_state"],
        "private_dns_zone": dns_zone,
        "tcp_ok": tls_info["tcp_ok"],
        "tls_version": tls_info["tls_version"],
        "cert_verified": tls_info["cert_verified"],
        "cert_san_match": tls_info["cert_san_match"],
        "cert_days_remaining": days_remaining,
        "tls_error_category": tls_info["tls_error_category"],
        "nsg_blocking_rules": nsg_blocking_rules,
        "verdict": verdict,
    }
    if dns_info["dns_error"]:
        evidence["dns_error"] = dns_info["dns_error"]
    if public_ips:
        evidence["public_ips"] = public_ips
    if pe_info["pe_lookup_error"]:
        evidence["pe_lookup_error"] = pe_info["pe_lookup_error"]
    if tls_info["tcp_error"]:
        evidence["tcp_error"] = tls_info["tcp_error"]
    if tls_info["tls_error"]:
        evidence["tls_error"] = tls_info["tls_error"]
    if nsg_errors:
        evidence["nsg_lookup_errors"] = nsg_errors

    return evidence


def _severity_rank(verdict: str, cert_days_remaining: Any) -> int:
    if verdict in _FAIL_VERDICTS:
        return 3
    if verdict in _WARN_VERDICTS:
        return 2
    if (
        verdict == VERDICT_OK
        and isinstance(cert_days_remaining, (int, float))
        and not isinstance(cert_days_remaining, bool)
        and cert_days_remaining <= CERT_EXPIRY_WARN_DAYS
    ):
        return 2
    if verdict == VERDICT_OK:
        return 1
    return 0


def _apply_verdict(result: CheckResult, evidence: dict[str, Any]) -> CheckResult:
    verdict = str(evidence.get("verdict") or "")
    host = strip_url_scheme(str(evidence.get("endpoint_host") or "<mcp-endpoint>"))
    port = evidence.get("port", DEFAULT_PORT)
    path = str(evidence.get("path") or DEFAULT_PATH)
    target = _format_target(host, port, path)
    resolved_ips = evidence.get("resolved_ips") or []
    expected_ip = evidence.get("expected_private_ip")
    dns_zone = evidence.get("private_dns_zone") or "privatelink.<service-zone>"
    pe_state = evidence.get("private_endpoint_state")
    tls_version = evidence.get("tls_version")
    days_remaining = evidence.get("cert_days_remaining")
    tls_err_cat = evidence.get("tls_error_category")
    nsg_rules = evidence.get("nsg_blocking_rules") or []

    result.category = CHECK_CATEGORY
    result.evidence = evidence

    if verdict == VERDICT_PUBLIC_IP_LEAK:
        result.status = FAIL
        result.summary = (
            f"Split-horizon DNS public-IP leak for private MCP endpoint {target}: "
            f"resolved to public IP(s) {', '.join(str(ip) for ip in resolved_ips) or 'unknown'} "
            f"instead of a private RFC1918/ULA address. Foundry Data Proxy will route to public "
            f"ingress and fail with 403 / public-network-access-disabled."
        )
        result.remediation = (
            f"Verify Private DNS zone '{dns_zone}' has an A record mapping {host} to the "
            f"Private Endpoint private IP"
            + (f" ({expected_ip})" if expected_ip else "")
            + ", link the zone to the agent VNet / Azure DNS Private Resolver, and ensure "
            "conditional forwarding does not fall through to public DNS."
        )
        return result

    if verdict == VERDICT_DNS_FAILED:
        result.status = FAIL
        result.summary = (
            f"DNS resolution failed for private MCP endpoint {target}: "
            f"{_safe_text(evidence.get('dns_error') or 'no A/AAAA records returned')}."
        )
        result.remediation = (
            f"Create and link Private DNS zone '{dns_zone}' to the VNet and DNS resolver path "
            f"used by the agent subnet, and confirm an A record exists for {host}."
        )
        return result

    if verdict == VERDICT_PE_NOT_APPROVED:
        result.status = FAIL
        result.summary = (
            f"Private Endpoint for MCP endpoint {target} is not Approved "
            f"(observed state: {pe_state or 'unknown'})."
        )
        result.remediation = (
            "Approve the Private Endpoint connection on the target MCP backend resource "
            "(Networking > Private endpoint connections) so private traffic is permitted."
        )
        return result

    if verdict == VERDICT_NSG_BLOCKED:
        rule_names = ", ".join(
            str(r.get("rule_name", r)) if isinstance(r, dict) else str(r)
            for r in nsg_rules
        ) or "explicit Deny rule"
        result.status = FAIL
        result.summary = (
            f"NSG explicit Deny rule blocks TCP port {port} for private MCP endpoint {target} "
            f"({rule_names})."
        )
        result.remediation = (
            f"Add a higher-priority NSG Allow rule permitting TCP port {port} from the agent "
            f"subnet to the Private Endpoint subnet/IP, or adjust blocking rule(s): {rule_names}."
        )
        return result

    if verdict == VERDICT_TCP_UNREACHABLE:
        result.status = FAIL
        result.summary = (
            f"Cannot establish TCP connection to private MCP endpoint {target} "
            f"(resolved {', '.join(str(ip) for ip in resolved_ips) or 'none'})."
        )
        result.remediation = (
            f"Check UDRs, firewall rules, Private Endpoint network policies, and NSGs along "
            f"the path to TCP port {port}, and verify the MCP server backend is healthy."
        )
        return result

    if verdict == VERDICT_TLS_UNTRUSTED:
        cat_label = tls_err_cat or "tls_verification_failed"
        result.status = FAIL
        result.summary = (
            f"TLS certificate trust or handshake failed for private MCP endpoint {target} "
            f"(category: {cat_label}). Foundry managed Data Proxy rejects untrusted, "
            f"self-signed, expired, or SAN-mismatched certificates on private MCP servers."
        )
        result.remediation = (
            f"Install a valid TLS 1.2+ certificate issued by a publicly trusted CA whose "
            f"Subject Alternative Name (SAN) covers {host} and has not expired."
        )
        return result

    if verdict == VERDICT_PRIVATE_DNS_MISMATCH:
        result.status = WARN
        result.summary = (
            f"Private MCP endpoint {target} resolved to private IP(s) "
            f"{', '.join(str(ip) for ip in resolved_ips)}, which does not include "
            f"expected_private_ip ({expected_ip})."
        )
        result.remediation = (
            f"Reconcile the A record for {host} in Private DNS zone '{dns_zone}' against the "
            f"Private Endpoint NIC IP address and update expected_private_ip if the PE was recreated."
        )
        return result

    if verdict == VERDICT_CERT_EXPIRING_SOON or (
        verdict == VERDICT_OK
        and isinstance(days_remaining, (int, float))
        and not isinstance(days_remaining, bool)
        and days_remaining <= CERT_EXPIRY_WARN_DAYS
    ):
        result.status = WARN
        result.summary = (
            f"Private MCP endpoint {target} is privately reachable over {tls_version or 'TLS'}, "
            f"but the TLS certificate expires in {days_remaining} day(s) "
            f"(threshold <= {CERT_EXPIRY_WARN_DAYS} days)."
        )
        result.remediation = (
            f"Rotate the TLS certificate on {host} before expiry to avoid Foundry Data Proxy "
            "handshake failures."
        )
        return result

    if verdict == VERDICT_OK:
        result.status = PASS
        ip_text = ", ".join(str(ip) for ip in resolved_ips) or "private IP"
        days_note = f", cert valid ({days_remaining}d remaining)" if days_remaining is not None else ""
        pe_note = f", PE {pe_state}" if pe_state else ""
        result.summary = (
            f"Private MCP endpoint {target} resolved privately ({ip_text}), "
            f"TCP+TLS verified ({tls_version or 'TLSv1.2+'}{days_note}){pe_note}, "
            f"and no blocking NSG rules detected."
        )
        return result

    result.status = SKIPPED
    result.summary = f"Private MCP endpoint verdict undetermined for {target}."
    return result


def run(ctx: CheckContext) -> CheckResult:
    result = CheckResult(id=CHECK_ID, name=CHECK_NAME, category=CHECK_CATEGORY)

    if ctx.mock:
        merged = copy.deepcopy(DEFAULT_MOCK_CHECK7)
        override = ctx.mock_for(CHECK_ID)
        if isinstance(override, dict):
            merged.update(override)
        # Guarantee scheme-free host/strings in mock output.
        if isinstance(merged.get("endpoint_host"), str):
            merged["endpoint_host"] = strip_url_scheme(merged["endpoint_host"])
        merged.setdefault(
            "endpoint_target",
            _format_target(
                str(merged.get("endpoint_host") or ""),
                int(merged.get("port", DEFAULT_PORT)),
                str(merged.get("path") or DEFAULT_PATH),
            ),
        )
        return _apply_verdict(result, merged)

    mcp_cfg = ctx.cfg("private_mcp")
    if mcp_cfg is None or mcp_cfg == {} or mcp_cfg == []:
        result.status = SKIPPED
        result.summary = (
            "No 'private_mcp' configuration provided — skipping private MCP endpoint readiness check."
        )
        result.remediation = _SKIP_CONFIG_REMEDIATION
        result.evidence = {
            "configured": False,
            "optional_config_keys": [
                "endpoint_host",
                "endpoint_url",
                "port",
                "path",
                "expected_private_ip",
                "private_endpoint_id",
                "private_dns_zone",
                "pe_subnet_id",
                "endpoints",
            ],
        }
        return result

    if not isinstance(mcp_cfg, dict):
        result.status = FAIL
        result.summary = "Invalid 'private_mcp' configuration: expected a JSON object."
        result.remediation = _SKIP_CONFIG_REMEDIATION
        result.evidence = {
            "verdict": VERDICT_INVALID_CONFIG,
            "validation_error": "'private_mcp' must be a JSON object",
        }
        return result

    try:
        targets, saw_placeholder, agent_subnet_id = _parse_mcp_targets(ctx, mcp_cfg)
    except InputValidationError as exc:
        clean_err = _safe_text(exc)
        result.status = FAIL
        result.summary = (
            f"Private MCP endpoint configuration failed input validation ({clean_err}); "
            "no network or Azure CLI calls were executed."
        )
        result.remediation = (
            "Provide a valid RFC1123 hostname or scheme-free host:port/path target without "
            "leading '-', shell metacharacters, or embedded credentials."
        )
        result.evidence = {
            "verdict": VERDICT_INVALID_CONFIG,
            "validation_error": clean_err,
        }
        return result

    if not targets:
        result.status = SKIPPED
        if saw_placeholder:
            result.summary = (
                "Private MCP endpoint configuration still contains placeholder values (<...>) — "
                "replace placeholders with your environment's private MCP endpoint to run Check 7."
            )
        else:
            result.summary = (
                "No private MCP endpoint target configured under 'private_mcp' — skipping Check 7."
            )
        result.remediation = _SKIP_CONFIG_REMEDIATION
        result.evidence = {
            "configured": False,
            "placeholder_detected": saw_placeholder,
        }
        return result

    if len(targets) == 1:
        evidence = _evaluate_endpoint(targets[0], agent_subnet_id)
        return _apply_verdict(result, evidence)

    per_endpoint = [_evaluate_endpoint(t, agent_subnet_id) for t in targets]
    primary = max(
        per_endpoint,
        key=lambda ev: _severity_rank(str(ev.get("verdict") or ""), ev.get("cert_days_remaining")),
    )
    combined = dict(primary)
    combined["endpoints"] = per_endpoint
    combined["endpoint_count"] = len(per_endpoint)
    return _apply_verdict(result, combined)
