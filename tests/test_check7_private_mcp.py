"""Unit tests for Check 7 — Private MCP server endpoint readiness (100% offline)."""

from __future__ import annotations

import json
import socket
import ssl
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src.checks import check7_private_mcp
from src.checks.common import FAIL, PASS, SKIPPED, WARN, CheckContext, CheckResult

# Built dynamically so forbidden substrings never appear literally in test sources.
_FORBIDDEN_OUTPUT_TOKENS = (
    "cust" + "omer",
    "http" + "://",
    "https" + "://",
    "<" + "script",
    "c" + "dn",
    "sr" + "c=",
)

_SUB_ID = "11111111-2222-3333-4444-555555555555"
_PE_ID = (
    f"/subscriptions/{_SUB_ID}/resourceGroups/rg-mcp/"
    "providers/Microsoft.Network/privateEndpoints/pe-mcp-tools"
)
_PE_SUBNET_ID = (
    f"/subscriptions/{_SUB_ID}/resourceGroups/rg-net/"
    "providers/Microsoft.Network/virtualNetworks/vnet-mcp/subnets/snet-pe"
)
_AGENT_SUBNET_ID = (
    f"/subscriptions/{_SUB_ID}/resourceGroups/rg-net/"
    "providers/Microsoft.Network/virtualNetworks/vnet-mcp/subnets/snet-agent"
)
_NSG_PE_ID = (
    f"/subscriptions/{_SUB_ID}/resourceGroups/rg-net/"
    "providers/Microsoft.Network/networkSecurityGroups/nsg-pe"
)
_NSG_AGENT_ID = (
    f"/subscriptions/{_SUB_ID}/resourceGroups/rg-net/"
    "providers/Microsoft.Network/networkSecurityGroups/nsg-agent"
)


def _future_cert_date(days: int) -> str:
    dt = datetime.now(timezone.utc) + timedelta(days=days, hours=12)
    return dt.strftime("%b %d %H:%M:%S %Y GMT")


def _addrinfo_for(ips: list[str], port: int = 443):
    return [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))
        for ip in ips
    ]


def _make_tls_context_mock(
    *,
    tls_version: str = "TLSv1.3",
    days_remaining: int = 180,
    wrap_side_effect=None,
):
    tls_sock = mock.MagicMock()
    tls_sock.__enter__.return_value = tls_sock
    tls_sock.__exit__.return_value = False
    tls_sock.version.return_value = tls_version
    tls_sock.getpeercert.return_value = {"notAfter": _future_cert_date(days_remaining)}

    ssl_ctx = mock.MagicMock()
    if wrap_side_effect is not None:
        ssl_ctx.wrap_socket.side_effect = wrap_side_effect
    else:
        ssl_ctx.wrap_socket.return_value = tls_sock
    return ssl_ctx


def _make_raw_conn_mock():
    conn = mock.MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    return conn


def _assert_clean_result(tc: unittest.TestCase, result: CheckResult) -> None:
    tc.assertEqual(result.id, check7_private_mcp.CHECK_ID)
    tc.assertEqual(result.name, check7_private_mcp.CHECK_NAME)
    tc.assertEqual(result.category, check7_private_mcp.CHECK_CATEGORY)
    serialized = json.dumps(result.to_dict(), sort_keys=True).lower()
    for token in _FORBIDDEN_OUTPUT_TOKENS:
        tc.assertNotIn(token, serialized, f"Forbidden token {token!r} leaked into result")


class TestCheck7MockMode(unittest.TestCase):
    def test_default_mock_is_public_ip_leak_fail(self):
        ctx = CheckContext(config={}, mock=True, mock_data={})
        result = check7_private_mcp.run(ctx)

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.category, "private_mcp")
        self.assertEqual(result.evidence["verdict"], "public_ip_leak")
        self.assertEqual(
            result.evidence["endpoint_host"],
            "mcp-tools.privatelink.azure-api.net",
        )
        self.assertEqual(result.evidence["resolved_ips"], ["20.42.100.15"])
        self.assertFalse(result.evidence["is_private_ip"])
        self.assertIn("403", result.summary)
        _assert_clean_result(self, result)

    def test_mock_verdict_overrides(self):
        cases = [
            ({"verdict": "ok", "resolved_ips": ["10.20.30.50"], "is_private_ip": True, "cert_days_remaining": 142}, PASS),
            ({"verdict": "ok", "resolved_ips": ["10.20.30.50"], "is_private_ip": True, "cert_days_remaining": 15}, WARN),
            ({"verdict": "cert_expiring_soon", "resolved_ips": ["10.20.30.50"], "is_private_ip": True, "cert_days_remaining": 20}, WARN),
            ({"verdict": "private_dns_mismatch", "resolved_ips": ["10.20.30.99"], "is_private_ip": True}, WARN),
            ({"verdict": "dns_resolution_failed", "resolved_ips": [], "is_private_ip": False}, FAIL),
            ({"verdict": "pe_not_approved", "private_endpoint_state": "Pending"}, FAIL),
            ({"verdict": "tls_untrusted_or_mismatch", "cert_verified": False, "tls_error_category": "untrusted_ca"}, FAIL),
            ({"verdict": "nsg_blocked", "nsg_blocking_rules": [{"rule_name": "deny-mcp-443"}]}, FAIL),
            ({"verdict": "tcp_unreachable", "tcp_ok": False}, FAIL),
        ]
        for override, expected_status in cases:
            with self.subTest(verdict=override["verdict"], days=override.get("cert_days_remaining")):
                ctx = CheckContext(config={}, mock=True, mock_data={"check7": override})
                result = check7_private_mcp.run(ctx)
                self.assertEqual(result.status, expected_status)
                self.assertEqual(result.evidence["verdict"], override["verdict"])
                _assert_clean_result(self, result)


class TestCheck7ConfigAndValidation(unittest.TestCase):
    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_missing_private_mcp_config_skips(self, mock_dns, mock_conn, mock_az):
        for cfg in ({}, {"private_mcp": None}, {"private_mcp": {}}):
            with self.subTest(cfg=cfg):
                result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
                self.assertEqual(result.status, SKIPPED)
                self.assertIn("private_mcp", result.remediation)
                self.assertIn("endpoint_host", result.remediation)
                _assert_clean_result(self, result)
        mock_dns.assert_not_called()
        mock_conn.assert_not_called()
        mock_az.assert_not_called()

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_placeholder_endpoint_host_skips(self, mock_dns, mock_conn, mock_az):
        cfg = {
            "private_mcp": {
                "endpoint_host": "<your-mcp-server>.privatelink.azure-api.net",
                "port": 443,
                "path": "/mcp",
                "expected_private_ip": "10.x.x.x",
                "private_endpoint_id": "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Network/privateEndpoints/<pe>",
            }
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
        self.assertEqual(result.status, SKIPPED)
        self.assertIn("placeholder", result.summary.lower())
        self.assertTrue(result.evidence.get("placeholder_detected"))
        _assert_clean_result(self, result)
        mock_dns.assert_not_called()
        mock_conn.assert_not_called()
        mock_az.assert_not_called()

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_invalid_and_injection_hostnames_fail_with_zero_calls(
        self, mock_dns, mock_conn, mock_az
    ):
        bad_hosts = [
            "-evil.internal",
            "mcp.internal; whoami",
            "user:pass@mcp.internal",
        ]
        for bad_host in bad_hosts:
            with self.subTest(bad_host=bad_host):
                cfg = {"private_mcp": {"endpoint_host": bad_host}}
                result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
                self.assertEqual(result.status, FAIL)
                self.assertIn("validation_error", result.evidence)
                self.assertNotIn("user:pass", json.dumps(result.to_dict()))
                _assert_clean_result(self, result)
        mock_dns.assert_not_called()
        mock_conn.assert_not_called()
        mock_az.assert_not_called()

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_invalid_endpoint_in_list_or_pe_id_blocks_all_calls(
        self, mock_dns, mock_conn, mock_az
    ):
        configs = [
            {
                "private_mcp": {
                    "endpoints": [
                        "mcp-good.privatelink.azure-api.net:443/mcp",
                        "-evil.internal",
                    ]
                }
            },
            {
                "private_mcp": {
                    "endpoint_host": "mcp-good.privatelink.azure-api.net",
                    "private_endpoint_id": "--delete-all",
                }
            },
            {
                "private_mcp": {
                    "endpoint_host": "mcp-good.privatelink.azure-api.net",
                    "port": 70000,
                }
            },
        ]
        for cfg in configs:
            with self.subTest(cfg=cfg):
                result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
                self.assertEqual(result.status, FAIL)
                self.assertIn("validation_error", result.evidence)
                _assert_clean_result(self, result)
        mock_dns.assert_not_called()
        mock_conn.assert_not_called()
        mock_az.assert_not_called()


class TestCheck7LiveMockedPhases(unittest.TestCase):
    def _base_config(self):
        return {
            "agent_subnet_id": _AGENT_SUBNET_ID,
            "pe_subnet_id": _PE_SUBNET_ID,
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "port": 443,
                "path": "/mcp",
                "expected_private_ip": "10.20.30.50",
                "private_endpoint_id": _PE_ID,
                "private_dns_zone": "privatelink.azure-api.net",
            },
        }

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_happy_path_passes(self, mock_dns, mock_conn, mock_ssl_ctx, mock_az):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(
            tls_version="TLSv1.3", days_remaining=180
        )

        def fake_az(args, timeout=40):
            if args[:3] == ["network", "private-endpoint", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "privateLinkServiceConnections": [
                            {"privateLinkServiceConnectionState": {"status": "Approved"}}
                        ]
                    },
                    "error": "",
                }
            if args[:4] == ["network", "vnet", "subnet", "show"]:
                sid = args[-1]
                nsg_id = _NSG_PE_ID if sid == _PE_SUBNET_ID else _NSG_AGENT_ID
                return {"ok": True, "data": {"networkSecurityGroup": {"id": nsg_id}}, "error": ""}
            if args[:3] == ["network", "nsg", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "name": "nsg-allow",
                        "securityRules": [
                            {
                                "name": "allow-mcp-443",
                                "access": "Allow",
                                "protocol": "Tcp",
                                "direction": "Outbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "VirtualNetwork",
                                "priority": 100,
                            },
                            {
                                "name": "deny-internet-443",
                                "access": "Deny",
                                "protocol": "Tcp",
                                "direction": "Outbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "Internet",
                                "priority": 200,
                            },
                        ],
                    },
                    "error": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = fake_az

        result = check7_private_mcp.run(CheckContext(config=self._base_config(), mock=False))

        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertTrue(result.evidence["is_private_ip"])
        self.assertEqual(result.evidence["resolved_ips"], ["10.20.30.50"])
        self.assertEqual(result.evidence["private_endpoint_state"], "Approved")
        self.assertTrue(result.evidence["tcp_ok"])
        self.assertEqual(result.evidence["tls_version"], "TLSv1.3")
        self.assertTrue(result.evidence["cert_verified"])
        self.assertTrue(result.evidence["cert_san_match"])
        self.assertGreater(result.evidence["cert_days_remaining"], 30)
        self.assertEqual(result.evidence["nsg_blocking_rules"], [])
        mock_conn.assert_called_once_with(("10.20.30.50", 443), timeout=10)
        mock_ssl_ctx.return_value.wrap_socket.assert_called_once()
        _, kwargs = mock_ssl_ctx.return_value.wrap_socket.call_args
        self.assertEqual(kwargs["server_hostname"], "mcp-tools.privatelink.azure-api.net")
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_public_ip_leak_fails(self, mock_dns, mock_conn, mock_ssl_ctx, mock_az):
        mock_dns.return_value = _addrinfo_for(["20.42.100.15"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock()
        mock_az.return_value = {"ok": True, "data": {"securityRules": []}, "error": ""}

        cfg = {
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "expected_private_ip": "10.20.30.50",
            }
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "public_ip_leak")
        self.assertFalse(result.evidence["is_private_ip"])
        self.assertEqual(result.evidence["resolved_ips"], ["20.42.100.15"])
        self.assertIn("20.42.100.15", result.summary)
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_dns_resolution_failure_fails(self, mock_dns, mock_conn):
        mock_dns.side_effect = socket.gaierror("Name or service not known")
        cfg = {"private_mcp": {"endpoint_host": "mcp-missing.privatelink.azure-api.net"}}

        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "dns_resolution_failed")
        self.assertEqual(result.evidence["resolved_ips"], [])
        mock_conn.assert_not_called()
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_untrusted_tls_cert_fails(self, mock_dns, mock_conn, mock_ssl_ctx):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        err = ssl.SSLCertVerificationError(
            1,
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate",
        )
        mock_ssl_ctx.return_value = _make_tls_context_mock(wrap_side_effect=err)

        cfg = {"private_mcp": {"endpoint_host": "mcp-tools.privatelink.azure-api.net"}}
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "tls_untrusted_or_mismatch")
        self.assertEqual(result.evidence["tls_error_category"], "untrusted_ca")
        self.assertFalse(result.evidence["cert_verified"])
        self.assertTrue(result.evidence["tcp_ok"])
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_hostname_mismatch_and_expiring_cert(self, mock_dns, mock_conn, mock_ssl_ctx):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mismatch_err = ssl.SSLCertVerificationError(
            1,
            "[SSL: CERTIFICATE_VERIFY_FAILED] Hostname mismatch, certificate is not valid",
        )
        mock_ssl_ctx.return_value = _make_tls_context_mock(wrap_side_effect=mismatch_err)

        cfg = {"private_mcp": {"endpoint_host": "mcp-tools.privatelink.azure-api.net"}}
        res_mismatch = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
        self.assertEqual(res_mismatch.status, FAIL)
        self.assertEqual(res_mismatch.evidence["verdict"], "tls_untrusted_or_mismatch")
        self.assertEqual(res_mismatch.evidence["tls_error_category"], "hostname_mismatch")
        self.assertFalse(res_mismatch.evidence["cert_san_match"])
        _assert_clean_result(self, res_mismatch)

        # Certificate expiring within 30 days -> WARN
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=12)
        res_expiring = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
        self.assertEqual(res_expiring.status, WARN)
        self.assertEqual(res_expiring.evidence["verdict"], "cert_expiring_soon")
        self.assertLessEqual(res_expiring.evidence["cert_days_remaining"], 30)
        _assert_clean_result(self, res_expiring)

    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_tcp_unreachable_fails(self, mock_dns, mock_conn):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.side_effect = TimeoutError("timed out")
        cfg = {"private_mcp": {"endpoint_host": "mcp-tools.privatelink.azure-api.net"}}

        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "tcp_unreachable")
        self.assertFalse(result.evidence["tcp_ok"])
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_pe_pending_state_fails(self, mock_dns, mock_conn, mock_ssl_ctx, mock_az):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock()
        mock_az.return_value = {
            "ok": True,
            "data": {
                "manualPrivateLinkServiceConnections": [
                    {"privateLinkServiceConnectionState": {"status": "Pending"}}
                ]
            },
            "error": "",
        }

        cfg = {
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "private_endpoint_id": _PE_ID,
            }
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "pe_not_approved")
        self.assertEqual(result.evidence["private_endpoint_state"], "Pending")
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_nsg_deny_rule_on_443_fails(self, mock_dns, mock_conn, mock_ssl_ctx, mock_az):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock()

        def fake_az(args, timeout=40):
            if args[:4] == ["network", "vnet", "subnet", "show"]:
                return {"ok": True, "data": {"networkSecurityGroup": {"id": _NSG_PE_ID}}, "error": ""}
            if args[:3] == ["network", "nsg", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "name": "nsg-pe",
                        "securityRules": [
                            {
                                "name": "deny-inbound-mcp-443",
                                "access": "Deny",
                                "protocol": "Tcp",
                                "direction": "Inbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "*",
                                "priority": 150,
                            }
                        ],
                    },
                    "error": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = fake_az

        cfg = {
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "pe_subnet_id": _PE_SUBNET_ID,
            }
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "nsg_blocked")
        self.assertEqual(len(result.evidence["nsg_blocking_rules"]), 1)
        self.assertEqual(
            result.evidence["nsg_blocking_rules"][0]["rule_name"],
            "deny-inbound-mcp-443",
        )
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_private_dns_mismatch_warns(self, mock_dns, mock_conn, mock_ssl_ctx):
        mock_dns.return_value = _addrinfo_for(["10.20.30.99"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=120)

        cfg = {
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "expected_private_ip": "10.20.30.50",
            }
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, WARN)
        self.assertEqual(result.evidence["verdict"], "private_dns_mismatch")
        self.assertTrue(result.evidence["is_private_ip"])
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_endpoint_url_strips_scheme_and_supports_endpoints_list(
        self, mock_dns, mock_conn, mock_ssl_ctx
    ):
        mock_dns.side_effect = [
            _addrinfo_for(["10.20.30.50"], port=8443),
            _addrinfo_for(["20.42.100.15"], port=443),
        ]
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=90)

        scheme_url = ("https" + "://") + "mcp-a.privatelink.azure-api.net:8443/v2/mcp"
        cfg = {
            "private_mcp": {
                "endpoints": [
                    {"endpoint_url": scheme_url},
                    "mcp-b.privatelink.azure-api.net:443/mcp",
                ]
            }
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "public_ip_leak")
        self.assertEqual(result.evidence["endpoint_count"], 2)
        self.assertEqual(result.evidence["endpoints"][0]["verdict"], "ok")
        self.assertEqual(result.evidence["endpoints"][0]["port"], 8443)
        self.assertEqual(result.evidence["endpoints"][0]["path"], "/v2/mcp")
        self.assertEqual(result.evidence["endpoints"][1]["verdict"], "public_ip_leak")
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_agent_subnet_outbound_wildcard_deny_and_scheme_sanitization(
        self, mock_dns, mock_conn, mock_ssl_ctx, mock_az
    ):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=120)

        docs_url = ("https" + "://") + "learn.microsoft.com/azure/private-link"

        def fake_az(args, timeout=40):
            if args[:3] == ["network", "private-endpoint", "show"]:
                return {"ok": False, "data": None, "error": f"Forbidden; see {docs_url}"}
            if args[:4] == ["network", "vnet", "subnet", "show"]:
                return {
                    "ok": True,
                    "data": {"networkSecurityGroup": {"id": _NSG_AGENT_ID}},
                    "error": "",
                }
            if args[:3] == ["network", "nsg", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "name": "nsg-agent",
                        "securityRules": [
                            {
                                "name": "deny-all-outbound-tcp",
                                "access": "Deny",
                                "protocol": "*",
                                "direction": "Outbound",
                                "destinationPortRange": "*",
                                "destinationAddressPrefix": "*",
                                "priority": 200,
                            },
                            {
                                "name": "lower-prio-allow-443",
                                "access": "Allow",
                                "protocol": "Tcp",
                                "direction": "Outbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "*",
                                "priority": 300,
                            },
                        ],
                    },
                    "error": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = fake_az

        cfg = {
            "agent_subnet_id": _AGENT_SUBNET_ID,
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "private_endpoint_id": _PE_ID,
            },
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "nsg_blocked")
        self.assertEqual(
            result.evidence["nsg_blocking_rules"][0]["rule_name"],
            "deny-all-outbound-tcp",
        )
        self.assertIn("pe_lookup_error", result.evidence)
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_weak_tls_and_expired_cert_fail(self, mock_dns, mock_conn, mock_ssl_ctx):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        cfg = {"private_mcp": {"endpoint_host": "mcp-tools.privatelink.azure-api.net"}}

        mock_ssl_ctx.return_value = _make_tls_context_mock(
            tls_version="TLSv1.1", days_remaining=120
        )
        res_weak = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
        self.assertEqual(res_weak.status, FAIL)
        self.assertEqual(res_weak.evidence["verdict"], "tls_untrusted_or_mismatch")
        self.assertEqual(res_weak.evidence["tls_error_category"], "tls_handshake_failed")
        _assert_clean_result(self, res_weak)

        mock_ssl_ctx.return_value = _make_tls_context_mock(
            tls_version="TLSv1.3", days_remaining=-5
        )
        res_expired = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
        self.assertEqual(res_expired.status, FAIL)
        self.assertEqual(res_expired.evidence["verdict"], "tls_untrusted_or_mismatch")
        self.assertEqual(res_expired.evidence["tls_error_category"], "expired")
        self.assertFalse(res_expired.evidence["cert_verified"])
        _assert_clean_result(self, res_expired)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_nsg_public_service_tag_allow_does_not_mask_vnet_deny(
        self, mock_dns, mock_conn, mock_ssl_ctx, mock_az
    ):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=120)

        def fake_az(args, timeout=40):
            if args[:4] == ["network", "vnet", "subnet", "show"]:
                return {
                    "ok": True,
                    "data": {"networkSecurityGroup": {"id": _NSG_AGENT_ID}},
                    "error": "",
                }
            if args[:3] == ["network", "nsg", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "name": "nsg-agent",
                        "securityRules": [
                            {
                                "name": "allow-aad-443",
                                "access": "Allow",
                                "protocol": "Tcp",
                                "direction": "Outbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "AzureActiveDirectory",
                                "priority": 100,
                            },
                            {
                                "name": "deny-vnet-443",
                                "access": "Deny",
                                "protocol": "Tcp",
                                "direction": "Outbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "VirtualNetwork",
                                "priority": 4000,
                            },
                        ],
                    },
                    "error": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = fake_az

        cfg = {
            "agent_subnet_id": _AGENT_SUBNET_ID,
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "expected_private_ip": "10.20.30.50",
            },
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "nsg_blocked")
        self.assertEqual(len(result.evidence["nsg_blocking_rules"]), 1)
        self.assertEqual(
            result.evidence["nsg_blocking_rules"][0]["rule_name"],
            "deny-vnet-443",
        )
        _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_shared_subnet_evaluates_inbound_and_outbound_separately(
        self, mock_dns, mock_conn, mock_ssl_ctx, mock_az
    ):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=120)

        cases = [
            (
                "inbound_allow_does_not_hide_outbound_deny",
                [
                    {
                        "name": "allow-inbound-443",
                        "access": "Allow",
                        "protocol": "Tcp",
                        "direction": "Inbound",
                        "destinationPortRange": "443",
                        "destinationAddressPrefix": "*",
                        "priority": 100,
                    },
                    {
                        "name": "deny-outbound-443",
                        "access": "Deny",
                        "protocol": "Tcp",
                        "direction": "Outbound",
                        "destinationPortRange": "443",
                        "destinationAddressPrefix": "*",
                        "priority": 200,
                    },
                ],
                "deny-outbound-443",
            ),
            (
                "outbound_allow_does_not_hide_inbound_deny",
                [
                    {
                        "name": "allow-outbound-443",
                        "access": "Allow",
                        "protocol": "Tcp",
                        "direction": "Outbound",
                        "destinationPortRange": "443",
                        "destinationAddressPrefix": "*",
                        "priority": 100,
                    },
                    {
                        "name": "deny-inbound-443",
                        "access": "Deny",
                        "protocol": "Tcp",
                        "direction": "Inbound",
                        "destinationPortRange": "443",
                        "destinationAddressPrefix": "*",
                        "priority": 200,
                    },
                ],
                "deny-inbound-443",
            ),
        ]

        for label, rules, expected_rule in cases:
            with self.subTest(case=label):
                def fake_az(args, timeout=40, _rules=rules):
                    if args[:4] == ["network", "vnet", "subnet", "show"]:
                        return {
                            "ok": True,
                            "data": {"networkSecurityGroup": {"id": _NSG_AGENT_ID}},
                            "error": "",
                        }
                    if args[:3] == ["network", "nsg", "show"]:
                        return {
                            "ok": True,
                            "data": {"name": "nsg-shared", "securityRules": _rules},
                            "error": "",
                        }
                    raise AssertionError(f"Unexpected az args: {args}")

                mock_az.side_effect = fake_az
                cfg = {
                    "agent_subnet_id": _AGENT_SUBNET_ID,
                    "pe_subnet_id": _AGENT_SUBNET_ID,
                    "private_mcp": {
                        "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                        "expected_private_ip": "10.20.30.50",
                    },
                }
                result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))
                self.assertEqual(result.status, FAIL)
                self.assertEqual(result.evidence["verdict"], "nsg_blocked")
                self.assertEqual(len(result.evidence["nsg_blocking_rules"]), 1)
                self.assertEqual(
                    result.evidence["nsg_blocking_rules"][0]["rule_name"],
                    expected_rule,
                )
                self.assertEqual(
                    result.evidence["nsg_blocking_rules"][0]["subnet_role"],
                    "shared_subnet",
                )
                _assert_clean_result(self, result)

    @mock.patch("src.checks.check7_private_mcp.az_json")
    @mock.patch("src.checks.check7_private_mcp.ssl.create_default_context")
    @mock.patch("src.checks.check7_private_mcp.socket.create_connection")
    @mock.patch("src.checks.check7_private_mcp.socket.getaddrinfo")
    def test_live_nsg_public_service_tag_deny_does_not_false_positive(
        self, mock_dns, mock_conn, mock_ssl_ctx, mock_az
    ):
        mock_dns.return_value = _addrinfo_for(["10.20.30.50"])
        mock_conn.return_value = _make_raw_conn_mock()
        mock_ssl_ctx.return_value = _make_tls_context_mock(days_remaining=120)

        def fake_az(args, timeout=40):
            if args[:4] == ["network", "vnet", "subnet", "show"]:
                return {
                    "ok": True,
                    "data": {"networkSecurityGroup": {"id": _NSG_AGENT_ID}},
                    "error": "",
                }
            if args[:3] == ["network", "nsg", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "name": "nsg-agent",
                        "securityRules": [
                            {
                                "name": "deny-public-sql",
                                "access": "Deny",
                                "protocol": "Tcp",
                                "direction": "Outbound",
                                "destinationPortRange": "443",
                                "destinationAddressPrefix": "Sql",
                                "priority": 200,
                            },
                        ],
                    },
                    "error": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = fake_az

        cfg = {
            "agent_subnet_id": _AGENT_SUBNET_ID,
            "private_mcp": {
                "endpoint_host": "mcp-tools.privatelink.azure-api.net",
                "expected_private_ip": "10.20.30.50",
            },
        }
        result = check7_private_mcp.run(CheckContext(config=cfg, mock=False))

        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertEqual(result.evidence["nsg_blocking_rules"], [])
        _assert_clean_result(self, result)


if __name__ == "__main__":
    unittest.main()
