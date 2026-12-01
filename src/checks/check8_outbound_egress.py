"""
Check 8 — Outbound egress path readiness (UDR / Firewall / NSG / Proxy).

Audits the managed agent subnet's outbound egress path for common Azure AI Foundry
Standard Agent (BYO VNet) failure modes:
  1. Subnet outbound posture: detects private subnets with ``defaultOutboundAccess=False``
     and no NAT Gateway or Virtual Appliance UDR (Azure default outbound retirement).
  2. UDR / route table forced tunneling: detects ``0.0.0.0/0 -> None`` blackholes and
     ``0.0.0.0/0 -> VirtualAppliance`` / ``VirtualNetworkGateway`` routes missing
     required Azure service tag bypasses or firewall inspection.
  3. Azure Firewall / Firewall Policy egress rules: checks required Foundry/Azure FQDNs
     against allowed application/network rules and flags TLS inspection (which breaks
     Foundry managed control-plane traffic).
  4. NSG outbound rules & service tags: evaluates outbound rules in priority order to
     detect explicit Deny rules blocking required service tags on port 443 / wildcard.
  5. Explicit proxy & NO_PROXY bypass audit: inspects configured proxy host/env vars
     (always stripping URL schemes and embedded credentials) and verifies NO_PROXY covers
     Azure wireserver (168.63.129.16), Private Link zones, and private backend/MCP domains.

READ-ONLY: uses only ``az ... show`` / ``list`` reads and local env/config inspection.
Standard library only (Python 3.10+).
"""

from __future__ import annotations

import copy
import ipaddress
import os
import re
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
)
from src.redaction import redact_text, strip_url_scheme

CHECK_ID = "check8"
CHECK_NAME = "Outbound egress path readiness"
CHECK_CATEGORY = "outbound_egress"

DEFAULT_REQUIRED_FQDNS: tuple[str, ...] = (
    "login.microsoftonline.com",
    "management.azure.com",
    "mcr.microsoft.com",
    "services.ai.azure.com",
    "blob.core.windows.net",
    "documents.azure.com",
    "search.windows.net",
)

DEFAULT_REQUIRED_SERVICE_TAGS: tuple[str, ...] = (
    "AzureActiveDirectory",
    "AzureResourceManager",
    "Storage",
    "AzureCosmosDB",
    "AzureKeyVault",
    "ApiManagement",
    "AzureMonitor",
    "VirtualNetwork",
)

_DEFAULT_BYPASS_TAGS: tuple[str, ...] = (
    "AzureActiveDirectory",
    "AzureResourceManager",
    "Storage",
    "AzureMonitor",
)

_AZURE_WIRESERVER_IP = "168.63.129.16"
_ANY_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")

DEFAULT_MOCK_CHECK8: dict[str, Any] = {
    "udr_forced_tunneling": True,
    "default_route_next_hop_type": "VirtualAppliance",
    "default_route_next_hop_ip": "10.20.1.4",
    "missing_bypass_routes": ["AzureActiveDirectory", "Storage"],
    "firewall_inspected": True,
    "firewall_missing_fqdns": ["mcr.microsoft.com"],
    "firewall_tls_inspection_enabled": False,
    "nsg_blocking_rules": [],
    "missing_service_tags": [],
    "nat_gateway_attached": False,
    "default_outbound_access": False,
    "proxy_configured": True,
    "proxy_host": "proxy.contoso.internal:3128",
    "missing_no_proxy_suffixes": [".privatelink.azure-api.net"],
    "verdict": "udr_and_proxy_egress_gap",
}

_FAIL_VERDICTS = frozenset({
    "nsg_blocked",
    "firewall_blocked",
    "firewall_tls_inspection",
    "udr_blackhole",
    "proxy_no_proxy_gap",
})

_WARN_VERDICTS = frozenset({
    "udr_forced_tunnel_gap",
    "udr_and_proxy_egress_gap",
    "no_explicit_outbound",
    "partial_visibility",
})


# --- Internal helpers --------------------------------------------------------
def _is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return text == "" or ("<" in text and ">" in text)


def _clean_text(text: Any) -> str:
    """Scrub secrets and strip any URL scheme from free-form diagnostic strings."""
    if not isinstance(text, str) or not text:
        return ""
    scrubbed = redact_text(text, mask_private=False)
    return strip_url_scheme(scrubbed)


def _prop(obj: Any, key: str, default: Any = None) -> Any:
    """Read an ARM field from top-level dict or its nested ``properties`` dict."""
    if not isinstance(obj, dict):
        return default
    if key in obj and obj[key] is not None:
        return obj[key]
    props = obj.get("properties")
    if isinstance(props, dict) and key in props and props[key] is not None:
        return props[key]
    return default


def _safe_int(value: Any, default: int = 65535) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def _normalize_fqdn(raw: str) -> str:
    cleaned = strip_url_scheme(raw.strip())
    cleaned = _ANY_SCHEME_RE.sub("", cleaned)
    return cleaned.rstrip(".").lower()


def _fqdn_matches(required: str, pattern: str) -> bool:
    req = _normalize_fqdn(required)
    pat = _normalize_fqdn(pattern)
    if not req or not pat:
        return False
    if pat == "*" or req == pat:
        return True
    if pat.startswith("*."):
        suffix = pat[2:]
        return bool(suffix) and (req == suffix or req.endswith("." + suffix))
    if pat.startswith("."):
        suffix = pat[1:]
        return bool(suffix) and (req == suffix or req.endswith("." + suffix))
    return False


def _port_spec_matches_443(spec: Any) -> bool:
    if spec is None:
        return False
    text = str(spec).strip().lower()
    if text in ("*", "any", "443"):
        return True
    if "-" in text:
        parts = text.split("-", 1)
        if parts[0].strip().isdigit() and parts[1].strip().isdigit():
            low, high = int(parts[0].strip()), int(parts[1].strip())
            return low <= 443 <= high
    return False


def _rule_matches_port_443(rule: dict[str, Any]) -> bool:
    proto = str(_prop(rule, "protocol", "*") or "*").strip().lower()
    if proto not in ("*", "any", "tcp"):
        return False

    port_ranges = _prop(rule, "destinationPortRanges")
    if isinstance(port_ranges, list) and port_ranges:
        return any(_port_spec_matches_443(p) for p in port_ranges)

    port_range = _prop(rule, "destinationPortRange")
    if port_range is not None:
        return _port_spec_matches_443(port_range)

    # Firewall network rules use destinationPorts
    dest_ports = _prop(rule, "destinationPorts")
    if isinstance(dest_ports, list) and dest_ports:
        return any(_port_spec_matches_443(p) for p in dest_ports)

    return False


def _nsg_rule_destinations(rule: dict[str, Any]) -> list[str]:
    dests: list[str] = []
    prefixes = _prop(rule, "destinationAddressPrefixes")
    if isinstance(prefixes, list):
        for item in prefixes:
            if isinstance(item, str) and item.strip():
                dests.append(item.strip())
    single = _prop(rule, "destinationAddressPrefix")
    if isinstance(single, str) and single.strip() and single.strip() not in dests:
        dests.append(single.strip())
    return dests


def _nsg_dest_covers_tag(dests: list[str], tag: str) -> bool:
    tag_l = tag.strip().lower()
    for dest in dests:
        dest_l = dest.strip().lower()
        if dest_l in ("*", "any", "0.0.0.0/0"):
            return True
        if dest_l == tag_l or dest_l.startswith(tag_l + "."):
            return True
        if tag_l != "virtualnetwork":
            if dest_l == "internet":
                return True
            if dest_l == "azurecloud" or dest_l.startswith("azurecloud."):
                return True
    return False


def _validate_arm_id_field(
    raw: Any,
    field_name: str,
    validation_errors: list[str],
) -> str | None:
    if _is_placeholder(raw):
        return None
    if not isinstance(raw, str):
        validation_errors.append(f"{field_name}: must be a string ARM resource ID")
        return None
    try:
        return validate_azure_resource_id(raw.strip())
    except InputValidationError as exc:
        validation_errors.append(f"{field_name}: {_clean_text(str(exc))}")
        return None


def _resolve_required_fqdns(
    egress_cfg: dict[str, Any],
    validation_errors: list[str],
) -> list[str]:
    raw = egress_cfg.get("required_fqdns")
    if raw is None:
        return list(DEFAULT_REQUIRED_FQDNS)
    if not isinstance(raw, list):
        validation_errors.append("egress.required_fqdns: must be a list of hostnames")
        return list(DEFAULT_REQUIRED_FQDNS)

    out: list[str] = []
    for idx, item in enumerate(raw):
        if _is_placeholder(item):
            continue
        if not isinstance(item, str):
            validation_errors.append(f"egress.required_fqdns[{idx}]: must be a string")
            continue
        text = item.strip()
        candidate = text[2:] if text.startswith("*.") else text
        try:
            clean = validate_hostname(candidate)
        except InputValidationError as exc:
            validation_errors.append(
                f"egress.required_fqdns[{idx}]: {_clean_text(str(exc))}"
            )
            continue
        fqdn = f"*.{clean}" if text.startswith("*.") else clean
        if fqdn not in out:
            out.append(fqdn)
    return out if out else list(DEFAULT_REQUIRED_FQDNS)


def _resolve_required_service_tags(
    egress_cfg: dict[str, Any],
    validation_errors: list[str],
) -> list[str]:
    raw = egress_cfg.get("required_service_tags")
    if raw is None:
        return list(DEFAULT_REQUIRED_SERVICE_TAGS)
    if not isinstance(raw, list):
        validation_errors.append("egress.required_service_tags: must be a list of strings")
        return list(DEFAULT_REQUIRED_SERVICE_TAGS)

    out: list[str] = []
    for idx, item in enumerate(raw):
        if _is_placeholder(item):
            continue
        if not isinstance(item, str):
            validation_errors.append(f"egress.required_service_tags[{idx}]: must be a string")
            continue
        try:
            clean = validate_cli_arg(item.strip(), field_name=f"egress.required_service_tags[{idx}]")
        except InputValidationError as exc:
            validation_errors.append(_clean_text(str(exc)))
            continue
        if clean not in out:
            out.append(clean)
    return out if out else list(DEFAULT_REQUIRED_SERVICE_TAGS)


def _resolve_bypass_tags(
    egress_cfg: dict[str, Any],
    required_service_tags: list[str],
) -> list[str]:
    custom = egress_cfg.get("required_bypass_routes")
    if isinstance(custom, list):
        cleaned = [str(t).strip() for t in custom if isinstance(t, str) and not _is_placeholder(t)]
        if cleaned:
            return cleaned
    if egress_cfg.get("required_service_tags") is not None:
        non_vnet = [t for t in required_service_tags if t.lower() != "virtualnetwork"]
        if non_vnet:
            return non_vnet
    return list(_DEFAULT_BYPASS_TAGS)


def _sanitize_proxy_target(raw_proxy: str) -> tuple[str | None, bool, str | None]:
    """
    Strip URL scheme and any embedded credentials from a proxy string, then validate
    the resulting host[:port] with ``parse_endpoint_target``.

    Returns ``(clean_proxy_host, credentials_scrubbed, error_message)``.
    Never includes credentials or URL schemes in the returned values or error message.
    """
    text = raw_proxy.strip()
    if not text:
        return None, False, None

    # Strip http/https via redaction helper, plus any other scheme defensively.
    rest = strip_url_scheme(text)
    rest = _ANY_SCHEME_RE.sub("", rest)

    # Split authority from optional path/query/fragment before credential removal.
    path_idx = len(rest)
    for sep in ("/", "?", "#"):
        pos = rest.find(sep)
        if pos != -1 and pos < path_idx:
            path_idx = pos
    authority = rest[:path_idx]
    had_creds = False
    if "@" in authority:
        _, authority = authority.rsplit("@", 1)
        had_creds = True

    authority = strip_url_scheme(redact_text(authority, mask_private=False)).strip()
    if not authority:
        return None, had_creds, "proxy target is missing a valid hostname"

    explicit_port = ":" in authority
    try:
        host, port, _ = parse_endpoint_target(
            authority,
            default_port=8080,
            default_path="",
        )
    except InputValidationError as exc:
        return None, had_creds, f"invalid proxy host/port ({_clean_text(str(exc))})"

    clean_host = f"{host}:{port}" if explicit_port else host
    return clean_host, had_creds, None


def _parse_no_proxy_entries(raw: Any) -> list[str]:
    entries: list[str] = []
    if isinstance(raw, str):
        items = raw.split(",")
    elif isinstance(raw, list):
        items = [str(x) for x in raw if isinstance(x, str)]
    else:
        return entries

    for item in items:
        cleaned = strip_url_scheme(item.strip())
        cleaned = _ANY_SCHEME_RE.sub("", cleaned)
        if cleaned and cleaned not in entries:
            entries.append(cleaned)
    return entries


def _derive_required_no_proxy_suffixes(
    ctx: CheckContext,
    egress_cfg: dict[str, Any],
) -> list[str]:
    required: list[str] = [_AZURE_WIRESERVER_IP]

    def _add(suffix: str) -> None:
        norm = suffix.strip().lower()
        if norm and norm not in required:
            required.append(norm)

    has_privatelink_requirement = False
    private_mcp = ctx.cfg("private_mcp")
    if isinstance(private_mcp, dict):
        zone = private_mcp.get("private_dns_zone")
        if isinstance(zone, str) and not _is_placeholder(zone):
            clean_zone = strip_url_scheme(zone.strip()).lstrip("*").rstrip(".")
            if clean_zone:
                _add("." + clean_zone.lstrip("."))
                has_privatelink_requirement = True

        ep_raw = private_mcp.get("endpoint_host") or private_mcp.get("endpoint_url")
        if isinstance(ep_raw, str) and not _is_placeholder(ep_raw):
            try:
                ep_host, _, _ = parse_endpoint_target(ep_raw.strip(), default_port=443, default_path="")
            except InputValidationError:
                ep_host = ""
            if ep_host:
                lowered = ep_host.lower()
                if ".privatelink." in lowered:
                    pl_suffix = lowered[lowered.index(".privatelink."):]
                    _add(pl_suffix)
                    has_privatelink_requirement = True
                elif not has_privatelink_requirement:
                    _add(lowered)

    if not has_privatelink_requirement:
        _add(".privatelink.")

    backend_fqdn = ctx.cfg("backend_fqdn")
    if isinstance(backend_fqdn, str) and not _is_placeholder(backend_fqdn):
        try:
            clean_backend = validate_hostname(strip_url_scheme(backend_fqdn.strip()))
        except InputValidationError:
            clean_backend = ""
        if clean_backend:
            lowered = clean_backend.lower()
            if ".privatelink." in lowered:
                pl_suffix = lowered[lowered.index(".privatelink."):]
                _add(pl_suffix)
            else:
                _add(lowered)

    extra = egress_cfg.get("required_no_proxy_suffixes")
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, str) and not _is_placeholder(item):
                _add(strip_url_scheme(item.strip()))

    return required


def _no_proxy_entry_norm(entry: str) -> str:
    cleaned = strip_url_scheme(entry.strip()).lower()
    cleaned = _ANY_SCHEME_RE.sub("", cleaned)
    if "/" not in cleaned and ":" in cleaned and not cleaned.startswith("["):
        host_part, port_part = cleaned.rsplit(":", 1)
        if port_part.isdigit():
            cleaned = host_part
    if cleaned.startswith("*."):
        cleaned = cleaned[1:]
    return cleaned.rstrip(".")


def _no_proxy_covers(required: str, entries: list[str]) -> bool:
    req = required.strip().lower()
    norm_entries = [_no_proxy_entry_norm(e) for e in entries if e.strip()]
    if "*" in norm_entries:
        return True

    # IP address requirement (e.g. 168.63.129.16)
    try:
        req_ip = ipaddress.ip_address(req)
    except ValueError:
        req_ip = None

    if req_ip is not None:
        for entry in norm_entries:
            if entry == str(req_ip):
                return True
            if "/" in entry:
                try:
                    if req_ip in ipaddress.ip_network(entry, strict=False):
                        return True
                except ValueError:
                    continue
        return False

    # Generic privatelink requirement when no specific zone was configured
    if req == ".privatelink.":
        return any("privatelink" in entry for entry in norm_entries)

    req_core = req.lstrip(".")
    for entry in norm_entries:
        if not entry:
            continue
        entry_core = entry.lstrip(".")
        if entry_core == req_core:
            return True
        if req_core.endswith("." + entry_core):
            return True
    return False


# --- Phase implementations ---------------------------------------------------
def _inspect_subnet(
    subnet_id: str,
    evidence: dict[str, Any],
    query_errors: dict[str, str],
) -> tuple[str | None, str | None]:
    """Phase 1: read agent subnet metadata via read-only az show."""
    res = az_json(["network", "vnet", "subnet", "show", "--ids", subnet_id])
    if not res["ok"] or not isinstance(res["data"], dict):
        query_errors["subnet"] = _clean_text(res.get("error") or "unable to read subnet")
        return None, None

    data = res["data"]
    evidence["subnet_inspected"] = True

    rt_obj = _prop(data, "routeTable")
    nsg_obj = _prop(data, "networkSecurityGroup")
    nat_obj = _prop(data, "natGateway")
    default_outbound = _prop(data, "defaultOutboundAccess")

    discovered_rt = rt_obj.get("id") if isinstance(rt_obj, dict) else None
    discovered_nsg = nsg_obj.get("id") if isinstance(nsg_obj, dict) else None

    evidence["nat_gateway_attached"] = bool(isinstance(nat_obj, dict) and nat_obj.get("id"))
    if isinstance(default_outbound, bool):
        evidence["default_outbound_access"] = default_outbound
    if isinstance(discovered_rt, str) and discovered_rt:
        evidence["discovered_route_table_id"] = discovered_rt
    if isinstance(discovered_nsg, str) and discovered_nsg:
        evidence["discovered_nsg_id"] = discovered_nsg

    return (
        discovered_rt if isinstance(discovered_rt, str) else None,
        discovered_nsg if isinstance(discovered_nsg, str) else None,
    )


def _inspect_udr(
    rt_id: str,
    bypass_tags: list[str],
    evidence: dict[str, Any],
    query_errors: dict[str, str],
) -> None:
    """Phase 2: read route table and analyze 0.0.0.0/0 forced tunneling / blackhole."""
    res = az_json(["network", "route-table", "show", "--ids", rt_id])
    if not res["ok"] or not isinstance(res["data"], dict):
        query_errors["route_table"] = _clean_text(res.get("error") or "unable to read route table")
        return

    data = res["data"]
    evidence["udr_inspected"] = True
    routes = _prop(data, "routes") or []
    if not isinstance(routes, list):
        routes = []

    non_default_prefixes: list[str] = []
    for route in routes:
        if not isinstance(route, dict):
            continue
        prefix = _clean_text(str(_prop(route, "addressPrefix", "") or "")).strip()
        next_hop_type = _clean_text(str(_prop(route, "nextHopType", "") or "")).strip()
        next_hop_ip = _prop(route, "nextHopIpAddress")

        if prefix == "0.0.0.0/0":
            evidence["default_route_next_hop_type"] = next_hop_type or None
            if isinstance(next_hop_ip, str) and next_hop_ip.strip():
                evidence["default_route_next_hop_ip"] = next_hop_ip.strip()
            if next_hop_type == "None":
                evidence["udr_blackhole"] = True
            elif next_hop_type in ("VirtualAppliance", "VirtualNetworkGateway"):
                evidence["udr_forced_tunneling"] = True
        elif prefix and next_hop_type != "None":
            non_default_prefixes.append(prefix)

    evidence["bypass_routes_found"] = non_default_prefixes

    if evidence["udr_forced_tunneling"]:
        missing_bypass: list[str] = []
        lowered_prefixes = [p.lower() for p in non_default_prefixes]
        has_azurecloud = any(
            p == "azurecloud" or p.startswith("azurecloud.") for p in lowered_prefixes
        )
        for tag in bypass_tags:
            tag_l = tag.lower()
            covered = has_azurecloud or any(
                p == tag_l or p.startswith(tag_l + ".") for p in lowered_prefixes
            )
            if not covered:
                missing_bypass.append(tag)
        evidence["missing_bypass_routes"] = missing_bypass


def _detect_tls_inspection_in_obj(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False

    for key in ("tlsInspectionEnabled", "tls_inspection_enabled"):
        if _prop(obj, key) is True:
            return True

    tls_obj = _prop(obj, "tlsInspection")
    if tls_obj is True:
        return True
    if isinstance(tls_obj, dict) and (
        tls_obj.get("enabled") is True or bool(tls_obj.get("certificateAuthority"))
    ):
        return True

    transport_sec = _prop(obj, "transportSecurity")
    if isinstance(transport_sec, dict):
        if transport_sec.get("enabled") is True or bool(transport_sec.get("certificateAuthority")):
            return True

    add_props = _prop(obj, "additionalProperties")
    if isinstance(add_props, dict):
        for k, v in add_props.items():
            if "tlsinspection" in str(k).lower().replace("_", "").replace(".", ""):
                if str(v).strip().lower() in ("true", "1", "yes", "enabled"):
                    return True

    return False


def _collection_action(collection: dict[str, Any]) -> str:
    action = _prop(collection, "action")
    if isinstance(action, dict):
        return str(action.get("type", "") or "").strip().lower()
    if isinstance(action, str):
        return action.strip().lower()
    return ""


def _app_rule_matches_https(rule: dict[str, Any]) -> bool:
    protocols = _prop(rule, "protocols")
    if not isinstance(protocols, list) or not protocols:
        return True
    for proto in protocols:
        if isinstance(proto, str):
            low = proto.strip().lower()
            if low in ("https", "https:443", "*", "any") or low.endswith(":443"):
                return True
        elif isinstance(proto, dict):
            ptype = str(proto.get("protocolType", "") or "").strip().lower()
            port = proto.get("port")
            if ptype in ("https", "*", "any") or _port_spec_matches_443(port):
                return True
    return False


def _evaluate_firewall_fqdns(
    required_fqdns: list[str],
    network_collections: list[dict[str, Any]],
    app_collections: list[dict[str, Any]],
) -> tuple[list[str], list[str], bool]:
    """
    Evaluate required FQDNs against Firewall Network and Application rule collections.

    Returns ``(missing_fqdns, observed_allowed_fqdns, tls_inspection_on_rule)``.
    """
    sorted_net = sorted(
        [c for c in network_collections if isinstance(c, dict)],
        key=lambda c: (_safe_int(c.get("rcg_priority"), 0), _safe_int(_prop(c, "priority"))),
    )
    sorted_app = sorted(
        [c for c in app_collections if isinstance(c, dict)],
        key=lambda c: (_safe_int(c.get("rcg_priority"), 0), _safe_int(_prop(c, "priority"))),
    )

    observed_allowed: list[str] = []
    tls_inspection_on_rule = False

    for coll in sorted_net:
        if _collection_action(coll) != "allow":
            continue
        for rule in _prop(coll, "rules") or []:
            if not isinstance(rule, dict) or not _rule_matches_port_443(rule):
                continue
            for fqdn in _prop(rule, "destinationFqdns") or []:
                if isinstance(fqdn, str) and fqdn.strip():
                    norm = _normalize_fqdn(fqdn)
                    if norm and norm not in observed_allowed:
                        observed_allowed.append(norm)

    for coll in sorted_app:
        is_allow = _collection_action(coll) == "allow"
        for rule in _prop(coll, "rules") or []:
            if not isinstance(rule, dict):
                continue
            if is_allow and (
                _prop(rule, "terminateTLS") is True or _prop(rule, "terminateTls") is True
            ):
                tls_inspection_on_rule = True
            if not is_allow or not _app_rule_matches_https(rule):
                continue
            for fqdn in _prop(rule, "targetFqdns") or []:
                if isinstance(fqdn, str) and fqdn.strip():
                    norm = _normalize_fqdn(fqdn)
                    if norm and norm not in observed_allowed:
                        observed_allowed.append(norm)

    missing: list[str] = []
    for req_fqdn in required_fqdns:
        decision: str | None = None

        # Azure Firewall evaluates Network rule collections before Application rule collections.
        for coll in sorted_net:
            action = _collection_action(coll)
            if action not in ("allow", "deny"):
                continue
            for rule in _prop(coll, "rules") or []:
                if not isinstance(rule, dict) or not _rule_matches_port_443(rule):
                    continue
                dest_fqdns = _prop(rule, "destinationFqdns") or []
                dest_addrs = _prop(rule, "destinationAddresses") or []
                matched_fqdn = any(
                    isinstance(pat, str) and _fqdn_matches(req_fqdn, pat) for pat in dest_fqdns
                )
                matched_wild_addr = any(
                    isinstance(addr, str) and addr.strip() in ("*", "0.0.0.0/0")
                    for addr in dest_addrs
                )
                if matched_fqdn or matched_wild_addr:
                    decision = action
                    break
            if decision is not None:
                break

        if decision is None:
            for coll in sorted_app:
                action = _collection_action(coll)
                if action not in ("allow", "deny"):
                    continue
                for rule in _prop(coll, "rules") or []:
                    if not isinstance(rule, dict) or not _app_rule_matches_https(rule):
                        continue
                    target_fqdns = _prop(rule, "targetFqdns") or []
                    if any(
                        isinstance(pat, str) and _fqdn_matches(req_fqdn, pat)
                        for pat in target_fqdns
                    ):
                        decision = action
                        break
                if decision is not None:
                    break

        if decision != "allow":
            missing.append(req_fqdn)

    return missing, sorted(observed_allowed), tls_inspection_on_rule


def _extract_policy_collections(
    policy_data: dict[str, Any],
    validation_errors: list[str],
    query_errors: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """
    Extract rule collections from a Firewall Policy document (and optional RCG lookups).

    Returns ``(network_collections, app_collections, rules_readable)``.
    """
    net_colls: list[dict[str, Any]] = []
    app_colls: list[dict[str, Any]] = []
    rcgs = _prop(policy_data, "ruleCollectionGroups")
    if not isinstance(rcgs, list):
        return net_colls, app_colls, False

    if not rcgs:
        # Policy explicitly has zero rule collection groups.
        return net_colls, app_colls, True

    any_readable = False
    for idx, rcg in enumerate(rcgs):
        if not isinstance(rcg, dict):
            continue
        rcg_doc: dict[str, Any] | None = None
        inline_colls = _prop(rcg, "ruleCollections")
        if isinstance(inline_colls, list):
            rcg_doc = rcg
        else:
            rcg_id = rcg.get("id")
            if isinstance(rcg_id, str) and not _is_placeholder(rcg_id):
                clean_rcg_id = _validate_arm_id_field(
                    rcg_id, f"firewall_policy.ruleCollectionGroups[{idx}]", validation_errors
                )
                if clean_rcg_id:
                    res = az_json([
                        "network", "firewall", "policy", "rule-collection-group",
                        "show", "--ids", clean_rcg_id,
                    ])
                    if res["ok"] and isinstance(res["data"], dict):
                        rcg_doc = res["data"]
                    else:
                        query_errors["firewall_policy_rules"] = _clean_text(
                            res.get("error") or "unable to read firewall policy rule collection group"
                        )
        if rcg_doc is None:
            continue
        any_readable = True
        raw_rcg_priority = _prop(rcg_doc, "priority")
        if raw_rcg_priority is None:
            raw_rcg_priority = _prop(rcg, "priority")
        rcg_priority = _safe_int(raw_rcg_priority)
        for coll in _prop(rcg_doc, "ruleCollections") or []:
            if not isinstance(coll, dict):
                continue
            ctype = str(_prop(coll, "ruleCollectionType", "") or "").lower()
            rules = _prop(coll, "rules") or []
            if not isinstance(rules, list):
                continue
            # Split mixed Firewall Policy filter collections into network vs application rules.
            net_rules = [
                r for r in rules
                if isinstance(r, dict)
                and (
                    str(r.get("ruleType", "")).lower() == "networkrule"
                    or "destinationFqdns" in r
                    or "destinationAddresses" in r
                )
            ]
            app_rules = [
                r for r in rules
                if isinstance(r, dict)
                and (
                    str(r.get("ruleType", "")).lower() == "applicationrule"
                    or "targetFqdns" in r
                )
            ]
            if net_rules:
                net_colls.append({
                    "rcg_priority": rcg_priority,
                    "priority": _prop(coll, "priority"),
                    "action": _prop(coll, "action"),
                    "rules": net_rules,
                })
            if app_rules or "application" in ctype:
                app_colls.append({
                    "rcg_priority": rcg_priority,
                    "priority": _prop(coll, "priority"),
                    "action": _prop(coll, "action"),
                    "rules": app_rules,
                })

    return net_colls, app_colls, any_readable


def _inspect_firewall(
    fw_id: str | None,
    policy_id: str | None,
    required_fqdns: list[str],
    evidence: dict[str, Any],
    validation_errors: list[str],
    query_errors: dict[str, str],
) -> None:
    """Phase 3: inspect Azure Firewall and/or Firewall Policy rules and TLS inspection."""
    net_colls: list[dict[str, Any]] = []
    app_colls: list[dict[str, Any]] = []
    tls_inspection = False
    discovered_policy_id: str | None = None
    has_inline_rules = False
    inspected_any = False

    if fw_id:
        res = az_json(["network", "firewall", "show", "--ids", fw_id])
        if not res["ok"] or not isinstance(res["data"], dict):
            query_errors["firewall"] = _clean_text(res.get("error") or "unable to read firewall")
        else:
            fw_data = res["data"]
            inspected_any = True
            threat_mode = _prop(fw_data, "threatIntelMode")
            if isinstance(threat_mode, str) and threat_mode.strip():
                evidence["firewall_threat_intel_mode"] = threat_mode.strip()

            if _detect_tls_inspection_in_obj(fw_data):
                tls_inspection = True

            raw_net = _prop(fw_data, "networkRuleCollections")
            raw_app = _prop(fw_data, "applicationRuleCollections")
            if isinstance(raw_net, list) and raw_net:
                net_colls.extend(raw_net)
                has_inline_rules = True
            if isinstance(raw_app, list) and raw_app:
                app_colls.extend(raw_app)
                has_inline_rules = True

            fw_policy_ref = _prop(fw_data, "firewallPolicy")
            if isinstance(fw_policy_ref, dict) and isinstance(fw_policy_ref.get("id"), str):
                discovered_policy_id = fw_policy_ref["id"]

    effective_policy_id = policy_id
    if not effective_policy_id and discovered_policy_id:
        effective_policy_id = _validate_arm_id_field(
            discovered_policy_id, "firewall.firewallPolicy.id", validation_errors
        )

    policy_rules_readable = False
    if effective_policy_id:
        p_res = az_json(["network", "firewall", "policy", "show", "--ids", effective_policy_id])
        if not p_res["ok"] or not isinstance(p_res["data"], dict):
            query_errors["firewall_policy"] = _clean_text(
                p_res.get("error") or "unable to read firewall policy"
            )
        else:
            p_data = p_res["data"]
            inspected_any = True
            threat_mode = _prop(p_data, "threatIntelMode")
            if isinstance(threat_mode, str) and threat_mode.strip() and not evidence.get("firewall_threat_intel_mode"):
                evidence["firewall_threat_intel_mode"] = threat_mode.strip()

            if _detect_tls_inspection_in_obj(p_data):
                tls_inspection = True

            p_net, p_app, policy_rules_readable = _extract_policy_collections(
                p_data, validation_errors, query_errors
            )
            net_colls.extend(p_net)
            app_colls.extend(p_app)

    if not inspected_any:
        return

    evidence["firewall_inspected"] = True

    # Classic firewall with no policy reference is fully readable even if collections are empty.
    rules_evaluated = has_inline_rules or policy_rules_readable or (not effective_policy_id)
    if rules_evaluated:
        missing_fqdns, allowed_fqdns, rule_tls = _evaluate_firewall_fqdns(
            required_fqdns, net_colls, app_colls
        )
        tls_inspection = tls_inspection or rule_tls
        evidence["firewall_allowed_fqdns"] = allowed_fqdns
        evidence["firewall_missing_fqdns"] = missing_fqdns
    else:
        evidence["firewall_rules_unreadable"] = True

    evidence["firewall_tls_inspection_enabled"] = tls_inspection


def _inspect_nsg(
    nsg_id: str,
    required_service_tags: list[str],
    evidence: dict[str, Any],
    query_errors: dict[str, str],
) -> None:
    """Phase 4: inspect NSG outbound rules in priority order against required service tags."""
    res = az_json(["network", "nsg", "show", "--ids", nsg_id])
    if not res["ok"] or not isinstance(res["data"], dict):
        query_errors["nsg"] = _clean_text(res.get("error") or "unable to read NSG")
        return

    data = res["data"]
    evidence["nsg_inspected"] = True
    raw_rules = _prop(data, "securityRules") or []
    if not isinstance(raw_rules, list):
        raw_rules = []

    outbound_rules = [
        r for r in raw_rules
        if isinstance(r, dict) and str(_prop(r, "direction", "") or "").strip().lower() == "outbound"
    ]
    outbound_rules.sort(key=lambda r: _safe_int(_prop(r, "priority")))

    blocking_rules: list[str] = []
    missing_tags: list[str] = []

    for tag in required_service_tags:
        for rule in outbound_rules:
            if not _rule_matches_port_443(rule):
                continue
            dests = _nsg_rule_destinations(rule)
            if not dests or not _nsg_dest_covers_tag(dests, tag):
                continue
            access = str(_prop(rule, "access", "") or "").strip().lower()
            if access == "allow":
                break
            if access == "deny":
                missing_tags.append(tag)
                rname = _clean_text(str(rule.get("name") or "unnamed-rule")).strip()
                prio = _safe_int(_prop(rule, "priority"))
                ports = _prop(rule, "destinationPortRanges") or [_prop(rule, "destinationPortRange", "*")]
                port_str = ",".join(_clean_text(str(p)) for p in ports if p is not None)
                dest_str = ",".join(_clean_text(d) for d in dests)
                desc = f"{rname} (priority {prio}: Deny {dest_str} port {port_str})"
                if desc not in blocking_rules:
                    blocking_rules.append(desc)
                break

    evidence["nsg_blocking_rules"] = blocking_rules
    evidence["missing_service_tags"] = missing_tags


def _inspect_proxy(
    ctx: CheckContext,
    egress_cfg: dict[str, Any],
    evidence: dict[str, Any],
    validation_errors: list[str],
) -> bool:
    """
    Phase 5: inspect explicit proxy config / env vars and audit NO_PROXY bypass coverage.

    Returns True if a proxy configuration was inspected.
    """
    raw_proxy: str | None = None
    proxy_source: str | None = None

    for key in ("proxy_host", "proxy_url"):
        val = egress_cfg.get(key)
        if not _is_placeholder(val):
            if not isinstance(val, str):
                validation_errors.append(f"egress.{key}: must be a string")
                return False
            raw_proxy = val
            proxy_source = f"config:egress.{key}"
            break

    if raw_proxy is None:
        for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            val = os.environ.get(env_key, "").strip()
            if val:
                raw_proxy = val
                proxy_source = f"env:{env_key}"
                break

    if raw_proxy is None:
        return False

    clean_proxy, had_creds, err = _sanitize_proxy_target(raw_proxy)
    if err or not clean_proxy:
        validation_errors.append(f"{proxy_source}: {err or 'invalid proxy value'}")
        return False

    evidence["proxy_configured"] = True
    evidence["proxy_host"] = clean_proxy
    evidence["proxy_source"] = proxy_source
    if had_creds:
        evidence["proxy_credentials_scrubbed"] = True

    no_proxy_entries: list[str] = []
    from_config = proxy_source is not None and proxy_source.startswith("config:")
    if from_config and "no_proxy" in egress_cfg and egress_cfg.get("no_proxy") is not None:
        no_proxy_entries.extend(_parse_no_proxy_entries(egress_cfg.get("no_proxy")))
    else:
        for env_key in ("NO_PROXY", "no_proxy"):
            env_val = os.environ.get(env_key, "")
            if env_val.strip():
                for item in _parse_no_proxy_entries(env_val):
                    if item not in no_proxy_entries:
                        no_proxy_entries.append(item)
        if not from_config and egress_cfg.get("no_proxy") is not None:
            for item in _parse_no_proxy_entries(egress_cfg.get("no_proxy")):
                if item not in no_proxy_entries:
                    no_proxy_entries.append(item)

    evidence["no_proxy_entries"] = no_proxy_entries

    required_suffixes = _derive_required_no_proxy_suffixes(ctx, egress_cfg)
    missing = [s for s in required_suffixes if not _no_proxy_covers(s, no_proxy_entries)]
    evidence["missing_no_proxy_suffixes"] = missing
    return True


# --- Verdict synthesis & messaging ------------------------------------------
def _synthesize_verdict(
    evidence: dict[str, Any],
    validation_errors: list[str],
    query_errors: dict[str, str],
) -> tuple[str, list[str]]:
    findings: list[str] = []

    if evidence.get("udr_blackhole"):
        findings.append("udr_blackhole")
    if evidence.get("nsg_blocking_rules") or evidence.get("missing_service_tags"):
        findings.append("nsg_blocked")
    if evidence.get("firewall_tls_inspection_enabled"):
        findings.append("firewall_tls_inspection")
    if evidence.get("firewall_inspected") and evidence.get("firewall_missing_fqdns"):
        findings.append("firewall_blocked")
    if evidence.get("proxy_configured") and evidence.get("missing_no_proxy_suffixes"):
        findings.append("proxy_no_proxy_gap")

    udr_forced = bool(evidence.get("udr_forced_tunneling"))
    fw_inspected = bool(evidence.get("firewall_inspected"))
    fw_rules_unreadable = bool(evidence.get("firewall_rules_unreadable"))
    missing_bypass = evidence.get("missing_bypass_routes") or []

    if udr_forced and (not fw_inspected or fw_rules_unreadable):
        if missing_bypass:
            findings.append("udr_forced_tunnel_gap")
        else:
            findings.append("partial_visibility")

    no_explicit_outbound = (
        evidence.get("default_outbound_access") is False
        and not evidence.get("nat_gateway_attached")
        and not udr_forced
        and not fw_inspected
        and not evidence.get("udr_blackhole")
    )
    if no_explicit_outbound:
        findings.append("no_explicit_outbound")

    if query_errors or validation_errors or fw_rules_unreadable:
        if "partial_visibility" not in findings:
            findings.append("partial_visibility")

    # Priority order: FAIL conditions first, then WARN conditions, else ok.
    priority_order = (
        "udr_blackhole",
        "nsg_blocked",
        "firewall_tls_inspection",
        "firewall_blocked",
        "proxy_no_proxy_gap",
        "udr_forced_tunnel_gap",
        "udr_and_proxy_egress_gap",
        "no_explicit_outbound",
        "partial_visibility",
    )
    for code in priority_order:
        if code in findings:
            return code, findings
    return "ok", findings


def _status_for_verdict(verdict: str) -> str:
    if verdict in _FAIL_VERDICTS:
        return FAIL
    if verdict in _WARN_VERDICTS:
        return WARN
    if verdict == "ok":
        return PASS
    return WARN


def _build_summary_and_remediation(verdict: str, evidence: dict[str, Any]) -> tuple[str, str]:
    if verdict == "udr_blackhole":
        summary = (
            "Agent subnet route table sends 0.0.0.0/0 to nextHopType=None (blackhole), "
            "dropping all outbound control-plane and service egress."
        )
        remediation = (
            "Replace the 0.0.0.0/0 -> None route with an explicit NAT Gateway, Azure Firewall "
            "VirtualAppliance route with required FQDN allowances, or Internet/service-tag bypass routes."
        )
        return summary, remediation

    if verdict == "nsg_blocked":
        tags = ", ".join(evidence.get("missing_service_tags") or []) or "required service tags"
        rules = "; ".join(evidence.get("nsg_blocking_rules") or [])
        summary = (
            f"NSG outbound rules block required service tags ({tags}) on port 443"
            + (f": {rules}." if rules else ".")
        )
        remediation = (
            "Add higher-priority Outbound Allow rules (lower priority number) on port 443 for "
            f"missing service tags ({tags}) above the Deny rule on the agent subnet NSG."
        )
        return summary, remediation

    if verdict == "firewall_tls_inspection":
        summary = (
            "Azure Firewall / Policy has TLS inspection enabled; TLS MITM inspection breaks "
            "Foundry managed agent control-plane certificate pinning and mTLS flows."
        )
        remediation = (
            "Disable TLS inspection (transportSecurity / terminateTLS) for Foundry, Entra ID, "
            "ARM, and Private Link FQDNs, or route managed agent control-plane tags around inspection."
        )
        return summary, remediation

    if verdict == "firewall_blocked":
        missing = ", ".join(evidence.get("firewall_missing_fqdns") or [])
        summary = (
            f"Azure Firewall rules do not allow required outbound FQDNs: {missing}."
        )
        remediation = (
            f"Add Allow rules on port 443 in Azure Firewall / Policy for missing FQDNs ({missing}) "
            "without enabling TLS inspection on those control-plane endpoints."
        )
        return summary, remediation

    if verdict == "proxy_no_proxy_gap":
        proxy_host = evidence.get("proxy_host") or "configured proxy"
        missing = ", ".join(evidence.get("missing_no_proxy_suffixes") or [])
        summary = (
            f"Explicit proxy ({proxy_host}) is active, but NO_PROXY omits required private "
            f"bypass entries ({missing}); private MCP/APIM or Azure wireserver traffic may hairpin through the proxy."
        )
        remediation = (
            f"Add {missing} to NO_PROXY (and egress.no_proxy) so Azure wireserver (168.63.129.16), "
            "Private Link zones, and private backend/MCP domains bypass the explicit proxy directly."
        )
        return summary, remediation

    if verdict == "udr_and_proxy_egress_gap":
        next_hop = evidence.get("default_route_next_hop_ip") or evidence.get("default_route_next_hop_type") or "NVA"
        missing_bypass = ", ".join(evidence.get("missing_bypass_routes") or [])
        missing_fqdns = ", ".join(evidence.get("firewall_missing_fqdns") or [])
        missing_np = ", ".join(evidence.get("missing_no_proxy_suffixes") or [])
        proxy_host = evidence.get("proxy_host") or "configured proxy"
        parts = [f"Forced tunneling (0.0.0.0/0 -> {next_hop})"]
        if missing_bypass:
            parts.append(f"missing service-tag bypass routes ({missing_bypass})")
        if missing_fqdns:
            parts.append(f"firewall missing required FQDNs ({missing_fqdns})")
        if missing_np:
            parts.append(f"proxy ({proxy_host}) NO_PROXY missing ({missing_np})")
        summary = "Outbound egress gaps detected: " + "; ".join(parts) + "."
        remediation = (
            "Allow required Foundry/Azure FQDNs on the firewall/NVA (or add service-tag bypass routes), "
            "attach an explicit NAT Gateway if defaultOutboundAccess is disabled, and include Private Link "
            "and 168.63.129.16 entries in NO_PROXY."
        )
        return summary, remediation

    if verdict == "udr_forced_tunnel_gap":
        nh_type = evidence.get("default_route_next_hop_type") or "VirtualAppliance"
        nh_ip = evidence.get("default_route_next_hop_ip")
        hop_desc = f"{nh_type} ({nh_ip})" if nh_ip else nh_type
        missing = ", ".join(evidence.get("missing_bypass_routes") or [])
        summary = (
            f"UDR forces 0.0.0.0/0 to {hop_desc} without inspected firewall rules or "
            f"bypass routes for required tags ({missing})."
        )
        remediation = (
            "Configure egress.firewall_id to verify NVA/Firewall FQDN allowances, or add explicit "
            f"service-tag bypass routes ({missing}) on the agent subnet route table."
        )
        return summary, remediation

    if verdict == "no_explicit_outbound":
        summary = (
            "Agent subnet has defaultOutboundAccess=False with no NAT Gateway and no "
            "VirtualAppliance UDR; outbound internet/control-plane egress has no explicit path."
        )
        remediation = (
            "Attach an Azure NAT Gateway to the agent subnet or route 0.0.0.0/0 through a "
            "configured Azure Firewall / NVA with required Foundry FQDN allowances."
        )
        return summary, remediation

    if verdict == "partial_visibility":
        summary = (
            "Outbound egress path could only be partially verified (uninspected NVA/Firewall, "
            "unreadable Azure resource, or invalid optional config input)."
        )
        remediation = (
            "Verify read permissions and configure egress.firewall_id / egress.firewall_policy_id "
            "or fix any validation errors listed in evidence."
        )
        return summary, remediation

    if verdict == "ok":
        summary = (
            "Outbound egress path looks healthy: no blocking NSG/Firewall rules, no blackhole UDR, "
            "explicit outbound posture verified, and NO_PROXY covers required private suffixes."
        )
        return summary, ""

    summary = f"Outbound egress check reported verdict '{verdict}'."
    remediation = "Review evidence details for UDR, Firewall, NSG, subnet, and proxy settings."
    return summary, remediation


def _has_any_egress_input(ctx: CheckContext, egress_cfg: dict[str, Any]) -> bool:
    if not _is_placeholder(ctx.cfg("agent_subnet_id")):
        return True
    for key in (
        "route_table_id",
        "nsg_id",
        "firewall_id",
        "firewall_policy_id",
        "proxy_host",
        "proxy_url",
    ):
        if not _is_placeholder(egress_cfg.get(key)):
            return True
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        if os.environ.get(env_key, "").strip():
            return True
    return False


# --- Entry point -------------------------------------------------------------
def run(ctx: CheckContext) -> CheckResult:
    result = CheckResult(id=CHECK_ID, name=CHECK_NAME, category=CHECK_CATEGORY)

    if ctx.mock:
        override = ctx.mock_for(CHECK_ID)
        m = copy.deepcopy(DEFAULT_MOCK_CHECK8)
        explicit_verdict = False
        if isinstance(override, dict) and override:
            if "verdict" in override and override["verdict"]:
                explicit_verdict = True
            m.update(override)

        # Defensively scrub/strip scheme from proxy_host if provided in custom mock overrides.
        if isinstance(m.get("proxy_host"), str) and m["proxy_host"].strip():
            clean_proxy, _, _ = _sanitize_proxy_target(m["proxy_host"])
            if clean_proxy:
                m["proxy_host"] = clean_proxy
            else:
                m["proxy_host"] = _clean_text(m["proxy_host"])

        if explicit_verdict or not override:
            verdict = str(m.get("verdict") or DEFAULT_MOCK_CHECK8["verdict"])
        else:
            verdict, _ = _synthesize_verdict(m, [], {})
            m["verdict"] = verdict

        result.status = _status_for_verdict(verdict)
        summary, remediation = _build_summary_and_remediation(verdict, m)
        result.summary = _clean_text(summary)
        result.remediation = _clean_text(remediation)
        result.evidence = m
        return result

    raw_egress = ctx.cfg("egress")
    validation_errors: list[str] = []
    if raw_egress is None:
        egress_cfg: dict[str, Any] = {}
    elif isinstance(raw_egress, dict):
        egress_cfg = raw_egress
    else:
        validation_errors.append("egress: must be a JSON object")
        egress_cfg = {}

    if not validation_errors and not _has_any_egress_input(ctx, egress_cfg):
        result.status = SKIPPED
        result.summary = (
            "Skipped outbound egress check: no agent_subnet_id, egress config, or proxy "
            "environment variables provided."
        )
        result.remediation = (
            "Provide agent_subnet_id and/or optional egress keys in config.json "
            "(route_table_id, nsg_id, firewall_id, firewall_policy_id, proxy_host, "
            "no_proxy, required_fqdns, required_service_tags; use scheme-free host:port values)."
        )
        result.evidence = {"verdict": "skipped_unconfigured"}
        return result

    evidence: dict[str, Any] = {
        "udr_forced_tunneling": False,
        "default_route_next_hop_type": None,
        "default_route_next_hop_ip": None,
        "missing_bypass_routes": [],
        "firewall_inspected": False,
        "firewall_missing_fqdns": [],
        "firewall_tls_inspection_enabled": False,
        "nsg_blocking_rules": [],
        "missing_service_tags": [],
        "nat_gateway_attached": None,
        "default_outbound_access": None,
        "proxy_configured": False,
        "proxy_host": None,
        "missing_no_proxy_suffixes": [],
        "verdict": "",
    }
    query_errors: dict[str, str] = {}

    # Validate all user-supplied ARM IDs BEFORE invoking any az command.
    subnet_id = _validate_arm_id_field(
        ctx.cfg("agent_subnet_id"), "agent_subnet_id", validation_errors
    )
    rt_id = _validate_arm_id_field(
        egress_cfg.get("route_table_id"), "egress.route_table_id", validation_errors
    )
    nsg_id = _validate_arm_id_field(
        egress_cfg.get("nsg_id"), "egress.nsg_id", validation_errors
    )
    fw_id = _validate_arm_id_field(
        egress_cfg.get("firewall_id"), "egress.firewall_id", validation_errors
    )
    fw_policy_id = _validate_arm_id_field(
        egress_cfg.get("firewall_policy_id"), "egress.firewall_policy_id", validation_errors
    )

    required_fqdns = _resolve_required_fqdns(egress_cfg, validation_errors)
    required_service_tags = _resolve_required_service_tags(egress_cfg, validation_errors)
    bypass_tags = _resolve_bypass_tags(egress_cfg, required_service_tags)

    # Phase 1: Agent Subnet Metadata
    discovered_rt: str | None = None
    discovered_nsg: str | None = None
    if subnet_id:
        discovered_rt, discovered_nsg = _inspect_subnet(subnet_id, evidence, query_errors)

    # Phase 2: UDR / Route Table
    effective_rt_id = rt_id
    if not effective_rt_id and discovered_rt:
        effective_rt_id = _validate_arm_id_field(
            discovered_rt, "subnet.routeTable.id", validation_errors
        )
    if effective_rt_id:
        _inspect_udr(effective_rt_id, bypass_tags, evidence, query_errors)

    # Phase 3: Azure Firewall / Firewall Policy
    if fw_id or fw_policy_id:
        _inspect_firewall(
            fw_id, fw_policy_id, required_fqdns, evidence, validation_errors, query_errors
        )

    # Phase 4: NSG Outbound Rules
    effective_nsg_id = nsg_id
    if not effective_nsg_id and discovered_nsg:
        effective_nsg_id = _validate_arm_id_field(
            discovered_nsg, "subnet.networkSecurityGroup.id", validation_errors
        )
    if effective_nsg_id:
        _inspect_nsg(effective_nsg_id, required_service_tags, evidence, query_errors)

    # Phase 5: Explicit Proxy & NO_PROXY Bypass Audit
    proxy_inspected = _inspect_proxy(ctx, egress_cfg, evidence, validation_errors)

    if validation_errors:
        evidence["validation_errors"] = validation_errors
    if query_errors:
        evidence["query_errors"] = query_errors

    any_phase_succeeded = any((
        evidence.get("subnet_inspected"),
        evidence.get("udr_inspected"),
        evidence.get("firewall_inspected"),
        evidence.get("nsg_inspected"),
        proxy_inspected,
    ))

    if not any_phase_succeeded:
        if validation_errors:
            evidence["verdict"] = "invalid_config"
            result.status = SKIPPED
            result.summary = _clean_text(
                "Skipped outbound egress check: provided egress/subnet inputs failed validation "
                f"({'; '.join(validation_errors)})."
            )
            result.remediation = (
                "Fix invalid ARM resource IDs or proxy settings in config.json before rerunning "
                "(ARM IDs must match /subscriptions/<sub-id>/... without leading '-' or spaces)."
            )
        else:
            evidence["verdict"] = "unavailable"
            err_summary = "; ".join(f"{k}: {v}" for k, v in query_errors.items())
            result.status = SKIPPED
            result.summary = _clean_text(
                f"Skipped outbound egress check: could not query Azure resources ({err_summary})."
            )
            result.remediation = (
                "Ensure Azure CLI (az) is installed, authenticated, and granted Reader access "
                "on the agent subnet, route table, NSG, and firewall."
            )
        result.evidence = evidence
        return result

    verdict, findings = _synthesize_verdict(evidence, validation_errors, query_errors)
    evidence["verdict"] = verdict
    if findings:
        evidence["findings"] = findings

    result.status = _status_for_verdict(verdict)
    summary, remediation = _build_summary_and_remediation(verdict, evidence)
    result.summary = _clean_text(summary)
    result.remediation = _clean_text(remediation)
    result.evidence = evidence
    return result
