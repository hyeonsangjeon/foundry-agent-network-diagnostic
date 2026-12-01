"""
Config loading + validation.

Reads a JSON config (default ``config.json``), strips documentation-only keys (those
starting with ``_``), and validates required fields with friendly, actionable errors.

In mock mode validation is relaxed: the sample placeholders are accepted so the demo runs
with no real values.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from typing import Any

from src.checks.common import (
    InputValidationError,
    parse_endpoint_target,
    validate_azure_resource_id,
    validate_cli_arg,
    validate_hostname,
    validate_port,
    validate_workspace_id,
)

REQUIRED_FIELDS = [
    "subscription_id",
    "resource_group",
    "region",
    "foundry_account",
    "foundry_project",
    "backend_fqdn",
    "expected_private_vip",
]

_IP_PLACEHOLDER_RE = re.compile(r"^(?:\d{1,3}|[xX])(?:\.(?:\d{1,3}|[xX])){3}$")


class ConfigError(Exception):
    """Raised for missing/invalid configuration, with a friendly message."""


def _strip_doc_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_doc_keys(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, list):
        return [_strip_doc_keys(v) for v in obj]
    return obj


def load_raw(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        raise ConfigError(
            f"Config file not found: {path}\n"
            f"  → Copy the sample and fill it in:  cp config.sample.json config.json"
        )
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path} must contain a JSON object.")
    return _strip_doc_keys(data)


def _is_placeholder(value: Any) -> bool:
    s = str(value)
    return ("<" in s and ">" in s) or s.strip() == ""


def _is_ip_placeholder(value: Any) -> bool:
    s = str(value).strip()
    if _is_placeholder(s):
        return True
    return ("x" in s.lower()) and bool(_IP_PLACEHOLDER_RE.fullmatch(s))


def _validate_private_mcp(section: Any, *, mock: bool, problems: list[str]) -> None:
    if section is None:
        return
    if not isinstance(section, dict):
        problems.append("'private_mcp' must be a JSON object")
        return

    endpoint_host = section.get("endpoint_host")
    if endpoint_host is not None and not _is_placeholder(endpoint_host):
        if not isinstance(endpoint_host, str):
            problems.append("'private_mcp.endpoint_host' must be a string")
        else:
            try:
                validate_hostname(endpoint_host)
            except InputValidationError as exc:
                problems.append(f"'private_mcp.endpoint_host' is invalid: {exc}")

    endpoint_url = section.get("endpoint_url")
    if endpoint_url is not None and not _is_placeholder(endpoint_url):
        if not isinstance(endpoint_url, str):
            problems.append("'private_mcp.endpoint_url' must be a string")
        else:
            try:
                parse_endpoint_target(endpoint_url)
            except InputValidationError as exc:
                problems.append(f"'private_mcp.endpoint_url' is invalid: {exc}")

    if "port" in section and section["port"] is not None:
        try:
            validate_port(section["port"])
        except InputValidationError as exc:
            problems.append(f"'private_mcp.port' is invalid: {exc}")

    expected_ip = section.get("expected_private_ip")
    if expected_ip is not None and not _is_ip_placeholder(expected_ip):
        if not isinstance(expected_ip, str):
            problems.append("'private_mcp.expected_private_ip' must be an IP address string")
        else:
            try:
                ipaddress.ip_address(expected_ip.strip())
            except ValueError:
                problems.append(
                    f"'private_mcp.expected_private_ip' is not a valid IP address: {expected_ip!r}"
                )

    pe_id = section.get("private_endpoint_id")
    if not mock and pe_id is not None and not _is_placeholder(pe_id):
        try:
            validate_azure_resource_id(pe_id)
        except InputValidationError as exc:
            problems.append(f"'private_mcp.private_endpoint_id' is invalid: {exc}")

    endpoints = section.get("endpoints")
    if endpoints is not None:
        if not isinstance(endpoints, list):
            problems.append("'private_mcp.endpoints' must be a list")
        else:
            for idx, entry in enumerate(endpoints):
                label = f"private_mcp.endpoints[{idx}]"
                if isinstance(entry, str):
                    if not _is_placeholder(entry):
                        try:
                            parse_endpoint_target(entry)
                        except InputValidationError as exc:
                            problems.append(f"'{label}' is invalid: {exc}")
                elif isinstance(entry, dict):
                    host = entry.get("endpoint_host") or entry.get("host")
                    if host is not None and not _is_placeholder(host):
                        try:
                            validate_hostname(host)
                        except InputValidationError as exc:
                            problems.append(f"'{label}.endpoint_host' is invalid: {exc}")
                    url = entry.get("endpoint_url") or entry.get("url")
                    if url is not None and not _is_placeholder(url):
                        try:
                            parse_endpoint_target(url)
                        except InputValidationError as exc:
                            problems.append(f"'{label}.endpoint_url' is invalid: {exc}")
                    if "port" in entry and entry["port"] is not None:
                        try:
                            validate_port(entry["port"])
                        except InputValidationError as exc:
                            problems.append(f"'{label}.port' is invalid: {exc}")
                    ep_ip = entry.get("expected_private_ip")
                    if ep_ip is not None and not _is_ip_placeholder(ep_ip):
                        if not isinstance(ep_ip, str):
                            problems.append(f"'{label}.expected_private_ip' must be an IP address string")
                        else:
                            try:
                                ipaddress.ip_address(ep_ip.strip())
                            except ValueError:
                                problems.append(
                                    f"'{label}.expected_private_ip' is not a valid IP address: {ep_ip!r}"
                                )
                else:
                    problems.append(f"'{label}' must be a string or object")


def _validate_egress(section: Any, *, mock: bool, problems: list[str]) -> None:
    if section is None:
        return
    if not isinstance(section, dict):
        problems.append("'egress' must be a JSON object")
        return

    for key in ("proxy_host", "proxy_url"):
        val = section.get(key)
        if val is not None and not _is_placeholder(val):
            if not isinstance(val, str):
                problems.append(f"'egress.{key}' must be a string")
            else:
                try:
                    parse_endpoint_target(val)
                except InputValidationError as exc:
                    problems.append(f"'egress.{key}' is invalid: {exc}")

    no_proxy = section.get("no_proxy")
    if no_proxy is not None:
        if isinstance(no_proxy, str):
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in no_proxy):
                problems.append("'egress.no_proxy' must not contain control characters")
        elif isinstance(no_proxy, list):
            for idx, item in enumerate(no_proxy):
                if not isinstance(item, str):
                    problems.append(f"'egress.no_proxy[{idx}]' must be a string")
                elif any(ord(ch) < 32 or ord(ch) == 127 for ch in item):
                    problems.append(
                        f"'egress.no_proxy[{idx}]' must not contain control characters"
                    )
        else:
            problems.append("'egress.no_proxy' must be a list of strings or a string")

    req_fqdns = section.get("required_fqdns")
    if req_fqdns is not None:
        if not isinstance(req_fqdns, list):
            problems.append("'egress.required_fqdns' must be a list")
        else:
            for idx, item in enumerate(req_fqdns):
                if not isinstance(item, str):
                    problems.append(f"'egress.required_fqdns[{idx}]' must be a string")
                elif not _is_placeholder(item):
                    candidate = item[2:] if item.startswith("*.") else item
                    try:
                        validate_hostname(candidate)
                    except InputValidationError as exc:
                        problems.append(f"'egress.required_fqdns[{idx}]' is invalid: {exc}")

    req_tags = section.get("required_service_tags")
    if req_tags is not None:
        if not isinstance(req_tags, list):
            problems.append("'egress.required_service_tags' must be a list")
        else:
            for idx, item in enumerate(req_tags):
                if not isinstance(item, str):
                    problems.append(f"'egress.required_service_tags[{idx}]' must be a string")
                elif not _is_placeholder(item):
                    try:
                        validate_cli_arg(item, field_name=f"egress.required_service_tags[{idx}]")
                    except InputValidationError as exc:
                        problems.append(f"'egress.required_service_tags[{idx}]' is invalid: {exc}")

    if not mock:
        for id_key in ("route_table_id", "nsg_id", "firewall_id"):
            val = section.get(id_key)
            if val is not None and not _is_placeholder(val):
                try:
                    validate_azure_resource_id(val)
                except InputValidationError as exc:
                    problems.append(f"'egress.{id_key}' is invalid: {exc}")


def validate(config: dict[str, Any], *, mock: bool) -> list[str]:
    """Return a list of human-readable problems. Empty list = valid."""
    problems: list[str] = []
    for field in REQUIRED_FIELDS:
        if field not in config:
            problems.append(f"missing required field: '{field}'")
        elif not mock and _is_placeholder(config[field]):
            problems.append(f"field '{field}' still has a placeholder value — replace it with your real value")

    if not mock and "backend_fqdn" in config and not _is_placeholder(config["backend_fqdn"]):
        try:
            validate_hostname(config["backend_fqdn"])
        except InputValidationError as exc:
            problems.append(f"field 'backend_fqdn' is invalid: {exc}")

    if not mock:
        for cli_field in ("foundry_account", "resource_group"):
            val = config.get(cli_field)
            if val is not None and not _is_placeholder(val):
                if not isinstance(val, str):
                    problems.append(f"field '{cli_field}' must be a string")
                else:
                    try:
                        validate_cli_arg(val, field_name=cli_field)
                    except InputValidationError as exc:
                        problems.append(f"field '{cli_field}' is invalid: {exc}")

        for log_key in ("dns_resolver_log", "apim_gateway_log"):
            section = config.get(log_key)
            if section is None:
                continue
            if not isinstance(section, dict):
                problems.append(f"'{log_key}' must be a JSON object")
                continue
            ws_id = section.get("workspace_id")
            if ws_id is not None and not _is_placeholder(ws_id):
                try:
                    validate_workspace_id(ws_id)
                except InputValidationError as exc:
                    problems.append(f"'{log_key}.workspace_id' is invalid: {exc}")

    mode = str(config.get("apim_mode", "")).lower()
    if mode and mode not in ("internal", "external", "pe", "unknown"):
        problems.append("'apim_mode' must be one of: internal | external | PE | unknown")

    if "private_mcp" in config:
        _validate_private_mcp(config.get("private_mcp"), mock=mock, problems=problems)
    if "egress" in config:
        _validate_egress(config.get("egress"), mock=mock, problems=problems)

    return problems


def load_config(path: str, *, mock: bool) -> dict[str, Any]:
    """
    Load and validate config. In mock mode, a missing file is tolerated (returns {}),
    and placeholder values are allowed.
    """
    if mock and not os.path.exists(path):
        return {}
    config = load_raw(path)
    problems = validate(config, mock=mock)
    if problems and not mock:
        bullet = "\n  - ".join(problems)
        raise ConfigError(
            f"Config validation failed for {path}:\n  - {bullet}\n\n"
            f"Fix these fields in {path} (see config.sample.json for the schema)."
        )
    return config
