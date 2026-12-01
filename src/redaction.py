"""
Secret scrubbing and environment-identifier redaction for diagnostic reports.

Design goals:
  * Standard library only (Python 3.10+ compatible, zero third-party imports).
  * Defense-in-depth: credentials, tokens, SAS signatures, and subscription/tenant
    GUIDs are ALWAYS scrubbed — even when ``mask_private=False``.
  * When ``mask_private=True`` (safe-to-share default), RFC1918/private IPs,
    privatelink FQDNs, internal hostnames, and ARM resource names are masked while
    preserving diagnostic structure (zone suffixes, last IP octet, error shapes).
  * Pure / non-mutating: ``redact_report`` deep-copies before redacting.
  * Idempotent: redacting already-redacted values leaves them stable.
"""

from __future__ import annotations

import copy
import ipaddress
import re
from typing import Any

# --- Private IP networks -----------------------------------------------------
_RFC1918_10 = ipaddress.IPv4Network("10.0.0.0/8")
_RFC1918_172 = ipaddress.IPv4Network("172.16.0.0/12")
_RFC1918_192 = ipaddress.IPv4Network("192.168.0.0/16")
_IPV6_ULA = ipaddress.IPv6Network("fc00::/7")
_IPV6_LINK_LOCAL = ipaddress.IPv6Network("fe80::/10")

# --- Compiled patterns -------------------------------------------------------
_URL_SCHEME_RE = re.compile(r"(?i)https?://")
_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_GUID_INLINE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_GUID_SEARCH_RE = re.compile(_GUID_INLINE)
_PLACEHOLDER_TOKEN_RE = re.compile(r"^<[^<>\s]+>$")
_IP_PLACEHOLDER_RE = re.compile(r"(?i)^10\.x\.x\.x$")
_CONCRETE_HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$"
)
_IDENT_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Secrets — ALWAYS scrubbed
_BEARER_RE = re.compile(r"(?i)\bBearer\s+(?!\[REDACTED\])[^\s\"',;)}]+")
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\b"
)
_AZURE_SAS_SIG_RE = re.compile(
    r"(?i)([?&]|\b)sig=(?!\[REDACTED\])[^&\s\"';)}]+"
)
_SAS_CONNSTR_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])([\"']?SharedAccessSignature[\"']?[ \t]*[:=][ \t]*[\"']?)"
    r"(?!\[REDACTED\])[^;\s\"']+"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])([\"']?(?:Proxy-)?Authorization[\"']?[ \t]*[:=][ \t]*[\"']?)"
    r"(?![ \t]*[\"']?(?:[A-Za-z][A-Za-z0-9._-]*[ \t]+)?\[REDACTED\])"
    r"(?:[A-Za-z][A-Za-z0-9._-]*[ \t]+)?[^\s\"',;)}][^\r\n\"',;)}]*"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])"
    r"([\"']?(?:Ocp-Apim-Subscription-Key|SharedAccessKey|AccountKey|AccessKey|"
    r"PrimaryKey|SecondaryKey|Password|Pwd|ClientSecret|client_secret|client-secret|"
    r"subscription-key|subscription_key|x-api-key|api-key|api_key|apikey|"
    r"access_token|access-token|refresh_token|refresh-token|"
    r"id_token|id-token|sas_token|sas-token)[\"']?[ \t]*[:=][ \t]*[\"']?)"
    r"(?!\[REDACTED\])[^;&\s\"',)}]+"
)
# Embedded URL credentials: avoid corrupting timestamps (e.g. 02:10:00Z) or mailto:
_URL_CREDS_RE = re.compile(
    r"(?i)(?:https?://)?"
    r"(?<![A-Za-z0-9._-])"
    r"(?!mailto:)"
    r"(?!\d{4}-\d{2}-\d{2}T\d{2}:\d{2})"
    r"(?!\d{2}:\d{2}:\d{2})"
    r"[^:/@\s\"'=,;()\[\]{}<>]+:[^/@\s\"'<>]+@"
)
_ARM_SUBSCRIPTION_RE = re.compile(
    rf"(?i)(/subscriptions/)({_GUID_INLINE})"
)
_CLI_SUBSCRIPTION_RE = re.compile(
    rf"(?i)("
    rf"--subscription(?:-id)?(?:\s+|=)[\"']?<?"
    rf"|[\"']?subscription[_-]?id[\"']?[ \t]*[:=][ \t]*[\"']?<?"
    rf"|\bsubscription(?:[ \t]*[:=][ \t]*|\s+)[\"']?<?"
    rf")({_GUID_INLINE})"
)
_TENANT_RE = re.compile(
    rf"(?i)("
    rf"--tenant(?:-id)?(?:\s+|=)[\"']?<?"
    rf"|[\"']?tenant[_-]?id[\"']?[ \t]*[:=][ \t]*[\"']?<?"
    rf"|/tenants/"
    rf"|\btenant(?:[ \t]*[:=][ \t]*|\s+)[\"']?<?"
    rf")({_GUID_INLINE})"
)

# Private environment identifiers — scrubbed when mask_private=True
_ARM_RG_RE = re.compile(r"(?i)(/resourceGroups/)([^/\s\"',;)}<>]+)")
_ARM_RESOURCE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(/privateEndpoints/)([^/\s\"',;)}<>]+)"), "pe"),
    (re.compile(r"(?i)(/virtualNetworks/)([^/\s\"',;)}<>]+)"), "vnet"),
    (re.compile(r"(?i)(/subnets/)([^/\s\"',;)}<>]+)"), "snet"),
    (re.compile(r"(?i)(/routeTables/)([^/\s\"',;)}<>]+)"), "rt"),
    (re.compile(r"(?i)(/azureFirewalls/)([^/\s\"',;)}<>]+)"), "fw"),
    (re.compile(r"(?i)(/networkSecurityGroups/)([^/\s\"',;)}<>]+)"), "nsg"),
    (
        re.compile(
            r"(?i)(/providers/Microsoft\.ApiManagement/service/)([^/\s\"',;)}<>]+)"
        ),
        "apim",
    ),
    (
        re.compile(
            r"(?i)(/providers/Microsoft\.CognitiveServices/accounts/)([^/\s\"',;)}<>]+)"
        ),
        "acct",
    ),
    (
        re.compile(
            r"(?i)(/providers/Microsoft\.OperationalInsights/workspaces/)([^/\s\"',;)}<>]+)"
        ),
        "ws",
    ),
)
# Generic fallback for any other /providers/<Namespace>/<type>/<name> in ARM paths
_ARM_GENERIC_PROVIDER_RE = re.compile(
    r"(?i)(/providers/[A-Za-z0-9.]+/[A-Za-z0-9-]+/)([^/\s\"',;)}<>]+)"
)
_PRIVATELINK_FQDN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.*<>-])"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+"
    r"(privatelink(?:\.[A-Za-z0-9-]+)+)"
)
_IPV4_RE = re.compile(r"(?<![0-9.])(\d{1,3}(?:\.\d{1,3}){3})(?![0-9.])")
_IPV6_PRIVATE_RE = re.compile(
    r"(?i)(?<![0-9a-f:])((?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):[0-9a-f:]+)(?![0-9a-f:])"
)

# --- Key-aware lookup tables -------------------------------------------------
_SECRET_EXACT_OR_SUBSTR = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "connection_string",
    "authorization",
    "credential",
)
_SUBSCRIPTION_KEYS = frozenset({"subscription_id", "subscriptionid"})
_TENANT_KEYS = frozenset({"tenant_id", "tenantid"})
_WORKSPACE_KEYS = frozenset({"workspace_id", "workspaceid"})
_RESOURCE_GROUP_KEYS = frozenset({"resource_group", "resourcegroup"})
_NAMED_RESOURCE_KEY_PREFIX: dict[str, str] = {
    "foundry_account": "acct",
    "foundry_project": "proj",
    "private_endpoint_name": "pe",
    "vnet_name": "vnet",
    "subnet_name": "snet",
    "firewall_name": "fw",
    "route_table_name": "rt",
    "nsg_name": "nsg",
}
_HOSTNAME_KEYS = frozenset({
    "backend_fqdn",
    "endpoint_host",
    "endpoint_target",
    "endpoint_url",
    "mcp_host",
    "tls_sni",
    "proxy_host",
    "proxy_url",
    "fqdn",
})
_COLLECTED_IDENT_PREFIX: dict[str, str] = {
    "foundry_account": "acct",
    "foundry_project": "proj",
    "resource_group": "rg",
    "resourcegroup": "rg",
}
_GENERIC_PROSE_WORDS = frozenset({
    "none",
    "null",
    "true",
    "false",
    "mock",
    "live",
    "pass",
    "fail",
    "warn",
    "info",
    "check",
    "error",
    "unknown",
    "default",
    "internal",
    "external",
    "foundry",
    "project",
    "account",
    "resource",
    "group",
    "agent",
    "proxy",
    "subnet",
    "network",
    "gateway",
    "firewall",
    "route",
    "policy",
    "zone",
    "host",
    "port",
    "path",
    "mode",
    "status",
    "region",
    "azure",
    "private",
    "public",
    "endpoint",
    "server",
    "client",
    "service",
    "target",
    "source",
    "local",
    "remote",
    "query",
    "request",
    "response",
    "window",
    "healthy",
    "degraded",
    "skipped",
    "report",
    "config",
    "value",
    "name",
    "type",
})
_IP_KEYS = frozenset({
    "expected_private_vip",
    "expected_private_ip",
    "resolved_ip",
    "vip",
    "expected_vip",
    "private_ip",
    "next_hop_ip",
})
_IP_LIST_KEYS = frozenset({
    "resolved_ips",
    "custom_dns_servers",
})
_ARM_ID_KEYS = frozenset({
    "agent_subnet_id",
    "pe_subnet_id",
    "apim_resource_id",
    "private_endpoint_id",
    "route_table_id",
    "firewall_id",
    "nsg_id",
})


def _is_placeholder(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if _IP_PLACEHOLDER_RE.fullmatch(stripped):
        return True
    if _PLACEHOLDER_TOKEN_RE.fullmatch(stripped):
        inner = stripped[1:-1]
        if _GUID_RE.fullmatch(inner):
            return False
        if any(ch in inner for ch in ("=", ":", "@", ";")):
            return False
        return True
    return False


def _is_secret_key(norm_key: str) -> bool:
    if not norm_key:
        return False
    if norm_key.endswith(("_scrubbed", "_redacted", "_masked")):
        return False
    if norm_key == "sas":
        return True
    parts = norm_key.split("_")
    if "sas" in parts:
        return True
    return any(tok in norm_key for tok in _SECRET_EXACT_OR_SUBSTR)


def _mask_named_resource(value: str, prefix: str) -> str:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if _is_placeholder(stripped):
        return value
    if "-****" in stripped:
        return value
    return f"{prefix}-****"


# --- Public API --------------------------------------------------------------
def strip_url_scheme(text: str) -> str:
    """Safely strip ``http://`` and ``https://`` prefixes (case-insensitive)."""
    if not isinstance(text, str) or not text:
        return text
    return _URL_SCHEME_RE.sub("", text)


def mask_private_ip(ip_str: str) -> str:
    """
    Mask RFC1918 IPv4 and private IPv6 (fc00::/7, fe80::/10) addresses.

    Examples:
      * ``10.20.30.40`` -> ``10.*.*.40``
      * ``172.16.5.9`` -> ``172.*.*.9``
      * ``192.168.1.25`` -> ``192.168.*.25``
      * ``fd12:3456:789a::1a2b`` -> ``fd**:****::1a2b``

    Public IPs, loopback, placeholders (e.g. ``10.x.x.x``), and already-masked
    strings are returned untouched.
    """
    if not isinstance(ip_str, str):
        return ip_str
    cleaned = ip_str.strip()
    if not cleaned:
        return ip_str
    base = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(base)
    except ValueError:
        return ip_str

    if isinstance(addr, ipaddress.IPv4Address):
        octets = str(addr).split(".")
        if addr in _RFC1918_10:
            return f"10.*.*.{octets[3]}"
        if addr in _RFC1918_172:
            return f"172.*.*.{octets[3]}"
        if addr in _RFC1918_192:
            return f"192.168.*.{octets[3]}"
        return ip_str

    if isinstance(addr, ipaddress.IPv6Address):
        if addr in _IPV6_ULA or addr in _IPV6_LINK_LOCAL:
            last_group = addr.compressed.rsplit(":", 1)[-1] or "0"
            return f"fd**:****::{last_group}"
    return ip_str


def mask_hostname(host: str) -> str:
    """
    Mask an internal or privatelink hostname while preserving diagnostic context.

    * Strips ``http://`` / ``https://`` schemes and redacts any embedded userinfo.
    * Preserves ``<...>`` placeholders untouched (after stripping any URL scheme).
    * Preserves ``privatelink.*`` zone suffix:
      ``my-mcp.privatelink.azure-api.net`` -> ``pe-****.privatelink.azure-api.net``
    * Preserves last two domain labels for multi-label internal hosts:
      ``llm.contoso-apim.contoso.example`` -> ``host-****.contoso.example``
    """
    if not isinstance(host, str):
        return host
    stripped = strip_url_scheme(host.strip())
    if not stripped:
        return host
    if _is_placeholder(stripped):
        return stripped

    # Split path/query/fragment from authority
    path_idx = len(stripped)
    for sep in ("/", "?", "#"):
        pos = stripped.find(sep)
        if pos != -1 and pos < path_idx:
            path_idx = pos
    authority = stripped[:path_idx]
    suffix = stripped[path_idx:]

    # Redact any embedded credentials in authority
    cred_prefix = ""
    if "@" in authority:
        _, authority = authority.rsplit("@", 1)
        cred_prefix = "[REDACTED]@"

    # Separate optional :port
    port_part = ""
    host_part = authority
    if ":" in authority and not authority.startswith("["):
        candidate_host, candidate_port = authority.rsplit(":", 1)
        if candidate_port.isdigit():
            host_part = candidate_host
            port_part = f":{candidate_port}"

    if not host_part or _is_placeholder(host_part):
        return f"{cred_prefix}{host_part}{port_part}{suffix}"

    # If host_part is actually an IP address, apply private IP masking
    masked_ip = mask_private_ip(host_part)
    if masked_ip != host_part:
        return f"{cred_prefix}{masked_ip}{port_part}{suffix}"
    try:
        ipaddress.ip_address(host_part.split("%", 1)[0])
        return f"{cred_prefix}{host_part}{port_part}{suffix}"
    except ValueError:
        pass

    trailing_dot = "." if host_part.endswith(".") else ""
    core = host_part.rstrip(".")
    lowered = core.lower()

    # Already masked or loopback
    if lowered == "localhost" or lowered.startswith("pe-****.") or lowered.startswith("host-****.") or lowered == "host-****":
        return f"{cred_prefix}{host_part}{port_part}{suffix}"

    labels = core.split(".")
    lower_labels = [lbl.lower() for lbl in labels]

    if "privatelink" in lower_labels:
        pl_idx = lower_labels.index("privatelink")
        zone = ".".join(labels[pl_idx:])
        if pl_idx == 0:
            masked_core = zone
        else:
            masked_core = f"pe-****.{zone}"
    elif len(labels) >= 3:
        masked_core = f"host-****.{labels[-2]}.{labels[-1]}"
    elif len(labels) == 2:
        masked_core = f"host-****.{labels[-1]}"
    else:
        masked_core = "host-****"

    return f"{cred_prefix}{masked_core}{trailing_dot}{port_part}{suffix}"


def mask_guid_id(value: str, prefix: str) -> str:
    """Mask a GUID or identifier as ``<prefix>-****<last4>``."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if _is_placeholder(stripped):
        return value
    if stripped.startswith(f"{prefix}-****"):
        return value
    guid_match = _GUID_SEARCH_RE.search(stripped)
    if guid_match:
        return f"{prefix}-****{guid_match.group(0)[-4:]}"
    if "[REDACTED" in stripped:
        return f"{prefix}-****"
    if len(stripped) > 4 and _IDENT_TOKEN_RE.fullmatch(stripped):
        return f"{prefix}-****{stripped[-4:]}"
    return f"{prefix}-****"


def _mask_arm_segment(match: re.Match[str], prefix: str) -> str:
    lead, name = match.group(1), match.group(2)
    if "-****" in name:
        return match.group(0)
    return f"{lead}{prefix}-****"


def redact_text(text: str, *, mask_private: bool = True) -> str:
    """
    Scrub secrets (always) and private environment identifiers (when ``mask_private=True``)
    from free-form text.
    """
    if not isinstance(text, str) or not text:
        return text

    out = text

    # 1. Always scrub secrets regardless of mask_private
    out = _BEARER_RE.sub("Bearer [REDACTED]", out)
    out = _JWT_RE.sub("[REDACTED_JWT]", out)
    out = _AZURE_SAS_SIG_RE.sub(r"\1sig=[REDACTED]", out)
    out = _SAS_CONNSTR_RE.sub(r"\1[REDACTED]", out)
    out = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", out)
    out = _KV_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _URL_CREDS_RE.sub("[REDACTED]@", out)
    out = _ARM_SUBSCRIPTION_RE.sub(
        lambda m: f"{m.group(1)}sub-****{m.group(2)[-4:]}", out
    )
    out = _CLI_SUBSCRIPTION_RE.sub(
        lambda m: f"{m.group(1)}sub-****{m.group(2)[-4:]}", out
    )
    out = _TENANT_RE.sub(
        lambda m: f"{m.group(1)}tenant-****{m.group(2)[-4:]}", out
    )

    if not mask_private:
        return out

    # 2. Mask private environment identifiers
    out = _ARM_RG_RE.sub(lambda m: _mask_arm_segment(m, "rg"), out)
    for pattern, prefix in _ARM_RESOURCE_PATTERNS:
        out = pattern.sub(lambda m, p=prefix: _mask_arm_segment(m, p), out)
    out = _ARM_GENERIC_PROVIDER_RE.sub(
        lambda m: _mask_arm_segment(m, "res"), out
    )
    out = _PRIVATELINK_FQDN_RE.sub(r"pe-****.\1", out)
    out = _IPV4_RE.sub(lambda m: mask_private_ip(m.group(1)), out)
    out = _IPV6_PRIVATE_RE.sub(lambda m: mask_private_ip(m.group(1)), out)
    return out


def _redact_secret_container(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return "[REDACTED]" if value.strip() else value
    if isinstance(value, dict):
        return {k: _redact_secret_container(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_secret_container(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_redact_secret_container(v) for v in value)
    return "[REDACTED]" if value is not None else None


def _redact_ip_str(value: str) -> str:
    cleaned = redact_text(value, mask_private=False)
    masked = mask_private_ip(cleaned)
    if masked != cleaned:
        return masked
    return redact_text(cleaned, mask_private=True)


def redact_value(value: Any, *, mask_private: bool = True, key_hint: str = "") -> Any:
    """
    Recursively redact dicts, lists, tuples, and strings using key-aware rules.
    """
    if isinstance(value, bool):
        return value

    norm_key = str(key_hint).strip().lower().replace("-", "_")

    # Secret keys are ALWAYS redacted, regardless of mask_private
    if _is_secret_key(norm_key):
        return _redact_secret_container(value)

    if isinstance(value, dict):
        return {
            k: redact_value(v, mask_private=mask_private, key_hint=str(k))
            for k, v in value.items()
        }

    if isinstance(value, list):
        if mask_private and norm_key in _IP_LIST_KEYS:
            return [
                _redact_ip_str(item)
                if isinstance(item, str)
                else redact_value(item, mask_private=mask_private)
                for item in value
            ]
        return [redact_value(item, mask_private=mask_private) for item in value]

    if isinstance(value, tuple):
        if mask_private and norm_key in _IP_LIST_KEYS:
            return tuple(
                _redact_ip_str(item)
                if isinstance(item, str)
                else redact_value(item, mask_private=mask_private)
                for item in value
            )
        return tuple(redact_value(item, mask_private=mask_private) for item in value)

    if not isinstance(value, str):
        return value

    # Subscription / tenant IDs are ALWAYS masked (secrets scrubbed first)
    if norm_key in _SUBSCRIPTION_KEYS:
        cleaned = redact_text(value, mask_private=mask_private)
        if "/subscriptions/" in cleaned.lower():
            return cleaned
        return mask_guid_id(cleaned, "sub")

    if norm_key in _TENANT_KEYS:
        cleaned = redact_text(value, mask_private=mask_private)
        if "/tenants/" in cleaned.lower():
            return cleaned
        return mask_guid_id(cleaned, "tenant")

    # Workspace IDs: mask GUIDs when mask_private=True; always scrub ARM subscriptions & secrets
    if norm_key in _WORKSPACE_KEYS:
        cleaned = redact_text(value, mask_private=mask_private)
        if "/subscriptions/" in cleaned.lower():
            return cleaned
        if mask_private:
            return mask_guid_id(cleaned, "ws")
        return cleaned

    if mask_private:
        if norm_key in _RESOURCE_GROUP_KEYS:
            cleaned = redact_text(value, mask_private=True)
            return _mask_named_resource(cleaned, "rg")

        if norm_key in _NAMED_RESOURCE_KEY_PREFIX:
            cleaned = redact_text(value, mask_private=True)
            return _mask_named_resource(cleaned, _NAMED_RESOURCE_KEY_PREFIX[norm_key])

        if norm_key in _HOSTNAME_KEYS:
            cleaned = redact_text(value, mask_private=False)
            return redact_text(mask_hostname(cleaned), mask_private=True)

        if norm_key in _IP_KEYS:
            return _redact_ip_str(value)

        if norm_key in _ARM_ID_KEYS or norm_key.endswith("_id"):
            return redact_text(value, mask_private=True)

    return redact_text(value, mask_private=mask_private)


def _extract_raw_hostname(value: str) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = strip_url_scheme(value.strip())
    if not stripped or _is_placeholder(stripped):
        return None
    if "<" in stripped or ">" in stripped or "[REDACTED" in stripped:
        return None

    path_idx = len(stripped)
    for sep in ("/", "?", "#"):
        pos = stripped.find(sep)
        if pos != -1 and pos < path_idx:
            path_idx = pos
    authority = stripped[:path_idx]

    if "@" in authority:
        _, authority = authority.rsplit("@", 1)

    host_part = authority
    if ":" in authority and not authority.startswith("["):
        candidate_host, candidate_port = authority.rsplit(":", 1)
        if candidate_port.isdigit():
            host_part = candidate_host

    core = host_part.rstrip(".")
    if len(core) < 4 or "." not in core:
        return None
    lowered = core.lower()
    if lowered == "localhost" or lowered.startswith(("pe-****.", "host-****.")):
        return None
    if not _CONCRETE_HOST_RE.fullmatch(core):
        return None
    try:
        ipaddress.ip_address(core)
        return None
    except ValueError:
        pass
    return core


def _collect_report_replacements(
    obj: Any,
    host_map: dict[str, tuple[str, str]],
    ident_map: dict[str, tuple[str, str]],
    key_hint: str = "",
) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _collect_report_replacements(v, host_map, ident_map, str(k))
        return
    if isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_report_replacements(item, host_map, ident_map, "")
        return
    if not isinstance(obj, str):
        return

    norm_key = key_hint.strip().lower().replace("-", "_")
    if norm_key in _HOSTNAME_KEYS:
        raw_host = _extract_raw_hostname(obj)
        if raw_host:
            masked = mask_hostname(raw_host)
            if masked.lower() != raw_host.lower():
                host_map[raw_host.lower()] = (raw_host, masked)
        return

    if norm_key in _COLLECTED_IDENT_PREFIX:
        stripped = obj.strip()
        if (
            stripped
            and not _is_placeholder(stripped)
            and "-****" not in stripped
            and "[REDACTED" not in stripped
            and "<" not in stripped
            and ">" not in stripped
            and _IDENT_TOKEN_RE.fullmatch(stripped)
        ):
            lowered = stripped.lower()
            has_non_alpha = any(not ch.isalpha() for ch in stripped)
            if (len(stripped) >= 4 or (len(stripped) >= 3 and has_non_alpha)) and (
                has_non_alpha or lowered not in _GENERIC_PROSE_WORDS
            ):
                prefix = _COLLECTED_IDENT_PREFIX[norm_key]
                ident_map.setdefault(lowered, (stripped, f"{prefix}-****"))


def _apply_report_replacements(
    obj: Any,
    host_re: re.Pattern[str] | None,
    host_lookup: dict[str, str],
    ident_re: re.Pattern[str] | None,
    ident_lookup: dict[str, str],
) -> Any:
    if isinstance(obj, dict):
        return {
            k: _apply_report_replacements(v, host_re, host_lookup, ident_re, ident_lookup)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            _apply_report_replacements(item, host_re, host_lookup, ident_re, ident_lookup)
            for item in obj
        ]
    if isinstance(obj, tuple):
        return tuple(
            _apply_report_replacements(item, host_re, host_lookup, ident_re, ident_lookup)
            for item in obj
        )
    if isinstance(obj, str):
        out = obj
        if host_re is not None:
            out = host_re.sub(lambda m: host_lookup[m.group(0).lower()], out)
        if ident_re is not None:
            out = ident_re.sub(lambda m: ident_lookup[m.group(0).lower()], out)
        return out
    return obj


def redact_report(report: dict[str, Any], *, mask_private: bool = True) -> dict[str, Any]:
    """
    Return a deep-copied, redacted copy of ``report`` without mutating the input.

    Sets ``redacted`` to ``bool(mask_private)`` on the returned dict.
    """
    copied = copy.deepcopy(report)

    host_map: dict[str, tuple[str, str]] = {}
    ident_map: dict[str, tuple[str, str]] = {}
    if mask_private:
        _collect_report_replacements(copied, host_map, ident_map)

    redacted = redact_value(copied, mask_private=mask_private)

    if mask_private and (host_map or ident_map):
        host_re: re.Pattern[str] | None = None
        host_lookup: dict[str, str] = {}
        if host_map:
            ordered_hosts = sorted(
                host_map.values(),
                key=lambda pair: (-len(pair[0]), pair[0].lower()),
            )
            host_lookup = {raw.lower(): masked for raw, masked in ordered_hosts}
            host_re = re.compile(
                r"(?i)(?<![A-Za-z0-9_.*-])(?:"
                + "|".join(re.escape(raw) for raw, _ in ordered_hosts)
                + r")(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
            )

        ident_re: re.Pattern[str] | None = None
        ident_lookup: dict[str, str] = {}
        if ident_map:
            ordered_idents = sorted(
                ident_map.values(),
                key=lambda pair: (-len(pair[0]), pair[0].lower()),
            )
            ident_lookup = {raw.lower(): masked for raw, masked in ordered_idents}
            ident_re = re.compile(
                r"(?i)(?<![A-Za-z0-9_.-])(?:"
                + "|".join(re.escape(raw) for raw, _ in ordered_idents)
                + r")(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
            )

        redacted = _apply_report_replacements(
            redacted, host_re, host_lookup, ident_re, ident_lookup
        )

    if isinstance(redacted, dict):
        redacted["redacted"] = bool(mask_private)
    return redacted
