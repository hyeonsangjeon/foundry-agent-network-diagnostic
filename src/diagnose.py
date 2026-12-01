#!/usr/bin/env python3
"""
foundry-agent-network-diagnostic — entrypoint.

Runs up to 8 read-only checks against a Foundry Agent BYO VNet environment (private
APIM resolution/reachability/topology/logs, private MCP endpoint readiness, and agent
subnet outbound egress posture), synthesizes root-cause findings, and writes a
self-contained HTML dashboard + JSON report (or emits pure redacted JSON to stdout).

Usage:
  python src/diagnose.py --config config.json
  python src/diagnose.py --config config.sample.json --mock         # demo, no Azure needed
  python src/diagnose.py --mock --json                              # pure redacted JSON on stdout
  python src/diagnose.py --config config.json --checks 1,2,4,7,8    # run a subset

This tool is READ-ONLY: it never creates, updates, or deletes any Azure resource.
"""

from __future__ import annotations

import argparse
import copy
import os
import sys
from typing import Any

# Make 'src' importable whether run as 'python src/diagnose.py' or as a module.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.checks import (  # noqa: E402
    check1_resolution,
    check2_reachability,
    check3_connection,
    check4_topology_diff,
    check5_dns_query,
    check6_apim_log,
    check7_private_mcp,
    check8_outbound_egress,
)
from src.checks.common import CheckContext, utc_now_iso  # noqa: E402
from src.checks.mock_data import (  # noqa: E402
    MOCK_BACKEND_FQDN,
    MOCK_EXPECTED_VIP,
    MOCK_MCP_EXPECTED_IP,
    MOCK_MCP_HOST,
    MOCK_PROXY_HOST,
    MOCK_SCENARIO,
)
from src.config_loader import ConfigError, load_config  # noqa: E402
from src.redaction import redact_report, redact_text  # noqa: E402
from src.report.html_renderer import write_html  # noqa: E402
from src.report.json_writer import format_json, write_json  # noqa: E402

VERSION = "1.2.0"
SCHEMA_VERSION = "2.0"

# Ordered registry: check number -> module.
CHECKS = [
    (1, check1_resolution),
    (2, check2_reachability),
    (3, check3_connection),
    (4, check4_topology_diff),
    (5, check5_dns_query),
    (6, check6_apim_log),
    (7, check7_private_mcp),
    (8, check8_outbound_egress),
]

CHECK_METADATA: list[dict[str, Any]] = [
    {
        "number": 1,
        "id": check1_resolution.CHECK_ID,
        "name": check1_resolution.CHECK_NAME,
        "category": "dns",
        "description": (
            "Verifies baseline hostname resolution of backend_fqdn from the VNet VM "
            "against expected_private_vip."
        ),
        "requires_azure_cli": False,
        "optional_config_keys": [],
        "read_only_permissions": [
            "Local DNS resolution (socket / dig / nslookup)",
            "Read /etc/resolv.conf",
        ],
    },
    {
        "number": 2,
        "id": check2_reachability.CHECK_ID,
        "name": check2_reachability.CHECK_NAME,
        "category": "reachability",
        "description": (
            "Verifies TCP:443 connectivity and TLS SNI handshake to the backend private "
            "VIP from inside the VNet."
        ),
        "requires_azure_cli": False,
        "optional_config_keys": [],
        "read_only_permissions": [
            "Outbound TCP/TLS socket probe on port 443",
        ],
    },
    {
        "number": 3,
        "id": check3_connection.CHECK_ID,
        "name": check3_connection.CHECK_NAME,
        "category": "topology",
        "description": (
            "Checks Foundry gateway connection category (ApiManagement vs ModelGateway) "
            "and agent subnet delegation (Microsoft.App/environments)."
        ),
        "requires_azure_cli": True,
        "optional_config_keys": ["agent_subnet_id"],
        "read_only_permissions": [
            "Microsoft.CognitiveServices/accounts/connections/read",
            "Microsoft.Network/virtualNetworks/subnets/read",
        ],
    },
    {
        "number": 4,
        "id": check4_topology_diff.CHECK_ID,
        "name": check4_topology_diff.CHECK_NAME,
        "category": "topology",
        "description": (
            "Compares APIM exposure, DNS zone, connection category, agent subnet "
            "delegation, and DNS zone link against the official Template 16 pattern."
        ),
        "requires_azure_cli": False,
        "optional_config_keys": ["apim_mode", "agent_subnet_id"],
        "read_only_permissions": [
            "None (derived from config and Check 3 evidence)",
        ],
    },
    {
        "number": 5,
        "id": check5_dns_query.CHECK_ID,
        "name": check5_dns_query.CHECK_NAME,
        "category": "dns",
        "description": (
            "Queries DNS resolver logs to determine whether a query for backend_fqdn "
            "arrived, returned NXDOMAIN/timeout, or answered normally yet failed."
        ),
        "requires_azure_cli": True,
        "optional_config_keys": ["dns_resolver_log"],
        "read_only_permissions": [
            "Microsoft.OperationalInsights/workspaces/query/read",
        ],
    },
    {
        "number": 6,
        "id": check6_apim_log.CHECK_ID,
        "name": check6_apim_log.CHECK_NAME,
        "category": "logs",
        "description": (
            "Queries APIM gateway request logs to corroborate whether traffic reached "
            "APIM during the failure window."
        ),
        "requires_azure_cli": True,
        "optional_config_keys": ["apim_gateway_log", "apim_resource_id"],
        "read_only_permissions": [
            "Microsoft.OperationalInsights/workspaces/query/read",
        ],
    },
    {
        "number": 7,
        "id": check7_private_mcp.CHECK_ID,
        "name": check7_private_mcp.CHECK_NAME,
        "category": "private_mcp",
        "description": (
            "Audits private MCP server endpoint DNS (split-horizon public-IP leak), "
            "Private Endpoint approval state, TLS certificate trust/SNI/expiry, and NSG rules."
        ),
        "requires_azure_cli": False,
        "optional_config_keys": ["private_mcp", "pe_subnet_id", "agent_subnet_id"],
        "read_only_permissions": [
            "Local DNS lookup and passive TCP/TLS handshake",
            "Microsoft.Network/privateEndpoints/read (optional)",
            "Microsoft.Network/networkSecurityGroups/read (optional)",
        ],
    },
    {
        "number": 8,
        "id": check8_outbound_egress.CHECK_ID,
        "name": check8_outbound_egress.CHECK_NAME,
        "category": "outbound_egress",
        "description": (
            "Audits agent subnet outbound egress posture: defaultOutboundAccess, UDR "
            "forced tunneling, Azure Firewall FQDN/TLS rules, NSG outbound tags, and proxy NO_PROXY."
        ),
        "requires_azure_cli": True,
        "optional_config_keys": ["agent_subnet_id", "egress"],
        "read_only_permissions": [
            "Microsoft.Network/virtualNetworks/subnets/read",
            "Microsoft.Network/routeTables/read",
            "Microsoft.Network/networkSecurityGroups/read",
            "Microsoft.Network/azureFirewalls/read",
            "Microsoft.Network/firewallPolicies/read",
        ],
    },
]

_CHECK_CATEGORY_BY_NUM: dict[int, str] = {
    entry["number"]: entry["category"] for entry in CHECK_METADATA
}

_VERDICT_MAP = {
    "no_query": (
        "DNS query never reached your resolver — the managed agent path appears to bypass this VNet DNS path",
        "No query for the backend FQDN was observed at the resolver during the agent call. "
        "Direction: platform supportability. Marked needs-verification — this does not prove "
        "the Data Proxy never consults this VNet's DNS; it shows none arrived in this window.",
    ),
    "nxdomain_or_timeout": (
        "DNS query reached the resolver but failed (NXDOMAIN/timeout) — a DNS zone-link / forwarding issue",
        "The query arrived but did not resolve. Direction: environment configuration — link the "
        "backend's private DNS zone to the resolver path and verify conditional forwarding.",
    ),
    "answered_but_failed": (
        "DNS resolved correctly yet the agent call still failed — platform cache or an alternate resolver path",
        "A normal A record was returned but the call failed anyway. Direction: platform "
        "(needs verification). Capture timing and compare against the APIM log.",
    ),
}

_CHECK7_LAYER_MAP = {
    "public_ip_leak": "private_mcp_dns_split_horizon",
    "dns_resolution_failed": "private_mcp_dns_resolution",
    "private_dns_mismatch": "private_mcp_dns_record",
    "pe_not_approved": "private_endpoint_approval",
    "tls_untrusted_or_mismatch": "private_mcp_tls_certificate",
    "cert_expiring_soon": "private_mcp_tls_certificate",
    "nsg_blocked": "private_mcp_nsg_rules",
    "tcp_unreachable": "private_mcp_network_path",
    "invalid_config": "private_mcp_configuration",
}

_CHECK8_LAYER_MAP = {
    "udr_blackhole": "agent_subnet_udr_routing",
    "udr_forced_tunnel_gap": "agent_subnet_udr_routing",
    "udr_and_proxy_egress_gap": "agent_subnet_egress_udr_and_proxy",
    "firewall_blocked": "egress_azure_firewall_rules",
    "firewall_tls_inspection": "egress_azure_firewall_tls",
    "nsg_blocked": "agent_subnet_nsg_outbound",
    "proxy_no_proxy_gap": "explicit_proxy_no_proxy",
    "no_explicit_outbound": "agent_subnet_outbound_nat",
    "partial_visibility": "agent_subnet_outbound_visibility",
}


def _mock_config_defaults() -> dict[str, Any]:
    return {
        "region": "<your-azure-region>",
        "foundry_account": "contoso-foundry",
        "foundry_project": "contoso-project",
        "backend_fqdn": MOCK_BACKEND_FQDN,
        "expected_private_vip": MOCK_EXPECTED_VIP,
        "apim_mode": "internal",
        "private_mcp": {
            "endpoint_host": MOCK_MCP_HOST,
            "port": 443,
            "path": "/mcp",
            "expected_private_ip": MOCK_MCP_EXPECTED_IP,
            "private_dns_zone": "privatelink.azure-api.net",
        },
        "egress": {
            "proxy_host": MOCK_PROXY_HOST,
            "no_proxy": ["localhost", "127.0.0.1", "168.63.129.16"],
            "required_fqdns": [
                "login.microsoftonline.com",
                "management.azure.com",
                "mcr.microsoft.com",
            ],
            "required_service_tags": [
                "AzureActiveDirectory",
                "AzureResourceManager",
                "Storage",
                "AzureMonitor",
            ],
        },
    }


def parse_checks(spec: str | None) -> list[int]:
    """Parse a comma-separated list of check numbers dynamically against CHECKS."""
    valid = {n for n, _ in CHECKS}
    all_nums = [n for n, _ in CHECKS]
    if not spec:
        return all_nums
    out: list[int] = []
    seen: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if part.isdigit():
            num = int(part)
            if num in valid and num not in seen:
                out.append(num)
                seen.add(num)
    return out or all_nums


def _result_attr(res: Any, key: str, default: Any = None) -> Any:
    if res is None:
        return default
    if isinstance(res, dict):
        return res.get(key, default)
    return getattr(res, key, default)


def build_summary(counts: dict[str, int], total: int) -> dict[str, Any]:
    """Build the structured v2.0 summary block from status counts."""
    pass_count = counts.get("PASS", 0)
    warn_count = counts.get("WARN", 0)
    fail_count = counts.get("FAIL", 0)
    skipped_count = counts.get("SKIPPED", 0)
    info_count = counts.get("INFO", 0)

    if fail_count > 0:
        overall = "FAIL"
    elif warn_count > 0:
        overall = "DEGRADED"
    elif pass_count > 0:
        overall = "HEALTHY"
    else:
        overall = "INCONCLUSIVE"

    return {
        "total": total,
        "pass": pass_count,
        "warn": warn_count,
        "fail": fail_count,
        "skipped": skipped_count,
        "info": info_count,
        "overall_status": overall,
    }


def build_verdict(results_by_id: dict) -> dict:
    c5 = results_by_id.get("check5")
    c6 = results_by_id.get("check6")

    c5_ev = _result_attr(c5, "evidence", {}) or {}
    code = c5_ev.get("verdict") if c5 else None
    headline, detail = _VERDICT_MAP.get(
        code,
        (
            "Undetermined — provide a DNS resolver log or manual input for Check 5",
            "Check 5 could not observe DNS resolver activity. Re-run with dns_resolver_log "
            "configured, or use the manual fallback described in the report.",
        ),
    )

    c6_status = _result_attr(c6, "status")
    if c6 is None:
        corroboration = "Check 6 (APIM log) was not run."
    elif c6_status == "FAIL":
        corroboration = "Check 6 corroborates: no request reached APIM in the window — the break is before the backend."
    elif c6_status == "INFO":
        corroboration = "Check 6: a request DID reach APIM — reconsider the DNS hypothesis; the break may be at/after APIM."
    else:
        corroboration = "Check 6 unavailable (APIM log not provided) — corroborate manually."

    direction = "platform" if code in ("no_query", "answered_but_failed") else (
        "configuration" if code == "nxdomain_or_timeout" else "unknown"
    )
    return {"direction": direction, "headline": headline, "detail": detail, "corroboration": corroboration}


def _collect_recommended_actions(results_by_id: dict[str, Any]) -> list[str]:
    """Gather deduplicated remediation actions ordered by severity (FAIL -> WARN -> SKIPPED)."""
    ordered_statuses = ("FAIL", "WARN")
    actions: list[str] = []
    seen: set[str] = set()

    for target_status in ordered_statuses:
        for _, module in CHECKS:
            res = results_by_id.get(module.CHECK_ID)
            if res is None or _result_attr(res, "status") != target_status:
                continue
            rem = str(_result_attr(res, "remediation", "") or "").strip()
            if rem and rem not in seen:
                actions.append(rem)
                seen.add(rem)

    if not actions:
        for _, module in CHECKS:
            res = results_by_id.get(module.CHECK_ID)
            if res is None:
                continue
            rem = str(_result_attr(res, "remediation", "") or "").strip()
            if rem and rem not in seen:
                actions.append(rem)
                seen.add(rem)

    return actions


def _finding_note(label: str, res: Any) -> str | None:
    if res is None:
        return None
    status = _result_attr(res, "status")
    if status not in ("FAIL", "WARN"):
        return None
    ev = _result_attr(res, "evidence", {}) or {}
    sub_verdict = ev.get("verdict")
    summary = str(_result_attr(res, "summary", "") or "").strip()
    tag = f"{status}/{sub_verdict}" if sub_verdict else str(status)
    return f"{label} [{tag}]: {summary}"


def build_root_cause(results_by_id: dict[str, Any], verdict: dict[str, Any]) -> dict[str, Any]:
    """
    Synthesize structured v2.0 root-cause metadata across all executed checks.

    Combines the Check 5/6 DNS/APIM verdict with Check 7 (private MCP) and
    Check 8 (outbound egress) findings so both full 8-check runs and targeted
    subsets (for example ``--checks 7,8``) produce actionable root-cause output.
    """
    c1 = results_by_id.get("check1")
    c2 = results_by_id.get("check2")
    c4 = results_by_id.get("check4")
    c5 = results_by_id.get("check5")
    c6 = results_by_id.get("check6")
    c7 = results_by_id.get("check7")
    c8 = results_by_id.get("check8")

    c5_ev = _result_attr(c5, "evidence", {}) or {}
    c5_code = c5_ev.get("verdict") if c5 else None
    c6_status = _result_attr(c6, "status")

    c7_status = _result_attr(c7, "status")
    c7_ev = _result_attr(c7, "evidence", {}) or {}
    c7_verdict = str(c7_ev.get("verdict") or "")

    c8_status = _result_attr(c8, "status")
    c8_ev = _result_attr(c8, "evidence", {}) or {}
    c8_verdict = str(c8_ev.get("verdict") or "")

    actions = _collect_recommended_actions(results_by_id)

    # 1. Primary Check 5/6 DNS/APIM root-cause verdict when available.
    if c5_code in _VERDICT_MAP:
        if c5_code == "no_query":
            category = "dns_platform_path"
            confidence = "high" if c6_status == "FAIL" else "medium"
            suspected_layer = "managed_agent_dns_resolver"
        elif c5_code == "nxdomain_or_timeout":
            category = "dns_zone_forwarding"
            confidence = "medium" if c6_status == "INFO" else "high"
            suspected_layer = "private_dns_zone_or_forwarding"
        else:  # answered_but_failed
            category = "platform_dns_cache_or_alt_resolver"
            confidence = "medium"
            suspected_layer = "managed_agent_dns_cache_or_backend"

        corroboration_parts = [verdict.get("corroboration", "")]
        for label, res in (("Check 7 (private MCP)", c7), ("Check 8 (outbound egress)", c8)):
            note = _finding_note(label, res)
            if note:
                corroboration_parts.append(note)

        return {
            "direction": verdict.get("direction", "unknown"),
            "category": category,
            "confidence": confidence,
            "headline": verdict.get("headline", ""),
            "detail": verdict.get("detail", ""),
            "corroboration": " ".join(p for p in corroboration_parts if p),
            "suspected_layer": suspected_layer,
            "recommended_actions": actions,
        }

    # 2. Check 7 / Check 8 findings when Check 5 was not run or undetermined.
    c7_issue = c7 is not None and c7_status in ("FAIL", "WARN")
    c8_issue = c8 is not None and c8_status in ("FAIL", "WARN")

    if c7_issue and (c7_status == "FAIL" or c8_status != "FAIL"):
        corroboration_parts: list[str] = []
        c8_note = _finding_note("Check 8 (outbound egress)", c8)
        if c8_note:
            corroboration_parts.append(c8_note)
        elif c8 is not None:
            corroboration_parts.append(f"Check 8 (outbound egress) reported {c8_status}.")
        else:
            corroboration_parts.append("Check 5/6 were not run; diagnosis is based on private MCP findings.")

        detail = (
            f"Private MCP readiness check reported {c7_status} ({c7_verdict or 'issue'}). "
            f"{_result_attr(c7, 'summary', '')}"
        ).strip()
        return {
            "direction": "configuration",
            "category": "private_mcp",
            "confidence": "high" if c7_status == "FAIL" else "medium",
            "headline": str(_result_attr(c7, "summary", "") or "Private MCP endpoint readiness issue detected."),
            "detail": detail,
            "corroboration": " ".join(corroboration_parts),
            "suspected_layer": _CHECK7_LAYER_MAP.get(c7_verdict, "private_mcp_endpoint"),
            "recommended_actions": actions,
        }

    if c8_issue:
        corroboration_parts = []
        c7_note = _finding_note("Check 7 (private MCP)", c7)
        if c7_note:
            corroboration_parts.append(c7_note)
        elif c7 is not None:
            corroboration_parts.append(f"Check 7 (private MCP) reported {c7_status}.")
        else:
            corroboration_parts.append("Check 5/6 were not run; diagnosis is based on outbound egress findings.")

        detail = (
            f"Outbound egress readiness check reported {c8_status} ({c8_verdict or 'issue'}). "
            f"{_result_attr(c8, 'summary', '')}"
        ).strip()
        return {
            "direction": "configuration",
            "category": "outbound_egress",
            "confidence": "high" if c8_status == "FAIL" else "medium",
            "headline": str(_result_attr(c8, "summary", "") or "Agent subnet outbound egress issue detected."),
            "detail": detail,
            "corroboration": " ".join(corroboration_parts),
            "suspected_layer": _CHECK8_LAYER_MAP.get(c8_verdict, "agent_subnet_outbound_egress"),
            "recommended_actions": actions,
        }

    # 3. Baseline VM DNS / reachability / topology fallbacks when Checks 5/7/8 did not flag.
    if c1 is not None and _result_attr(c1, "status") == "FAIL":
        return {
            "direction": "configuration",
            "category": "vnet_dns_resolution",
            "confidence": "high",
            "headline": str(_result_attr(c1, "summary", "")),
            "detail": "VM baseline hostname resolution failed inside the VNet; resolve VNet DNS first.",
            "corroboration": verdict.get("corroboration", ""),
            "suspected_layer": "vnet_dns_baseline",
            "recommended_actions": actions,
        }

    if c2 is not None and _result_attr(c2, "status") == "FAIL":
        return {
            "direction": "configuration",
            "category": "backend_reachability",
            "confidence": "high",
            "headline": str(_result_attr(c2, "summary", "")),
            "detail": "TCP/TLS connectivity from the VNet VM to the backend VIP failed.",
            "corroboration": verdict.get("corroboration", ""),
            "suspected_layer": "vnet_backend_tcp_tls",
            "recommended_actions": actions,
        }

    if c4 is not None and _result_attr(c4, "status") == "WARN":
        return {
            "direction": "configuration",
            "category": "topology_divergence",
            "confidence": "medium",
            "headline": str(_result_attr(c4, "summary", "")),
            "detail": (
                "Observed topology diverges from the official Template 16 private-APIM reference "
                "pattern; confirm resolver activity with Check 5/6."
            ),
            "corroboration": verdict.get("corroboration", ""),
            "suspected_layer": "apim_private_topology",
            "recommended_actions": actions,
        }

    # 4. All executed checks healthy.
    statuses = [_result_attr(r, "status") for r in results_by_id.values()]
    if statuses and all(s in ("PASS", "INFO") for s in statuses) and "PASS" in statuses:
        return {
            "direction": "none",
            "category": "healthy",
            "confidence": "high",
            "headline": "All executed diagnostic checks passed with no detected network issues.",
            "detail": "Executed checks observed healthy DNS, reachability, MCP, or egress posture.",
            "corroboration": "No FAIL or WARN signals were reported across executed checks.",
            "suspected_layer": "none",
            "recommended_actions": actions,
        }

    # 5. Undetermined fallback.
    return {
        "direction": verdict.get("direction", "unknown"),
        "category": "undetermined",
        "confidence": "low",
        "headline": verdict.get("headline", "Undetermined"),
        "detail": verdict.get("detail", ""),
        "corroboration": verdict.get("corroboration", ""),
        "suspected_layer": "unknown",
        "recommended_actions": actions,
    }


def build_support_block(report: dict[str, Any]) -> str:
    cs = report.get("config_summary", {})
    verdict = report.get("verdict", {})
    root_cause = report.get("root_cause")
    lines = [
        "Foundry Agent Network Diagnostic — Support Case Summary",
        f"Generated (UTC): {report['generated_utc']}",
        f"Tool version: {report['version']}  |  Mode: {report['mode']}",
        "",
        "Environment (placeholders shown if values were not provided):",
        f"  Region:                  {cs.get('region','-')}",
        f"  Foundry account/project: {cs.get('foundry_account','-')} / {cs.get('foundry_project','-')}",
        f"  Backend FQDN:            {cs.get('backend_fqdn','-')}",
        f"  Expected private VIP:    {cs.get('expected_private_vip','-')}",
        f"  APIM mode:               {cs.get('apim_mode','-')}",
        "",
        f"Root-cause verdict: {verdict.get('headline', '-')}",
        f"  {verdict.get('detail', '')}",
        f"  {verdict.get('corroboration', '')}",
    ]
    if isinstance(root_cause, dict) and root_cause.get("suspected_layer"):
        lines.append(
            f"  Suspected layer: {root_cause['suspected_layer']} "
            f"(category={root_cause.get('category', '-')}, confidence={root_cause.get('confidence', '-')})"
        )
    lines += [
        "",
        "Check results:",
    ]
    for c in report.get("checks", []):
        lines.append(f"  [{c['status']:^7}] {c['name']}: {c['summary']}")
    lines += [
        "",
        "Notes:",
        "  - This tool is READ-ONLY; no Azure resources were created/modified/deleted.",
        "  - Items marked 'needs verification' are not asserted as fact.",
        "  - See docs/SUPPORT_CASE_GUIDE.md for what to include in an MS support case.",
    ]
    return "\n".join(lines)


def run_diagnostic(
    config: dict[str, Any] | None,
    *,
    mock: bool = False,
    checks: list[int] | None = None,
    redact: bool = True,
) -> dict[str, Any]:
    """
    Execute the selected read-only diagnostic checks and return a schema v2.0 report dict.

    Credentials, tokens, SAS signatures, and subscription/tenant IDs are ALWAYS scrubbed.
    When ``redact=True``, private IPs, privatelink hostnames, and ARM resource names are
    also masked across the entire report (including ``support_block``).
    """
    effective_config: dict[str, Any] = copy.deepcopy(config) if config else {}
    if mock:
        defaults = _mock_config_defaults()
        for key in (
            "foundry_account",
            "foundry_project",
            "backend_fqdn",
            "expected_private_vip",
            "apim_mode",
        ):
            effective_config[key] = defaults[key]
        if not effective_config.get("region") or "<" in str(effective_config.get("region")):
            effective_config["region"] = defaults["region"]
        if not effective_config.get("private_mcp"):
            effective_config["private_mcp"] = copy.deepcopy(defaults["private_mcp"])
        if not effective_config.get("egress"):
            effective_config["egress"] = copy.deepcopy(defaults["egress"])

    ctx = CheckContext(config=effective_config, mock=mock, mock_data=MOCK_SCENARIO)

    valid_nums = {n for n, _ in CHECKS}
    if checks is None:
        selected = [n for n, _ in CHECKS]
    else:
        selected = [n for n in checks if n in valid_nums]
        if not selected:
            selected = [n for n, _ in CHECKS]
    selected_set = set(selected)

    results = []
    results_by_id = {}
    for number, module in CHECKS:
        if number not in selected_set:
            continue
        result = module.run(ctx)
        if not result.category:
            result.category = _CHECK_CATEGORY_BY_NUM.get(number, "general")
        results.append(result)
        results_by_id[result.id] = result
        ctx.prior[result.id] = result.evidence  # let later checks reuse evidence

    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1

    generated_ts = utc_now_iso()
    verdict = build_verdict(results_by_id)
    root_cause = build_root_cause(results_by_id, verdict)
    if "check5" not in results_by_id and root_cause.get("direction") != "unknown":
        verdict = {
            "direction": root_cause["direction"],
            "headline": root_cause["headline"],
            "detail": root_cause["detail"],
            "corroboration": root_cause["corroboration"],
        }

    config_summary: dict[str, Any] = {
        "region": effective_config.get("region"),
        "foundry_account": effective_config.get("foundry_account"),
        "foundry_project": effective_config.get("foundry_project"),
        "backend_fqdn": effective_config.get("backend_fqdn"),
        "expected_private_vip": effective_config.get("expected_private_vip"),
        "apim_mode": effective_config.get("apim_mode"),
    }
    if effective_config.get("subscription_id"):
        config_summary["subscription_id"] = effective_config["subscription_id"]
    if effective_config.get("tenant_id"):
        config_summary["tenant_id"] = effective_config["tenant_id"]

    raw_report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "tool": "foundry-agent-network-diagnostic",
        "version": VERSION,
        "generated_utc": generated_ts,
        "generated_at": generated_ts,
        "mode": "mock" if mock else "live",
        "read_only": True,
        "redacted": bool(redact),
        "config_summary": config_summary,
        "summary_counts": counts,
        "summary": build_summary(counts, len(results)),
        "checks": [r.to_dict() for r in results],
        "verdict": verdict,
        "root_cause": root_cause,
    }

    report = redact_report(raw_report, mask_private=redact)
    report["support_block"] = redact_text(build_support_block(report), mask_private=redact)
    return report


_CONSOLE_COLOR = {
    "PASS": "\033[32m", "WARN": "\033[33m", "FAIL": "\033[31m",
    "SKIPPED": "\033[90m", "INFO": "\033[36m",
}
_RESET = "\033[0m"


def print_console(report: dict[str, Any], color: bool) -> None:
    def paint(status: str) -> str:
        if not color:
            return f"[{status}]"
        return f"{_CONSOLE_COLOR.get(status,'')}[{status}]{_RESET}"

    print("\nFoundry Agent Network Diagnostic")
    print(f"  mode={report['mode']}  generated={report['generated_utc']}  v{report['version']}")
    print("-" * 72)
    for c in report["checks"]:
        print(f"  {paint(c['status']):>16}  {c['name']}")
        print(f"                    {c['summary']}")
    print("-" * 72)
    counts = report["summary_counts"]
    print("  " + "  ".join(f"{k}={counts.get(k,0)}" for k in ("PASS", "WARN", "FAIL", "SKIPPED", "INFO")))
    print(f"\n  VERDICT: {report['verdict']['headline']}")
    print(f"           {report['verdict']['corroboration']}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="diagnose.py",
        description="Read-only diagnostic for the Foundry Agent private network path (BYO VNet + private APIM, MCP, egress).",
    )
    parser.add_argument("--config", default="config.json", help="Path to config JSON (default: config.json).")
    parser.add_argument("--mock", action="store_true", help="Run with built-in mock data (no Azure/network needed).")
    parser.add_argument("--checks", default=None, help="Comma-separated subset, e.g. '1,2,4,7,8' (default: all).")
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Directory for report.html / report.json (default: cwd in console mode; omitted in --json mode unless specified).",
    )
    parser.add_argument("--no-color", action="store_true", help="Disable colored console output.")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit a single pure JSON report to stdout (defaults to --redact; skips file writes unless --out-dir is given).",
    )
    redact_group = parser.add_mutually_exclusive_group()
    redact_group.add_argument(
        "--redact",
        dest="redact",
        action="store_true",
        help="Mask private IPs, privatelink hostnames, and ARM names (default in --json mode).",
    )
    redact_group.add_argument(
        "--no-redact",
        dest="redact",
        action="store_false",
        help="Keep private IPs/hostnames unmasked (secrets and subscription/tenant IDs are still scrubbed).",
    )
    parser.set_defaults(redact=None)
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Suppress writing report.html and report.json to disk.",
    )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config, mock=args.mock)
    except ConfigError as exc:
        print(f"\n[config error]\n{exc}\n", file=sys.stderr)
        return 2

    effective_redact = (True if args.json else False) if args.redact is None else bool(args.redact)
    selected = parse_checks(args.checks)
    report = run_diagnostic(config, mock=args.mock, checks=selected, redact=effective_redact)

    should_write = (not args.no_write) and (not args.json or args.out_dir is not None)
    html_path = ""
    json_path = ""
    if should_write:
        out_dir = args.out_dir if args.out_dir is not None else "."
        os.makedirs(out_dir, exist_ok=True)
        html_path = write_html(report, os.path.join(out_dir, "report.html"))
        json_path = write_json(report, os.path.join(out_dir, "report.json"))

    if args.json:
        sys.stdout.write(format_json(report))
        return 0

    print_console(report, color=not args.no_color)
    if should_write:
        print(f"  Wrote: {html_path}")
        print(f"  Wrote: {json_path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
