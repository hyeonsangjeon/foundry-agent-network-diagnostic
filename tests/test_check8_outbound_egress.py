"""Offline unit tests for Check 8 — Outbound egress path readiness."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src.checks import check8_outbound_egress as check8
from src.checks.common import CheckContext, CheckResult, FAIL, PASS, SKIPPED, WARN
from src.redaction import redact_report

_FORBIDDEN_LEGACY_WORD = "cust" + "omer"
_SCHEME_HTTP = "ht" + "tp://"
_SCHEME_HTTPS = "ht" + "tps://"
_FORBIDDEN_HTML_TOKENS = (
    _FORBIDDEN_LEGACY_WORD,
    _SCHEME_HTTP,
    _SCHEME_HTTPS,
    "<scr" + "ipt",
    "c" + "dn",
    "sr" + "c=",
)

_SUBNET_ID = (
    "/subscriptions/11111111-2222-3333-4444-555555555555"
    "/resourceGroups/rg-agent/providers/Microsoft.Network"
    "/virtualNetworks/vnet-agent/subnets/snet-agent"
)
_RT_ID = (
    "/subscriptions/11111111-2222-3333-4444-555555555555"
    "/resourceGroups/rg-agent/providers/Microsoft.Network"
    "/routeTables/rt-agent"
)
_NSG_ID = (
    "/subscriptions/11111111-2222-3333-4444-555555555555"
    "/resourceGroups/rg-agent/providers/Microsoft.Network"
    "/networkSecurityGroups/nsg-agent"
)
_FW_ID = (
    "/subscriptions/11111111-2222-3333-4444-555555555555"
    "/resourceGroups/rg-hub/providers/Microsoft.Network"
    "/azureFirewalls/fw-hub"
)
_FW_POLICY_ID = (
    "/subscriptions/11111111-2222-3333-4444-555555555555"
    "/resourceGroups/rg-hub/providers/Microsoft.Network"
    "/firewallPolicies/fwpol-hub"
)
_NAT_GW_ID = (
    "/subscriptions/11111111-2222-3333-4444-555555555555"
    "/resourceGroups/rg-agent/providers/Microsoft.Network"
    "/natGateways/nat-agent"
)


def _assert_clean_output(test_case: unittest.TestCase, result: CheckResult) -> None:
    """Assert invariant compliance across serialized result fields."""
    test_case.assertEqual(result.id, check8.CHECK_ID)
    test_case.assertEqual(result.name, check8.CHECK_NAME)
    test_case.assertEqual(result.category, check8.CHECK_CATEGORY)
    blob = json.dumps(result.to_dict(), sort_keys=True).lower()
    for token in _FORBIDDEN_HTML_TOKENS:
        test_case.assertNotIn(token, blob, f"Forbidden token {token!r} found in output: {blob}")


class TestCheck8ExportsAndMock(unittest.TestCase):
    def test_required_exports(self):
        self.assertEqual(check8.CHECK_ID, "check8")
        self.assertEqual(check8.CHECK_NAME, "Outbound egress path readiness")
        self.assertEqual(check8.CHECK_CATEGORY, "outbound_egress")
        self.assertIn("login.microsoftonline.com", check8.DEFAULT_REQUIRED_FQDNS)
        self.assertIn("mcr.microsoft.com", check8.DEFAULT_REQUIRED_FQDNS)
        self.assertIn("AzureActiveDirectory", check8.DEFAULT_REQUIRED_SERVICE_TAGS)
        self.assertIn("VirtualNetwork", check8.DEFAULT_REQUIRED_SERVICE_TAGS)
        self.assertEqual(check8.DEFAULT_MOCK_CHECK8["verdict"], "udr_and_proxy_egress_gap")
        self.assertEqual(check8.DEFAULT_MOCK_CHECK8["proxy_host"], "proxy.contoso.internal:3128")

    def test_mock_default_scenario(self):
        ctx = CheckContext(config={}, mock=True, mock_data={})
        result = check8.run(ctx)
        self.assertEqual(result.status, WARN)
        self.assertEqual(result.evidence["verdict"], "udr_and_proxy_egress_gap")
        self.assertTrue(result.evidence["udr_forced_tunneling"])
        self.assertEqual(result.evidence["default_route_next_hop_ip"], "10.20.1.4")
        self.assertEqual(result.evidence["firewall_missing_fqdns"], ["mcr.microsoft.com"])
        self.assertEqual(result.evidence["missing_no_proxy_suffixes"], [".privatelink.azure-api.net"])
        _assert_clean_output(self, result)

    def test_mock_verdict_overrides(self):
        cases = {
            "ok": PASS,
            "nsg_blocked": FAIL,
            "firewall_blocked": FAIL,
            "firewall_tls_inspection": FAIL,
            "udr_blackhole": FAIL,
            "proxy_no_proxy_gap": FAIL,
            "udr_forced_tunnel_gap": WARN,
            "udr_and_proxy_egress_gap": WARN,
            "no_explicit_outbound": WARN,
            "partial_visibility": WARN,
        }
        for verdict, expected_status in cases.items():
            with self.subTest(verdict=verdict):
                ctx = CheckContext(
                    config={},
                    mock=True,
                    mock_data={"check8": {"verdict": verdict}},
                )
                result = check8.run(ctx)
                self.assertEqual(result.status, expected_status)
                self.assertEqual(result.evidence["verdict"], verdict)
                _assert_clean_output(self, result)

    def test_mock_override_without_explicit_verdict_synthesizes_fail(self):
        ctx = CheckContext(
            config={},
            mock=True,
            mock_data={"check8": {"nsg_blocking_rules": ["DenyInternetOut (priority 4000)"]}},
        )
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "nsg_blocked")
        _assert_clean_output(self, result)


class TestCheck8ConfigAndValidation(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_unconfigured_live_mode_returns_skipped(self, mock_az):
        ctx = CheckContext(config={}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, SKIPPED)
        mock_az.assert_not_called()
        self.assertIn("route_table_id", result.remediation)
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_placeholder_only_config_returns_skipped(self, mock_az):
        ctx = CheckContext(
            config={
                "agent_subnet_id": "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Network/virtualNetworks/<vnet>/subnets/<snet>",
                "egress": {
                    "route_table_id": "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Network/routeTables/<rt>",
                    "nsg_id": "<your-nsg>",
                    "firewall_id": "<your-fw>",
                    "proxy_host": "<optional-proxy-host.internal>:3128",
                    "required_fqdns": ["login.microsoftonline.com"],
                },
            },
            mock=False,
        )
        result = check8.run(ctx)
        self.assertEqual(result.status, SKIPPED)
        mock_az.assert_not_called()
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_invalid_and_flag_injection_arm_ids_never_call_az_json(self, mock_az):
        bad_configs = [
            {"egress": {"route_table_id": "--delete"}},
            {"egress": {"nsg_id": "/subscriptions/sub/bad;id"}},
            {"agent_subnet_id": "-g"},
            {"egress": {"firewall_id": "/subscriptions/sub/../../etc/passwd"}},
            {"egress": {"firewall_policy_id": "/subscriptions/sub/rg\n--delete"}},
        ]
        for cfg in bad_configs:
            with self.subTest(cfg=cfg):
                mock_az.reset_mock()
                ctx = CheckContext(config=cfg, mock=False)
                result = check8.run(ctx)
                self.assertIn(result.status, (FAIL, SKIPPED))
                self.assertTrue(result.evidence.get("validation_errors"))
                mock_az.assert_not_called()
                _assert_clean_output(self, result)


class TestCheck8LiveUDR(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_udr_blackhole_fails(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "routes": [
                    {
                        "name": "drop-all",
                        "addressPrefix": "0.0.0.0/0",
                        "nextHopType": "None",
                    }
                ]
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"route_table_id": _RT_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "udr_blackhole")
        self.assertTrue(result.evidence["udr_blackhole"])
        self.assertEqual(result.evidence["default_route_next_hop_type"], "None")
        mock_az.assert_called_once_with(["network", "route-table", "show", "--ids", _RT_ID])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_udr_forced_tunnel_virtual_appliance_warns_gap(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "routes": [
                    {
                        "name": "to-nva",
                        "addressPrefix": "0.0.0.0/0",
                        "nextHopType": "VirtualAppliance",
                        "nextHopIpAddress": "10.20.1.4",
                    }
                ]
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"route_table_id": _RT_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, WARN)
        self.assertEqual(result.evidence["verdict"], "udr_forced_tunnel_gap")
        self.assertTrue(result.evidence["udr_forced_tunneling"])
        self.assertEqual(result.evidence["default_route_next_hop_ip"], "10.20.1.4")
        self.assertIn("AzureActiveDirectory", result.evidence["missing_bypass_routes"])
        self.assertIn("Storage", result.evidence["missing_bypass_routes"])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_udr_forced_tunnel_with_bypass_but_uninspected_nva_warns_partial(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "routes": [
                    {
                        "name": "to-nva",
                        "addressPrefix": "0.0.0.0/0",
                        "nextHopType": "VirtualAppliance",
                        "nextHopIpAddress": "10.20.1.4",
                    },
                    {
                        "name": "azure-bypass",
                        "addressPrefix": "AzureCloud",
                        "nextHopType": "Internet",
                    },
                ]
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"route_table_id": _RT_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, WARN)
        self.assertEqual(result.evidence["verdict"], "partial_visibility")
        self.assertEqual(result.evidence["missing_bypass_routes"], [])
        _assert_clean_output(self, result)


    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_udr_forced_tunnel_with_inspected_healthy_firewall_passes(self, mock_az):
        def _fake_az(args):
            if args[:3] == ["network", "route-table", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "routes": [
                            {
                                "name": "to-fw",
                                "addressPrefix": "0.0.0.0/0",
                                "nextHopType": "VirtualAppliance",
                                "nextHopIpAddress": "10.20.1.4",
                            }
                        ]
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:3] == ["network", "firewall", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "applicationRuleCollections": [
                            {
                                "name": "allow-foundry",
                                "priority": 100,
                                "action": {"type": "Allow"},
                                "rules": [
                                    {
                                        "name": "all-required",
                                        "targetFqdns": [
                                            "login.microsoftonline.com",
                                            "mcr.microsoft.com",
                                            "*.azure.com",
                                            "*.windows.net",
                                        ],
                                    }
                                ],
                            }
                        ],
                        "networkRuleCollections": [],
                    },
                    "error": "",
                    "raw": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = _fake_az
        ctx = CheckContext(
            config={"egress": {"route_table_id": _RT_ID, "firewall_id": _FW_ID}},
            mock=False,
        )
        result = check8.run(ctx)
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertTrue(result.evidence["udr_forced_tunneling"])
        self.assertTrue(result.evidence["firewall_inspected"])
        _assert_clean_output(self, result)


class TestCheck8LiveNSG(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_nsg_outbound_deny_internet_443_without_allow_fails(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "securityRules": [
                    {
                        "name": "DenyInternetHttps",
                        "direction": "Outbound",
                        "access": "Deny",
                        "priority": 4000,
                        "protocol": "Tcp",
                        "destinationAddressPrefix": "Internet",
                        "destinationPortRange": "443",
                    }
                ]
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"nsg_id": _NSG_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "nsg_blocked")
        self.assertTrue(result.evidence["nsg_blocking_rules"])
        self.assertIn("AzureActiveDirectory", result.evidence["missing_service_tags"])
        self.assertIn("Storage", result.evidence["missing_service_tags"])
        self.assertNotIn("VirtualNetwork", result.evidence["missing_service_tags"])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_nsg_higher_priority_allow_rules_cover_required_tags_passes(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "securityRules": [
                    {
                        "name": "DenyInternetAll",
                        "direction": "Outbound",
                        "access": "Deny",
                        "priority": 4000,
                        "protocol": "*",
                        "destinationAddressPrefix": "Internet",
                        "destinationPortRange": "*",
                    },
                    {
                        "name": "AllowAAD",
                        "direction": "Outbound",
                        "access": "Allow",
                        "priority": 100,
                        "protocol": "Tcp",
                        "destinationAddressPrefix": "AzureActiveDirectory",
                        "destinationPortRange": "443",
                    },
                    {
                        "name": "AllowStorage",
                        "direction": "Outbound",
                        "access": "Allow",
                        "priority": 110,
                        "protocol": "Tcp",
                        "destinationAddressPrefix": "Storage",
                        "destinationPortRange": "443",
                    },
                ]
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(
            config={
                "egress": {
                    "nsg_id": _NSG_ID,
                    "required_service_tags": ["AzureActiveDirectory", "Storage", "VirtualNetwork"],
                }
            },
            mock=False,
        )
        result = check8.run(ctx)
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertEqual(result.evidence["nsg_blocking_rules"], [])
        self.assertEqual(result.evidence["missing_service_tags"], [])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_nsg_lower_priority_allow_below_deny_still_fails(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "securityRules": [
                    {
                        "name": "DenyInternetFirst",
                        "direction": "Outbound",
                        "access": "Deny",
                        "priority": 200,
                        "protocol": "Tcp",
                        "destinationAddressPrefix": "Internet",
                        "destinationPortRange": "443",
                    },
                    {
                        "name": "AllowStorageTooLate",
                        "direction": "Outbound",
                        "access": "Allow",
                        "priority": 300,
                        "protocol": "Tcp",
                        "destinationAddressPrefix": "Storage",
                        "destinationPortRange": "443",
                    },
                ]
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(
            config={
                "egress": {
                    "nsg_id": _NSG_ID,
                    "required_service_tags": ["Storage"],
                }
            },
            mock=False,
        )
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "nsg_blocked")
        self.assertEqual(result.evidence["missing_service_tags"], ["Storage"])
        _assert_clean_output(self, result)


class TestCheck8LiveFirewall(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_missing_required_fqdn_fails(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "threatIntelMode": "Alert",
                "applicationRuleCollections": [
                    {
                        "name": "foundry-allow",
                        "priority": 200,
                        "action": {"type": "Allow"},
                        "rules": [
                            {
                                "name": "allow-azure",
                                "protocols": [{"protocolType": "Https", "port": 443}],
                                "targetFqdns": [
                                    "login.microsoftonline.com",
                                    "*.azure.com",
                                    "*.windows.net",
                                ],
                            }
                        ],
                    }
                ],
                "networkRuleCollections": [],
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"firewall_id": _FW_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "firewall_blocked")
        self.assertTrue(result.evidence["firewall_inspected"])
        self.assertEqual(result.evidence["firewall_missing_fqdns"], ["mcr.microsoft.com"])
        self.assertFalse(result.evidence["firewall_tls_inspection_enabled"])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_allows_all_required_fqdns_with_wildcards_passes(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "applicationRuleCollections": [
                    {
                        "name": "foundry-allow",
                        "priority": 100,
                        "action": {"type": "Allow"},
                        "rules": [
                            {
                                "name": "allow-all-foundry",
                                "protocols": [{"protocolType": "Https", "port": 443}],
                                "targetFqdns": [
                                    "login.microsoftonline.com",
                                    "mcr.microsoft.com",
                                    "*.azure.com",
                                    "*.windows.net",
                                ],
                            }
                        ],
                    }
                ],
                "networkRuleCollections": [],
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"firewall_id": _FW_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertEqual(result.evidence["firewall_missing_fqdns"], [])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_policy_tls_inspection_enabled_fails(self, mock_az):
        def _fake_az(args):
            if args[:3] == ["network", "firewall", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "firewallPolicy": {"id": _FW_POLICY_ID},
                        "applicationRuleCollections": [],
                        "networkRuleCollections": [],
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:4] == ["network", "firewall", "policy", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "transportSecurity": {
                            "certificateAuthority": {
                                "name": "corp-mitm-ca",
                            }
                        },
                        "ruleCollectionGroups": [],
                    },
                    "error": "",
                    "raw": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = _fake_az
        ctx = CheckContext(config={"egress": {"firewall_id": _FW_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "firewall_tls_inspection")
        self.assertTrue(result.evidence["firewall_tls_inspection_enabled"])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_rule_terminate_tls_fails(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "applicationRuleCollections": [
                    {
                        "name": "foundry-tls-mitm",
                        "priority": 100,
                        "action": {"type": "Allow"},
                        "rules": [
                            {
                                "name": "inspect-all",
                                "terminateTLS": True,
                                "targetFqdns": ["*"],
                            }
                        ],
                    }
                ],
                "networkRuleCollections": [],
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"firewall_id": _FW_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "firewall_tls_inspection")
        self.assertTrue(result.evidence["firewall_tls_inspection_enabled"])
        _assert_clean_output(self, result)


    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_higher_priority_deny_overrides_allow(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "applicationRuleCollections": [
                    {
                        "name": "deny-mcr",
                        "priority": 100,
                        "action": {"type": "Deny"},
                        "rules": [
                            {
                                "name": "block-mcr",
                                "targetFqdns": ["mcr.microsoft.com"],
                            }
                        ],
                    },
                    {
                        "name": "allow-all",
                        "priority": 200,
                        "action": {"type": "Allow"},
                        "rules": [
                            {
                                "name": "allow-wild",
                                "targetFqdns": ["*"],
                            }
                        ],
                    },
                ],
                "networkRuleCollections": [],
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"egress": {"firewall_id": _FW_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "firewall_blocked")
        self.assertEqual(result.evidence["firewall_missing_fqdns"], ["mcr.microsoft.com"])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_policy_rule_collection_group_chain_passes(self, mock_az):
        rcg_id = _FW_POLICY_ID + "/ruleCollectionGroups/DefaultApplicationRuleCollectionGroup"

        def _fake_az(args):
            if args[:3] == ["network", "firewall", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "firewallPolicy": {"id": _FW_POLICY_ID},
                        "applicationRuleCollections": [],
                        "networkRuleCollections": [],
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:4] == ["network", "firewall", "policy", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "threatIntelMode": "Alert",
                        "ruleCollectionGroups": [{"id": rcg_id}],
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:5] == ["network", "firewall", "policy", "rule-collection-group", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "ruleCollections": [
                            {
                                "ruleCollectionType": "FirewallPolicyFilterRuleCollection",
                                "priority": 150,
                                "action": {"type": "Allow"},
                                "rules": [
                                    {
                                        "ruleType": "ApplicationRule",
                                        "targetFqdns": [
                                            "login.microsoftonline.com",
                                            "mcr.microsoft.com",
                                            "*.azure.com",
                                            "*.windows.net",
                                        ],
                                    }
                                ],
                            }
                        ]
                    },
                    "error": "",
                    "raw": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = _fake_az
        ctx = CheckContext(config={"egress": {"firewall_id": _FW_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertEqual(mock_az.call_count, 3)
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_firewall_policy_rcg_priority_overrides_inner_collection_priority(self, mock_az):
        rcg1_id = _FW_POLICY_ID + "/ruleCollectionGroups/RcgHighPriorityDeny"
        rcg2_id = _FW_POLICY_ID + "/ruleCollectionGroups/RcgLowerPriorityAllow"

        def _fake_az(args):
            if args[:4] == ["network", "firewall", "policy", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "threatIntelMode": "Alert",
                        # Deliberately list lower-priority RCG2 before higher-priority RCG1
                        "ruleCollectionGroups": [{"id": rcg2_id}, {"id": rcg1_id}],
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:5] == ["network", "firewall", "policy", "rule-collection-group", "show"]:
                if args[-1] == rcg1_id:
                    return {
                        "ok": True,
                        "data": {
                            "priority": 100,
                            "ruleCollections": [
                                {
                                    "ruleCollectionType": "FirewallPolicyFilterRuleCollection",
                                    "priority": 500,
                                    "action": {"type": "Deny"},
                                    "rules": [
                                        {
                                            "ruleType": "ApplicationRule",
                                            "targetFqdns": ["mcr.microsoft.com"],
                                        }
                                    ],
                                }
                            ],
                        },
                        "error": "",
                        "raw": "",
                    }
                if args[-1] == rcg2_id:
                    return {
                        "ok": True,
                        "data": {
                            "priority": 200,
                            "ruleCollections": [
                                {
                                    "ruleCollectionType": "FirewallPolicyFilterRuleCollection",
                                    "priority": 100,
                                    "action": {"type": "Allow"},
                                    "rules": [
                                        {
                                            "ruleType": "ApplicationRule",
                                            "targetFqdns": ["*"],
                                        }
                                    ],
                                }
                            ],
                        },
                        "error": "",
                        "raw": "",
                    }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = _fake_az
        ctx = CheckContext(config={"egress": {"firewall_policy_id": _FW_POLICY_ID}}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "firewall_blocked")
        self.assertEqual(result.evidence["firewall_missing_fqdns"], ["mcr.microsoft.com"])
        _assert_clean_output(self, result)


class TestCheck8LiveProxyAndSubnet(unittest.TestCase):
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_proxy_with_credentials_and_missing_no_proxy_fails_and_scrubs_secret(self, mock_az):
        proxy_with_secret = _SCHEME_HTTP + "alice:s3cr3t@proxy.corp.internal:3128"
        env = {
            "HTTPS_PROXY": proxy_with_secret,
            "NO_PROXY": "localhost,127.0.0.1,168.63.129.16",
        }
        with patch.dict(os.environ, env, clear=True):
            ctx = CheckContext(
                config={
                    "private_mcp": {
                        "private_dns_zone": "privatelink.azure-api.net",
                    }
                },
                mock=False,
            )
            result = check8.run(ctx)

        mock_az.assert_not_called()
        self.assertEqual(result.status, FAIL)
        self.assertEqual(result.evidence["verdict"], "proxy_no_proxy_gap")
        self.assertTrue(result.evidence["proxy_configured"])
        self.assertEqual(result.evidence["proxy_host"], "proxy.corp.internal:3128")
        self.assertTrue(result.evidence["proxy_credentials_scrubbed"])
        self.assertIn(".privatelink.azure-api.net", result.evidence["missing_no_proxy_suffixes"])

        serialized = json.dumps(result.to_dict(), sort_keys=True)
        self.assertNotIn("s3cr3t", serialized)
        self.assertNotIn("alice", serialized)
        self.assertNotIn(_SCHEME_HTTP, serialized.lower())
        self.assertNotIn(_SCHEME_HTTPS, serialized.lower())
        _assert_clean_output(self, result)

    @patch("src.checks.check8_outbound_egress.az_json")
    def test_proxy_with_complete_no_proxy_passes(self, mock_az):
        env = {
            "HTTPS_PROXY": _SCHEME_HTTPS + "proxy.corp.internal:8443",
            "NO_PROXY": "localhost,127.0.0.1,168.63.129.16,.privatelink.azure-api.net,.contoso.example",
        }
        with patch.dict(os.environ, env, clear=True):
            ctx = CheckContext(
                config={
                    "backend_fqdn": "llm.contoso-apim.contoso.example",
                    "private_mcp": {
                        "private_dns_zone": "privatelink.azure-api.net",
                    },
                },
                mock=False,
            )
            result = check8.run(ctx)

        mock_az.assert_not_called()
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertEqual(result.evidence["proxy_host"], "proxy.corp.internal:8443")
        self.assertEqual(result.evidence["missing_no_proxy_suffixes"], [])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_subnet_default_outbound_false_without_nat_gateway_warns(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "defaultOutboundAccess": False,
                "natGateway": None,
                "routeTable": None,
                "networkSecurityGroup": None,
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"agent_subnet_id": _SUBNET_ID}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, WARN)
        self.assertEqual(result.evidence["verdict"], "no_explicit_outbound")
        self.assertFalse(result.evidence["default_outbound_access"])
        self.assertFalse(result.evidence["nat_gateway_attached"])
        mock_az.assert_called_once_with(["network", "vnet", "subnet", "show", "--ids", _SUBNET_ID])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_subnet_default_outbound_false_with_nat_gateway_passes(self, mock_az):
        mock_az.return_value = {
            "ok": True,
            "data": {
                "defaultOutboundAccess": False,
                "natGateway": {"id": _NAT_GW_ID},
                "routeTable": None,
                "networkSecurityGroup": None,
            },
            "error": "",
            "raw": "",
        }
        ctx = CheckContext(config={"agent_subnet_id": _SUBNET_ID}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertTrue(result.evidence["nat_gateway_attached"])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_subnet_auto_discovers_rt_and_nsg_end_to_end(self, mock_az):
        def _fake_az(args):
            if args[:4] == ["network", "vnet", "subnet", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "defaultOutboundAccess": False,
                        "natGateway": {"id": _NAT_GW_ID},
                        "routeTable": {"id": _RT_ID},
                        "networkSecurityGroup": {"id": _NSG_ID},
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:3] == ["network", "route-table", "show"]:
                return {
                    "ok": True,
                    "data": {
                        "routes": [
                            {
                                "name": "default-inet",
                                "addressPrefix": "0.0.0.0/0",
                                "nextHopType": "Internet",
                            }
                        ]
                    },
                    "error": "",
                    "raw": "",
                }
            if args[:3] == ["network", "nsg", "show"]:
                return {
                    "ok": True,
                    "data": {"securityRules": []},
                    "error": "",
                    "raw": "",
                }
            raise AssertionError(f"Unexpected az args: {args}")

        mock_az.side_effect = _fake_az
        ctx = CheckContext(config={"agent_subnet_id": _SUBNET_ID}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertTrue(result.evidence["subnet_inspected"])
        self.assertTrue(result.evidence["udr_inspected"])
        self.assertTrue(result.evidence["nsg_inspected"])
        self.assertEqual(mock_az.call_count, 3)
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_az_error_strips_url_scheme_and_secrets_and_skips(self, mock_az):
        mock_az.return_value = {
            "ok": False,
            "data": None,
            "error": (
                "AuthorizationFailed: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.sig123456 "
                + _SCHEME_HTTPS
                + "aka.ms/azure-rbac-help"
            ),
            "raw": "",
        }
        ctx = CheckContext(config={"agent_subnet_id": _SUBNET_ID}, mock=False)
        result = check8.run(ctx)
        self.assertEqual(result.status, SKIPPED)
        serialized = json.dumps(result.to_dict(), sort_keys=True)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", serialized)
        self.assertNotIn(_SCHEME_HTTPS, serialized.lower())
        _assert_clean_output(self, result)


    @patch("src.checks.check8_outbound_egress.az_json")
    def test_proxy_exact_backend_fqdn_in_no_proxy_passes(self, mock_az):
        with patch.dict(os.environ, {}, clear=True):
            ctx = CheckContext(
                config={
                    "backend_fqdn": "llm.contoso-apim.contoso.example",
                    "egress": {
                        "proxy_host": "proxy.corp.internal:3128",
                        "no_proxy": [
                            "168.63.129.16",
                            ".privatelink.azure-api.net",
                            "llm.contoso-apim.contoso.example",
                        ],
                    },
                },
                mock=False,
            )
            result = check8.run(ctx)

        mock_az.assert_not_called()
        self.assertEqual(result.status, PASS)
        self.assertEqual(result.evidence["verdict"], "ok")
        self.assertEqual(result.evidence["missing_no_proxy_suffixes"], [])
        _assert_clean_output(self, result)

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.checks.check8_outbound_egress.az_json")
    def test_invalid_proxy_host_records_validation_error(self, mock_az):
        ctx = CheckContext(
            config={"egress": {"proxy_host": "--evil-flag"}},
            mock=False,
        )
        result = check8.run(ctx)
        mock_az.assert_not_called()
        self.assertIn(result.status, (FAIL, SKIPPED))
        self.assertTrue(result.evidence.get("validation_errors"))
        _assert_clean_output(self, result)

    def test_redaction_preserves_structure_and_masks_private_values(self):
        ctx = CheckContext(config={}, mock=True, mock_data={})
        result = check8.run(ctx)
        redacted = redact_report({"checks": [result.to_dict()]}, mask_private=True)
        ev = redacted["checks"][0]["evidence"]
        self.assertEqual(ev["default_route_next_hop_ip"], "10.*.*.4")
        self.assertEqual(ev["proxy_host"], "host-****.contoso.internal:3128")
        blob = json.dumps(redacted, sort_keys=True).lower()
        for token in _FORBIDDEN_HTML_TOKENS:
            self.assertNotIn(token, blob)


if __name__ == "__main__":
    unittest.main()
