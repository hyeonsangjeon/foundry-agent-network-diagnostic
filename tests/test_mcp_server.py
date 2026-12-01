"""End-to-end and security tests for the read-only MCP JSON-RPC 2.0 stdio server."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src import diagnose, mcp_server

REPO_ROOT = Path(_bootstrap.REPO_ROOT)
_FORBIDDEN_TERM = "cust" + "omer"

_EXPECTED_TOOLS: dict[str, bool] = {
    "list_diagnostic_checks": False,
    "run_network_diagnostic": True,
    "check_private_mcp_endpoint": True,
    "check_outbound_egress": True,
    "diff_template16_topology": False,
}

_INVOCATIONS: tuple[tuple[str, list[str]], ...] = (
    ("module", [sys.executable, "-m", "src.mcp_server"]),
    ("script", [sys.executable, str(REPO_ROOT / "src" / "mcp_server.py")]),
)


def _encode_content_length(message: Any) -> bytes:
    if isinstance(message, (bytes, bytearray)):
        body = bytes(message)
    elif isinstance(message, str):
        body = message.encode("utf-8")
    else:
        body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _parse_content_length_stream(raw: bytes) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    pos = 0
    total = len(raw)
    while pos < total:
        header_end = raw.find(b"\r\n\r\n", pos)
        if header_end == -1:
            raise AssertionError(f"missing Content-Length header terminator at offset {pos}: {raw[pos:]!r}")
        header_block = raw[pos:header_end].decode("ascii")
        headers: dict[str, str] = {}
        for line in header_block.split("\r\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if "content-length" not in headers:
            raise AssertionError(f"missing Content-Length header in block: {header_block!r}")
        length = int(headers["content-length"])
        body_start = header_end + 4
        body_end = body_start + length
        if body_end > total:
            raise AssertionError(
                f"truncated Content-Length frame: expected {length} bytes, got {total - body_start}"
            )
        body = raw[body_start:body_end].decode("utf-8")
        messages.append(json.loads(body))
        pos = body_end
    return messages


def _run_newline_session(
    cmd: list[str],
    messages: list[Any],
    *,
    timeout: int = 30,
    env: dict[str, str] | None = None,
) -> tuple[int, list[dict[str, Any]], str, str]:
    payload_lines: list[bytes] = []
    for msg in messages:
        if isinstance(msg, str):
            payload_lines.append(msg.encode("utf-8") + b"\n")
        else:
            payload_lines.append(
                json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            )
    stdin_bytes = b"".join(payload_lines)
    proc = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=timeout,
        check=False,
    )
    stdout_text = proc.stdout.decode("utf-8")
    stderr_text = proc.stderr.decode("utf-8")
    responses: list[dict[str, Any]] = []
    for line in stdout_text.splitlines():
        if line.strip():
            responses.append(json.loads(line))
    return proc.returncode, responses, stdout_text, stderr_text


def _run_content_length_session(
    cmd: list[str],
    messages: list[Any],
    *,
    timeout: int = 30,
    env: dict[str, str] | None = None,
) -> tuple[int, list[dict[str, Any]], bytes, str]:
    stdin_bytes = b"".join(_encode_content_length(m) for m in messages)
    proc = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=timeout,
        check=False,
    )
    stderr_text = proc.stderr.decode("utf-8")
    responses = _parse_content_length_stream(proc.stdout)
    return proc.returncode, responses, proc.stdout, stderr_text


class TestMcpStdioLifecycle(unittest.TestCase):
    def test_newline_lifecycle_both_entrypoints_all_five_tools(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "clientInfo": {"name": "test-client", "version": "1.0.0"},
                },
            },
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            },
            {
                "jsonrpc": "2.0",
                "method": "notifications/progress",
                "params": {"progressToken": "p1", "progress": 1},
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "ping",
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/list",
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_diagnostic_checks", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "check_private_mcp_endpoint",
                    "arguments": {"mock": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "check_outbound_egress",
                    "arguments": {"mock": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "diff_template16_topology",
                    "arguments": {"mock": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "diff_template16_topology",
                    "arguments": {
                        "apim_mode": "PE",
                        "backend_fqdn": "myapim.privatelink.azure-api.net",
                        "connection_category": "ApiManagement",
                        "agent_subnet_delegation": "Microsoft.App/environments",
                        "dns_zone_linked": True,
                    },
                },
            },
        ]

        for label, cmd in _INVOCATIONS:
            with self.subTest(entrypoint=label):
                rc, responses, stdout_text, stderr_text = _run_newline_session(cmd, requests)
                self.assertEqual(rc, 0, stderr_text)
                self.assertEqual(stderr_text, "")
                self.assertNotIn("\x1b", stdout_text)
                self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())

                # 9 requests with id, 2 notifications without id -> exactly 9 responses.
                self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4, 5, 6, 7, 8, 9])

                # 1. initialize
                init_res = responses[0]["result"]
                self.assertEqual(init_res["protocolVersion"], "2025-11-25")
                self.assertEqual(init_res["capabilities"], {"tools": {"listChanged": False}})
                self.assertEqual(
                    init_res["serverInfo"],
                    {"name": "foundry-agent-network-diagnostic", "version": diagnose.VERSION},
                )

                # 2. ping
                self.assertEqual(responses[1]["result"], {})

                # 3. tools/list
                tools = responses[2]["result"]["tools"]
                self.assertEqual([t["name"] for t in tools], list(_EXPECTED_TOOLS.keys()))

                # 4. list_diagnostic_checks
                r_list = responses[3]["result"]
                self.assertIs(r_list["isError"], False)
                sc_list = r_list["structuredContent"]
                self.assertEqual(json.loads(r_list["content"][0]["text"]), sc_list)
                self.assertIs(sc_list["read_only"], True)
                self.assertIs(sc_list["redacted"], True)
                self.assertEqual(sc_list["version"], diagnose.VERSION)
                self.assertEqual(sc_list["schema_version"], diagnose.SCHEMA_VERSION)
                self.assertEqual(len(sc_list["checks"]), 8)

                # 5. run_network_diagnostic (mock=True)
                r_diag = responses[4]["result"]
                self.assertIs(r_diag["isError"], False)
                sc_diag = r_diag["structuredContent"]
                self.assertEqual(json.loads(r_diag["content"][0]["text"]), sc_diag)
                self.assertIs(sc_diag["read_only"], True)
                self.assertIs(sc_diag["redacted"], True)
                self.assertEqual(len(sc_diag["checks"]), 8)
                self.assertEqual(sc_diag["config_summary"]["expected_private_vip"], "10.*.*.40")
                self.assertEqual(
                    sc_diag["config_summary"]["backend_fqdn"],
                    "host-****.contoso.example",
                )

                # 6. check_private_mcp_endpoint (mock=True)
                r_mcp = responses[5]["result"]
                self.assertIs(r_mcp["isError"], False)
                sc_mcp = r_mcp["structuredContent"]
                self.assertIs(sc_mcp["read_only"], True)
                self.assertIs(sc_mcp["redacted"], True)
                self.assertEqual(sc_mcp["check"]["id"], "check7")
                self.assertEqual(sc_mcp["check"]["status"], "FAIL")
                self.assertEqual(sc_mcp["check"]["evidence"]["verdict"], "public_ip_leak")
                self.assertEqual(
                    sc_mcp["check"]["evidence"]["endpoint_host"],
                    "pe-****.privatelink.azure-api.net",
                )
                self.assertEqual(
                    sc_mcp["check"]["evidence"]["expected_private_ip"],
                    "10.*.*.50",
                )

                # 7. check_outbound_egress (mock=True)
                r_egress = responses[6]["result"]
                self.assertIs(r_egress["isError"], False)
                sc_egress = r_egress["structuredContent"]
                self.assertIs(sc_egress["read_only"], True)
                self.assertIs(sc_egress["redacted"], True)
                self.assertEqual(sc_egress["check"]["id"], "check8")
                self.assertEqual(
                    sc_egress["check"]["evidence"]["verdict"],
                    "udr_and_proxy_egress_gap",
                )
                self.assertEqual(
                    sc_egress["check"]["evidence"]["default_route_next_hop_ip"],
                    "10.*.*.4",
                )

                # 8. diff_template16_topology (mock=True)
                r_diff_mock = responses[7]["result"]
                self.assertIs(r_diff_mock["isError"], False)
                sc_diff_mock = r_diff_mock["structuredContent"]
                self.assertIs(sc_diff_mock["read_only"], True)
                self.assertIs(sc_diff_mock["redacted"], True)
                self.assertEqual(sc_diff_mock["check"]["id"], "check4")
                self.assertEqual(sc_diff_mock["check"]["status"], "WARN")
                self.assertEqual(sc_diff_mock["check"]["evidence"]["diverge_count"], 4)

                # 9. diff_template16_topology (offline aligned fields + dns_zone_linked=True)
                r_diff_live = responses[8]["result"]
                self.assertIs(r_diff_live["isError"], False)
                sc_diff_live = r_diff_live["structuredContent"]
                self.assertIs(sc_diff_live["read_only"], True)
                self.assertIs(sc_diff_live["redacted"], True)
                self.assertEqual(sc_diff_live["check"]["status"], "PASS")
                self.assertEqual(sc_diff_live["check"]["evidence"]["diverge_count"], 0)
                self.assertEqual(sc_diff_live["check"]["evidence"]["unknown_count"], 0)
                self.assertIs(sc_diff_live["check"]["evidence"]["dns_zone_linked"], True)

    def test_content_length_framing_lifecycle_both_entrypoints(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": "init-1",
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            },
            {
                "jsonrpc": "2.0",
                "id": "list-1",
                "method": "tools/list",
            },
            {
                "jsonrpc": "2.0",
                "id": "call-checks",
                "method": "tools/call",
                "params": {"name": "list_diagnostic_checks", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": "call-diag",
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True, "checks": [1, 4, 7, 8]},
                },
            },
        ]

        for label, cmd in _INVOCATIONS:
            with self.subTest(entrypoint=label):
                rc, responses, raw_stdout, stderr_text = _run_content_length_session(cmd, requests)
                self.assertEqual(rc, 0, stderr_text)
                self.assertEqual(stderr_text, "")
                self.assertTrue(raw_stdout.startswith(b"Content-Length: "))
                self.assertEqual(
                    [r["id"] for r in responses],
                    ["init-1", "list-1", "call-checks", "call-diag"],
                )
                self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-03-26")
                self.assertEqual(len(responses[1]["result"]["tools"]), 5)
                self.assertEqual(
                    len(responses[2]["result"]["structuredContent"]["checks"]),
                    8,
                )
                diag_sc = responses[3]["result"]["structuredContent"]
                self.assertIs(diag_sc["redacted"], True)
                self.assertIs(diag_sc["read_only"], True)
                self.assertEqual(
                    [c["id"] for c in diag_sc["checks"]],
                    ["check1", "check4", "check7", "check8"],
                )
                decoded_stdout = raw_stdout.decode("utf-8")
                self.assertNotIn("10.20.30.40", decoded_stdout)
                self.assertIn("10.*.*.40", decoded_stdout)
                self.assertNotIn(_FORBIDDEN_TERM, decoded_stdout.lower())

    def test_content_length_framing_handles_parse_error_and_continues(self):
        requests: list[Any] = [
            "{broken json",
            {
                "jsonrpc": "2.0",
                "id": "after-err",
                "method": "ping",
            },
        ]
        rc, responses, raw_stdout, stderr_text = _run_content_length_session(
            _INVOCATIONS[0][1], requests
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertTrue(raw_stdout.startswith(b"Content-Length: "))
        self.assertEqual(len(responses), 2)
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertEqual(responses[1]["id"], "after-err")
        self.assertEqual(responses[1]["result"], {})

    def test_diff_template16_offline_all_divergent_and_string_checks_subset(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "diff_template16_topology",
                    "arguments": {
                        "apim_mode": "internal",
                        "backend_fqdn": "llm.contoso-apim.contoso.example",
                        "connection_category": "ModelGateway",
                        "agent_subnet_delegation": "none",
                        "dns_zone_linked": False,
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True, "checks": "7,8"},
                },
            },
        ]
        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[1][1], requests
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())

        diff_sc = responses[0]["result"]["structuredContent"]
        self.assertIs(responses[0]["result"]["isError"], False)
        self.assertEqual(diff_sc["check"]["status"], "WARN")
        self.assertEqual(diff_sc["check"]["evidence"]["diverge_count"], 5)
        self.assertEqual(diff_sc["check"]["evidence"]["unknown_count"], 0)
        self.assertIs(diff_sc["check"]["evidence"]["dns_zone_linked"], False)

        diag_sc = responses[1]["result"]["structuredContent"]
        self.assertIs(responses[1]["result"]["isError"], False)
        self.assertEqual([c["id"] for c in diag_sc["checks"]], ["check7", "check8"])
        self.assertIs(diag_sc["redacted"], True)
        self.assertIs(diag_sc["read_only"], True)

    def test_initialize_protocol_version_negotiation(self):
        for requested, expected in (
            ("2025-11-25", "2025-11-25"),
            ("2025-06-18", "2025-06-18"),
            ("2025-03-26", "2025-03-26"),
            ("2024-11-05", "2024-11-05"),
            ("1999-01-01", "2025-03-26"),
            (None, "2025-03-26"),
        ):
            params = {} if requested is None else {"protocolVersion": requested}
            resp = mcp_server.handle_request(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
            )
            assert isinstance(resp, dict)
            self.assertEqual(resp["result"]["protocolVersion"], expected)


class TestMcpToolAnnotationsAndSchema(unittest.TestCase):
    def test_tools_list_exact_names_annotations_and_no_redaction_bypass(self):
        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1],
            [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())

        tools = responses[0]["result"]["tools"]
        self.assertEqual(len(tools), 5)
        self.assertEqual([t["name"] for t in tools], list(_EXPECTED_TOOLS.keys()))

        for tool in tools:
            name = tool["name"]
            ann = tool["annotations"]
            self.assertIs(ann["readOnlyHint"], True, name)
            self.assertIs(ann["destructiveHint"], False, name)
            self.assertIs(ann["idempotentHint"], True, name)
            self.assertIs(ann["openWorldHint"], _EXPECTED_TOOLS[name], name)

            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object", name)
            self.assertIs(schema.get("additionalProperties"), False, name)
            props = schema.get("properties", {})
            for forbidden_arg in ("redact", "no_redact", "mask_private", "disable_redaction"):
                self.assertNotIn(forbidden_arg, props, f"{name} must not expose {forbidden_arg}")

    def test_redaction_cannot_be_disabled_via_extra_argument(self):
        rc, responses, _, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1],
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "run_network_diagnostic",
                        "arguments": {"mock": True, "redact": False},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "run_network_diagnostic",
                        "arguments": {"mock": True, "no_redact": True},
                    },
                },
            ],
        )
        self.assertEqual(rc, 0, stderr_text)
        for resp in responses:
            self.assertIs(resp["result"]["isError"], True)
            err = json.loads(resp["result"]["content"][0]["text"])["error"]
            self.assertIn("mandatory", err.lower())


class TestMcpStrictRedaction(unittest.TestCase):
    def setUp(self):
        self._scratch_dir = REPO_ROOT / f".mcp_test_scratch_{os.getpid()}_{self._testMethodName}"
        self._scratch_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(self._scratch_dir, ignore_errors=True))

    def test_mock_diagnostic_masks_ips_and_hostnames(self):
        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1],
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "run_network_diagnostic",
                        "arguments": {"mock": True},
                    },
                }
            ],
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        report = responses[0]["result"]["structuredContent"]
        self.assertIs(report["redacted"], True)
        self.assertIs(report["read_only"], True)
        self.assertEqual(len(report["checks"]), 8)

        self.assertNotIn("10.20.30.40", stdout_text)
        self.assertIn("10.*.*.40", stdout_text)
        self.assertNotIn("10.20.30.50", stdout_text)
        self.assertIn("10.*.*.50", stdout_text)
        self.assertEqual(
            report["config_summary"]["backend_fqdn"],
            "host-****.contoso.example",
        )
        self.assertNotIn("mcp-tools.privatelink.azure-api.net", stdout_text)
        self.assertIn("pe-****.privatelink.azure-api.net", stdout_text)
        self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())

    def test_sensitive_config_and_inputs_never_leak_over_mcp_stdout(self):
        sub_guid = "11111111-2222-3333-4444-55555555abcd"
        tenant_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeee9876"
        bearer_secret = "SuperSecretBearerToken998877"
        sas_secret = "SuperSecretSasSig998877%3D"
        private_ip = "10.99.88.77"
        proxy_secret = "SuperSecret99"

        cfg_path = self._scratch_dir / "sensitive_config.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "subscription_id": sub_guid,
                    "tenant_id": tenant_guid,
                    "resource_group": "rg-prod-secret",
                    "region": (
                        f"eastus2 Bearer {bearer_secret} "
                        f"sv=2024-01-01&sig={sas_secret} {private_ip}"
                    ),
                    "foundry_account": "prod-foundry-secret",
                    "foundry_project": "prod-project-secret",
                    "backend_fqdn": "llm.secret-apim.contoso.example",
                    "expected_private_vip": private_ip,
                    "apim_mode": "PE",
                }
            ),
            encoding="utf-8",
        )

        pe_arm_id = (
            f"/subscriptions/{sub_guid}/resourceGroups/rg-prod-secret"
            "/providers/Microsoft.Network/privateEndpoints/pe-prod-secret"
        )

        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True, "config_path": str(cfg_path)},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "check_private_mcp_endpoint",
                    "arguments": {
                        "mock": True,
                        "endpoint_host": "secret-mcp.privatelink.azure-api.net",
                        "expected_private_ip": private_ip,
                        "private_endpoint_id": pe_arm_id,
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "check_outbound_egress",
                    "arguments": {
                        "proxy_host": f"http://admin:{proxy_secret}@proxy.corp.internal:3128",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "diff_template16_topology",
                    "arguments": {
                        "config_path": str(cfg_path),
                        "apim_mode": "PE",
                        "backend_fqdn": "secret-gw.privatelink.azure-api.net",
                        "connection_category": "ApiManagement",
                        "agent_subnet_delegation": "Microsoft.App/environments",
                        "dns_zone_linked": False,
                    },
                },
            },
        ]

        sub_env = {**os.environ, "FAND_ALLOWED_CONFIG_DIRS": str(self._scratch_dir)}
        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1], requests, env=sub_env
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4])

        # Verify expected redaction markers on successful calls
        diag_sc = responses[0]["result"]["structuredContent"]
        self.assertIs(responses[0]["result"]["isError"], False)
        self.assertEqual(diag_sc["config_summary"]["subscription_id"], "sub-****abcd")
        self.assertEqual(diag_sc["config_summary"]["tenant_id"], "tenant-****9876")
        self.assertIn("Bearer [REDACTED]", diag_sc["config_summary"]["region"])
        self.assertIn("sig=[REDACTED]", diag_sc["config_summary"]["region"])
        self.assertIn("10.*.*.77", diag_sc["config_summary"]["region"])

        mcp_sc = responses[1]["result"]["structuredContent"]
        self.assertIs(responses[1]["result"]["isError"], False)
        self.assertEqual(mcp_sc["check"]["evidence"]["expected_private_ip"], "10.*.*.77")
        self.assertEqual(
            mcp_sc["check"]["evidence"]["endpoint_host"],
            "pe-****.privatelink.azure-api.net",
        )

        # Embedded credentials in proxy_host rejected cleanly without echoing secret
        self.assertIs(responses[2]["result"]["isError"], True)

        # Offline diff reflects dns_zone_linked=False as 1 divergence (WARN)
        diff_sc = responses[3]["result"]["structuredContent"]
        self.assertIs(responses[3]["result"]["isError"], False)
        self.assertEqual(diff_sc["check"]["status"], "WARN")
        self.assertEqual(diff_sc["check"]["evidence"]["diverge_count"], 1)
        self.assertIs(diff_sc["check"]["evidence"]["dns_zone_linked"], False)

        # NONE of the raw secrets, raw GUIDs, raw private IP, or forbidden word may appear
        for leaked in (
            sub_guid,
            tenant_guid,
            bearer_secret,
            sas_secret,
            private_ip,
            proxy_secret,
            f"admin:{proxy_secret}",
            "secret-mcp.privatelink.azure-api.net",
            "secret-gw.privatelink.azure-api.net",
            "rg-prod-secret",
            "pe-prod-secret",
        ):
            self.assertNotIn(leaked, stdout_text, f"raw sensitive value leaked: {leaked!r}")
        self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())


class TestMcpValidationAndErrorHandling(unittest.TestCase):
    def test_injection_invalid_inputs_and_protocol_errors_via_subprocess(self):
        requests: list[Any] = [
            # Malformed JSON -> -32700
            "{not valid json",
            # Unknown method -> -32601
            {"jsonrpc": "2.0", "id": 1, "method": "nonexistent/method"},
            # Missing tool name -> -32602
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}},
            # Unknown tool -> -32602
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "delete_azure_vnet", "arguments": {}},
            },
            # Leading '-' flag injection on endpoint_host
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "check_private_mcp_endpoint",
                    "arguments": {"endpoint_host": "-evil.internal"},
                },
            },
            # Leading '-' flag injection on route_table_id
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "check_outbound_egress",
                    "arguments": {"route_table_id": "--delete"},
                },
            },
            # Invalid port
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "check_private_mcp_endpoint",
                    "arguments": {"endpoint_host": "mcp.contoso.internal", "port": 70000},
                },
            },
            # NUL / control char injection
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "check_private_mcp_endpoint",
                    "arguments": {"endpoint_host": "mcp.internal\x00bad"},
                },
            },
            # KQL injection on connection_category
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "diff_template16_topology",
                    "arguments": {"connection_category": "Api' | project *"},
                },
            },
            # Invalid check IDs (outside 1..8) and invalid types
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True, "checks": [1, 9]},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True, "checks": "1,99"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {"mock": True, "checks": [True]},
                },
            },
            # Missing config_path in live mode -> clean isError=True without crash
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "run_network_diagnostic",
                    "arguments": {
                        "mock": False,
                        "config_path": "definitely_missing_config_xyz.json",
                    },
                },
            },
            # Server MUST still be alive and healthy after all errors above
            {"jsonrpc": "2.0", "id": 13, "method": "ping"},
        ]

        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1], requests
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertEqual(len(responses), 14)
        self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())

        # Parse error (-32700)
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(responses[0]["error"]["code"], -32700)

        # Method not found (-32601)
        self.assertEqual(responses[1]["id"], 1)
        self.assertEqual(responses[1]["error"]["code"], -32601)

        # Missing tool name (-32602)
        self.assertEqual(responses[2]["id"], 2)
        self.assertEqual(responses[2]["error"]["code"], -32602)

        # Unknown tool (-32602)
        self.assertEqual(responses[3]["id"], 3)
        self.assertEqual(responses[3]["error"]["code"], -32602)

        # Tool validation / missing-config errors (ids 4..12) -> isError=True
        for idx, expected_id in enumerate(range(4, 13), start=4):
            resp = responses[idx]
            self.assertEqual(resp["id"], expected_id)
            self.assertIs(resp["result"]["isError"], True, f"id={expected_id}: {resp}")
            err_obj = json.loads(resp["result"]["content"][0]["text"])
            self.assertIn("error", err_obj)
            self.assertTrue(err_obj["error"])

        # Follow-up ping confirms the server never crashed
        self.assertEqual(responses[13]["id"], 13)
        self.assertEqual(responses[13]["result"], {})

    def test_validation_rejects_before_loading_config_or_running_checks(self):
        with (
            mock.patch("src.mcp_server.load_raw") as mock_load_raw,
            mock.patch("src.mcp_server.load_config") as mock_load_cfg,
            mock.patch("src.mcp_server.check7_private_mcp.run") as mock_c7,
            mock.patch("src.mcp_server.check8_outbound_egress.run") as mock_c8,
            mock.patch("src.mcp_server.check4_topology_diff.run") as mock_c4,
            mock.patch("src.mcp_server.diagnose.run_diagnostic") as mock_diag,
        ):
            bad_calls = [
                ("check_private_mcp_endpoint", {"endpoint_host": "-evil.internal", "config_path": "x.json"}),
                ("check_private_mcp_endpoint", {"endpoint_host": "user:pw@mcp.internal", "config_path": "x.json"}),
                ("check_private_mcp_endpoint", {"port": 0, "config_path": "x.json"}),
                ("check_outbound_egress", {"route_table_id": "--delete", "config_path": "x.json"}),
                ("check_outbound_egress", {"proxy_host": "http://u:p@proxy.internal:3128", "config_path": "x.json"}),
                ("diff_template16_topology", {"backend_fqdn": "evil' | take 5", "config_path": "x.json"}),
                ("run_network_diagnostic", {"checks": "-1", "config_path": "x.json"}),
                ("run_network_diagnostic", {"config_path": "--flag.json"}),
            ]
            for idx, (tool_name, args) in enumerate(bad_calls, start=1):
                resp = mcp_server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": args},
                    }
                )
                assert isinstance(resp, dict)
                self.assertIs(resp["result"]["isError"], True, f"{tool_name}({args})")

            mock_load_raw.assert_not_called()
            mock_load_cfg.assert_not_called()
            mock_c7.assert_not_called()
            mock_c8.assert_not_called()
            mock_c4.assert_not_called()
            mock_diag.assert_not_called()

    def test_live_config_kql_and_flag_injection_rejected_before_running_checks(self):
        scratch = REPO_ROOT / f".mcp_test_scratch_{os.getpid()}_live_cfg"
        scratch.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(scratch, ignore_errors=True))

        bad_cfg = scratch / "bad_live.json"
        bad_cfg.write_text(
            json.dumps(
                {
                    "subscription_id": "11111111-2222-3333-4444-55555555abcd",
                    "resource_group": "rg-test",
                    "region": "eastus2",
                    "foundry_account": "-evil-acct",
                    "foundry_project": "proj-test",
                    "backend_fqdn": "llm.contoso.example",
                    "expected_private_vip": "10.20.30.40",
                    "dns_resolver_log": {"workspace_id": "ws' | project *"},
                }
            ),
            encoding="utf-8",
        )

        with mock.patch("src.mcp_server.diagnose.run_diagnostic") as mock_diag:
            resp = mcp_server.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "run_network_diagnostic",
                        "arguments": {"mock": False, "config_path": str(bad_cfg)},
                    },
                }
            )
            assert isinstance(resp, dict)
            self.assertIs(resp["result"]["isError"], True)
            mock_diag.assert_not_called()


class TestMcpConfigPathSecurity(unittest.TestCase):
    _UNIFORM_ERROR = (
        "config_path must be a readable .json file within the allowed workspace directory"
    )

    def setUp(self):
        self._scratch_dir = REPO_ROOT / f".mcp_test_scratch_{os.getpid()}_{self._testMethodName}"
        self._scratch_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(self._scratch_dir, ignore_errors=True))

    def _call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        resp = mcp_server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }
        )
        assert isinstance(resp, dict)
        return resp["result"]

    def test_host_file_probes_return_exact_uniform_error_without_oracle(self):
        probe_paths = (
            "/etc/passwd",
            "/etc",
            "/etc/nonexistent_xyz",
            "../../etc/passwd",
        )
        requests: list[dict[str, Any]] = []
        req_id = 1
        for mode_mock in (False, True):
            for path in probe_paths:
                requests.append(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {
                            "name": "run_network_diagnostic",
                            "arguments": {"mock": mode_mock, "config_path": path},
                        },
                    }
                )
                req_id += 1

        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1], requests
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertEqual(len(responses), len(requests))
        self.assertNotIn("/etc", stdout_text)
        self.assertNotIn("passwd", stdout_text)

        errors = set()
        for resp in responses:
            self.assertIs(resp["result"]["isError"], True)
            err = json.loads(resp["result"]["content"][0]["text"])["error"]
            self.assertEqual(err, self._UNIFORM_ERROR)
            errors.add(err)
        self.assertEqual(errors, {self._UNIFORM_ERROR})

    def test_suffix_regular_file_symlink_fifo_size_cap_and_permissions(self):
        # 1. Directory ending with .json
        dir_json = self._scratch_dir / "dir_as_config.json"
        dir_json.mkdir()

        # 2. Non-.json file inside workspace
        non_json = self._scratch_dir / "notes.txt"
        non_json.write_text('{"region": "eastus2"}', encoding="utf-8")

        # 3. Missing .json file inside workspace
        missing_json = self._scratch_dir / "missing.json"

        # 4. Oversized .json file (> 1 MiB)
        oversized_json = self._scratch_dir / "oversized.json"
        oversized_json.write_bytes(b"{" + b" " * 1_048_576 + b"}")
        self.assertGreater(oversized_json.stat().st_size, 1_048_576)

        # 5. Symlink inside workspace escaping to /etc/passwd
        escape_link = self._scratch_dir / "escape.json"
        escape_link.symlink_to("/etc/passwd")

        bad_paths: list[Path] = [
            dir_json,
            non_json,
            missing_json,
            oversized_json,
            escape_link,
        ]

        # 6. FIFO named .json (must reject without blocking)
        if hasattr(os, "mkfifo"):
            fifo_json = self._scratch_dir / "pipe.json"
            os.mkfifo(fifo_json)
            bad_paths.append(fifo_json)

        # 7. Unreadable .json file (non-root only)
        if getattr(os, "geteuid", lambda: 1)() != 0:
            unreadable_json = self._scratch_dir / "unreadable.json"
            unreadable_json.write_text("{}", encoding="utf-8")
            os.chmod(unreadable_json, 0o000)
            self.addCleanup(lambda p=unreadable_json: os.chmod(p, 0o600))
            bad_paths.append(unreadable_json)

        for bad_path in bad_paths:
            for mock_flag in (False, True):
                with self.subTest(path=bad_path.name, mock=mock_flag):
                    res = self._call_tool(
                        "run_network_diagnostic",
                        {"mock": mock_flag, "config_path": str(bad_path)},
                    )
                    self.assertIs(res["isError"], True)
                    err = json.loads(res["content"][0]["text"])["error"]
                    self.assertEqual(err, self._UNIFORM_ERROR)
                    self.assertNotIn(str(self._scratch_dir), err)

        # 8. Invalid JSON inside allowed dir must not leak resolved host path
        bad_syntax = self._scratch_dir / "broken.json"
        bad_syntax.write_text("{not-json", encoding="utf-8")
        res_syntax = self._call_tool(
            "run_network_diagnostic",
            {"mock": True, "config_path": str(bad_syntax)},
        )
        self.assertIs(res_syntax["isError"], True)
        err_syntax = json.loads(res_syntax["content"][0]["text"])["error"]
        self.assertNotIn(str(self._scratch_dir), err_syntax)

        # 9. Valid uppercase .JSON within 1 MiB is accepted
        upper_json = self._scratch_dir / "VALID.JSON"
        upper_json.write_text('{"region": "eastus2"}', encoding="utf-8")
        res_ok = self._call_tool(
            "run_network_diagnostic",
            {"mock": True, "config_path": str(upper_json)},
        )
        self.assertIs(res_ok["isError"], False)

    def test_fand_allowed_config_dirs_and_prefix_collision_guard(self):
        workspace_dir = self._scratch_dir / "workspace"
        allowed_dir = self._scratch_dir / "ext_cfg"
        sibling_dir = self._scratch_dir / "ext_cfg_evil"
        for d in (workspace_dir, allowed_dir, sibling_dir):
            d.mkdir(parents=True, exist_ok=True)

        allowed_cfg = allowed_dir / "cfg.json"
        allowed_cfg.write_text('{"region": "eastus2"}', encoding="utf-8")
        sibling_cfg = sibling_dir / "cfg.json"
        sibling_cfg.write_text('{"region": "eastus2"}', encoding="utf-8")

        with (
            mock.patch.object(mcp_server, "_REPO_ROOT", str(workspace_dir)),
            mock.patch("os.getcwd", return_value=str(workspace_dir)),
        ):
            # Rejected without FAND_ALLOWED_CONFIG_DIRS
            with mock.patch.dict(os.environ, {"FAND_ALLOWED_CONFIG_DIRS": ""}, clear=False):
                res_denied = self._call_tool(
                    "run_network_diagnostic",
                    {"mock": True, "config_path": str(allowed_cfg)},
                )
                self.assertIs(res_denied["isError"], True)
                self.assertEqual(
                    json.loads(res_denied["content"][0]["text"])["error"],
                    self._UNIFORM_ERROR,
                )

            # Accepted when authorized via FAND_ALLOWED_CONFIG_DIRS
            with mock.patch.dict(
                os.environ,
                {"FAND_ALLOWED_CONFIG_DIRS": str(allowed_dir)},
                clear=False,
            ):
                res_allowed = self._call_tool(
                    "run_network_diagnostic",
                    {"mock": True, "config_path": str(allowed_cfg)},
                )
                self.assertIs(res_allowed["isError"], False)

                # Sibling prefix-collision directory must still be rejected
                res_sibling = self._call_tool(
                    "run_network_diagnostic",
                    {"mock": True, "config_path": str(sibling_cfg)},
                )
                self.assertIs(res_sibling["isError"], True)
                self.assertEqual(
                    json.loads(res_sibling["content"][0]["text"])["error"],
                    self._UNIFORM_ERROR,
                )

    def test_mock_mode_default_config_not_required_but_explicit_enforced(self):
        workspace_dir = self._scratch_dir / "empty_ws"
        workspace_dir.mkdir(parents=True, exist_ok=True)
        with (
            mock.patch.object(mcp_server, "_REPO_ROOT", str(workspace_dir)),
            mock.patch("os.getcwd", return_value=str(workspace_dir)),
        ):
            # Omitted config_path in mock=True succeeds
            res_omitted = self._call_tool("run_network_diagnostic", {"mock": True})
            self.assertIs(res_omitted["isError"], False)

            # Default "config.json" in mock=True does not require file to exist
            res_default = self._call_tool(
                "run_network_diagnostic",
                {"mock": True, "config_path": "config.json"},
            )
            self.assertIs(res_default["isError"], False)

            # Explicit non-default config_path in mock=True is strictly enforced
            res_explicit_missing = self._call_tool(
                "run_network_diagnostic",
                {"mock": True, "config_path": "explicit_missing.json"},
            )
            self.assertIs(res_explicit_missing["isError"], True)
            self.assertEqual(
                json.loads(res_explicit_missing["content"][0]["text"])["error"],
                self._UNIFORM_ERROR,
            )


class TestMcpFramingSecurity(unittest.TestCase):
    def test_oversized_content_length_smuggling_prevented_in_process_and_subprocess(self):
        smuggled_payload = (
            b'Content-Length: 20000000\r\n\r\n'
            b'{"jsonrpc":"2.0","id":99,"method":"ping"}\n'
        )

        # In-process serve() verification
        out_buf = io.BytesIO()
        rc = mcp_server.serve(io.BytesIO(smuggled_payload), out_buf)
        self.assertEqual(rc, 0)
        raw_out = out_buf.getvalue()
        self.assertTrue(raw_out.startswith(b"Content-Length: "), raw_out)
        responses = _parse_content_length_stream(raw_out)
        self.assertEqual(len(responses), 1)
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertNotIn(b'"id":99', raw_out)
        self.assertNotIn(b'"id": 99', raw_out)

        # Subprocess verification across both entrypoints
        for label, cmd in _INVOCATIONS:
            with self.subTest(entrypoint=label):
                proc = subprocess.run(
                    cmd,
                    input=smuggled_payload,
                    capture_output=True,
                    cwd=str(REPO_ROOT),
                    timeout=30,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8"))
                self.assertEqual(proc.stderr, b"")
                self.assertTrue(proc.stdout.startswith(b"Content-Length: "), proc.stdout)
                parsed = _parse_content_length_stream(proc.stdout)
                self.assertEqual(len(parsed), 1)
                self.assertIsNone(parsed[0]["id"])
                self.assertEqual(parsed[0]["error"]["code"], -32700)
                self.assertNotIn(b'"id":99', proc.stdout)
                self.assertNotIn(b'"id": 99', proc.stdout)

    def test_content_length_session_locks_framing_and_rejects_newline_smuggling(self):
        first = _encode_content_length({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        smuggled_newline = b'{"jsonrpc":"2.0","id":99,"method":"ping"}\n'
        out_buf = io.BytesIO()
        rc = mcp_server.serve(io.BytesIO(first + smuggled_newline), out_buf)
        self.assertEqual(rc, 0)
        raw_out = out_buf.getvalue()
        responses = _parse_content_length_stream(raw_out)
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[0]["result"], {})
        self.assertIsNone(responses[1]["id"])
        self.assertEqual(responses[1]["error"]["code"], -32700)
        self.assertNotIn(b'"id":99', raw_out)
        self.assertNotIn(b'"id": 99', raw_out)

    def test_fatal_content_length_framing_errors_terminate_cleanly(self):
        smuggled = b'{"jsonrpc":"2.0","id":99,"method":"ping"}\n'
        cases = (
            ("negative", b"Content-Length: -5\r\n\r\n" + smuggled),
            ("non_numeric", b"Content-Length: abc\r\n\r\n" + smuggled),
            ("missing_length", b"Content-Type: application/vscode-jsonrpc\r\n\r\n" + smuggled),
            (
                "duplicate_length",
                b"Content-Length: 41\r\nContent-Length: 41\r\n\r\n" + smuggled,
            ),
            (
                "oversized_header",
                b"Content-Length: 41\r\nX-Pad: " + (b"A" * 9000) + b"\r\n\r\n" + smuggled,
            ),
            ("truncated_body", b"Content-Length: 500\r\n\r\n" + smuggled),
        )
        for label, wire in cases:
            with self.subTest(case=label):
                out_buf = io.BytesIO()
                rc = mcp_server.serve(io.BytesIO(wire), out_buf)
                self.assertEqual(rc, 0)
                raw_out = out_buf.getvalue()
                self.assertTrue(raw_out.startswith(b"Content-Length: "), raw_out)
                responses = _parse_content_length_stream(raw_out)
                self.assertEqual(len(responses), 1)
                self.assertIsNone(responses[0]["id"])
                self.assertEqual(responses[0]["error"]["code"], -32700)
                self.assertNotIn(b'"id":99', raw_out)
                self.assertNotIn(b'"id": 99', raw_out)

    def test_bounded_readline_rejects_oversized_newline_frame_and_terminates(self):
        oversized = (
            b'{"jsonrpc":"2.0","pad":"'
            + (b"a" * 256)
            + b'"}\n{"jsonrpc":"2.0","id":99,"method":"ping"}\n'
        )
        out_buf = io.BytesIO()
        with mock.patch.object(mcp_server, "_MAX_CONTENT_LENGTH", 128):
            rc = mcp_server.serve(io.BytesIO(oversized), out_buf)
        self.assertEqual(rc, 0)
        lines = [ln for ln in out_buf.getvalue().decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        resp = json.loads(lines[0])
        self.assertIsNone(resp["id"])
        self.assertEqual(resp["error"]["code"], -32700)


class TestMcpDoubleHyphenAndJsonRpcStrictness(unittest.TestCase):
    def test_double_hyphens_accepted_in_arm_ids_and_hostnames_while_leading_dash_rejected(self):
        sub_guid = "11111111-2222-3333-4444-55555555abcd"
        pe_id = (
            f"/subscriptions/{sub_guid}/resourceGroups/rg--prod"
            "/providers/Microsoft.Network/privateEndpoints/pe--mcp"
        )
        pe_subnet = (
            f"/subscriptions/{sub_guid}/resourceGroups/rg--prod"
            "/providers/Microsoft.Network/virtualNetworks/vnet--hub/subnets/snet--pe"
        )
        agent_subnet = (
            f"/subscriptions/{sub_guid}/resourceGroups/rg--prod"
            "/providers/Microsoft.Network/virtualNetworks/vnet--hub/subnets/snet--agent"
        )
        rt_id = (
            f"/subscriptions/{sub_guid}/resourceGroups/rg--prod"
            "/providers/Microsoft.Network/routeTables/rt--egress"
        )

        # Valid double hyphens in ARM IDs and RFC 1123 / punycode hostnames MUST be accepted
        accepted_calls = [
            (
                "check_private_mcp_endpoint",
                {
                    "mock": True,
                    "endpoint_host": "mcp--prod.privatelink.azure-api.net",
                    "private_endpoint_id": pe_id,
                    "pe_subnet_id": pe_subnet,
                    "agent_subnet_id": agent_subnet,
                },
            ),
            (
                "check_private_mcp_endpoint",
                {
                    "mock": True,
                    "endpoint_host": "xn--example.internal",
                },
            ),
            (
                "check_outbound_egress",
                {
                    "mock": True,
                    "agent_subnet_id": agent_subnet,
                    "route_table_id": rt_id,
                    "proxy_host": "proxy--corp.internal:3128",
                    "no_proxy": [
                        "mcp--prod.privatelink.azure-api.net",
                        ".xn--example.internal",
                    ],
                    "required_fqdns": [
                        "mcp--prod.privatelink.azure-api.net",
                        "*.xn--example.internal",
                    ],
                },
            ),
            (
                "diff_template16_topology",
                {
                    "apim_mode": "PE",
                    "backend_fqdn": "mcp--prod.privatelink.azure-api.net",
                    "connection_category": "ApiManagement",
                    "agent_subnet_delegation": "Microsoft.App/environments",
                    "dns_zone_linked": True,
                },
            ),
        ]
        for idx, (tool_name, args) in enumerate(accepted_calls, start=1):
            with self.subTest(accepted=tool_name, idx=idx):
                resp = mcp_server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": args},
                    }
                )
                assert isinstance(resp, dict)
                self.assertIs(resp["result"]["isError"], False, resp)

        # Leading '-' flag injection and KQL/shell metacharacters MUST remain rejected
        rejected_calls = [
            ("check_private_mcp_endpoint", {"endpoint_host": "-evil.internal"}),
            ("check_private_mcp_endpoint", {"endpoint_host": "--evil.internal"}),
            ("check_private_mcp_endpoint", {"private_endpoint_id": "-evil"}),
            ("check_outbound_egress", {"route_table_id": "--delete"}),
            ("check_outbound_egress", {"agent_subnet_id": "-evil"}),
            ("check_outbound_egress", {"no_proxy": ["--delete"]}),
            ("check_outbound_egress", {"no_proxy": ["host$bad.internal"]}),
            ("diff_template16_topology", {"backend_fqdn": "host//comment.internal"}),
        ]
        for idx, (tool_name, args) in enumerate(rejected_calls, start=100):
            with self.subTest(rejected=tool_name, args=args):
                resp = mcp_server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": args},
                    }
                )
                assert isinstance(resp, dict)
                self.assertIs(resp["result"]["isError"], True, resp)

    def test_strict_jsonrpc_version_and_id_type_validation(self):
        invalid_requests: list[dict[str, Any]] = [
            {"id": 1, "method": "ping"},
            {"method": "ping"},
            {"jsonrpc": "1.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": True, "method": "ping"},
            {"jsonrpc": "2.0", "id": False, "method": "ping"},
            {"jsonrpc": "2.0", "id": {"x": 1}, "method": "ping"},
            {"jsonrpc": "2.0", "id": [1, 2], "method": "ping"},
        ]

        # In-process verification
        for req in invalid_requests:
            with self.subTest(in_process_req=req):
                resp = mcp_server.handle_request(req)
                assert isinstance(resp, dict)
                self.assertEqual(resp["jsonrpc"], "2.0")
                self.assertIsNone(resp["id"])
                self.assertEqual(resp["error"]["code"], -32600)

        # Subprocess wire verification (confirming '"id":null' over stdio and healthy follow-up)
        wire_requests = invalid_requests + [
            {"jsonrpc": "2.0", "id": 0, "method": "ping"},
            {"jsonrpc": "2.0", "id": "ok-str", "method": "ping"},
            {"jsonrpc": "2.0", "id": 1.5, "method": "ping"},
            {"jsonrpc": "2.0", "id": None, "method": "ping"},
        ]
        rc, responses, stdout_text, stderr_text = _run_newline_session(
            _INVOCATIONS[0][1], wire_requests
        )
        self.assertEqual(rc, 0, stderr_text)
        self.assertEqual(stderr_text, "")
        self.assertEqual(len(responses), len(wire_requests))

        for idx in range(len(invalid_requests)):
            self.assertIsNone(responses[idx]["id"])
            self.assertEqual(responses[idx]["error"]["code"], -32600)

        # Valid id types still succeed
        self.assertEqual(responses[-4]["id"], 0)
        self.assertEqual(responses[-4]["result"], {})
        self.assertEqual(responses[-3]["id"], "ok-str")
        self.assertEqual(responses[-3]["result"], {})
        self.assertEqual(responses[-2]["id"], 1.5)
        self.assertEqual(responses[-2]["result"], {})
        self.assertIsNone(responses[-1]["id"])
        self.assertEqual(responses[-1]["result"], {})
        self.assertNotIn(_FORBIDDEN_TERM, stdout_text.lower())


if __name__ == "__main__":
    unittest.main()
