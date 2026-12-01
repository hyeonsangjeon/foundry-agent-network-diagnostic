"""Security invariants: redaction, read-only guards, input validation, and stdlib-only AST check."""

from __future__ import annotations

import ast
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src import config_loader
from src.checks import (
    check1_resolution,
    check3_connection,
    check5_dns_query,
    check6_apim_log,
)
from src.checks.common import (
    FAIL,
    SKIPPED,
    CheckContext,
    InputValidationError,
    ReadOnlyViolationError,
    az_json,
    run_cmd,
    validate_azure_resource_id,
    validate_cli_arg,
    validate_workspace_id,
)
from src.redaction import (
    mask_hostname,
    mask_private_ip,
    redact_report,
    redact_text,
    redact_value,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent


class TestRedaction(unittest.TestCase):
    def test_secrets_always_scrubbed_in_text(self):
        jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIn0.signaturePayloadXYZ"
        sub_guid = "11111111-2222-3333-4444-55555555abcd"
        tenant_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeee9876"
        sample = (
            f"Authorization: Bearer topsecret_token_999; "
            f"jwt={jwt}; "
            f"blob.core.windows.net/c?sv=2022-11-02&sig=SuperSecretSig%3D&se=2026; "
            f"SharedAccessSignature=sr=test&sig=abc; "
            f"AccountKey=Base64KeyValue==; Password=MyP@ssword1!; "
            f"Ocp-Apim-Subscription-Key: apim_key_12345; "
            f"proxyuser:proxypass@proxy.internal:3128; "
            f"/subscriptions/{sub_guid}/resourceGroups/prod-rg; "
            f"--tenant {tenant_guid}"
        )

        for mask_private in (True, False):
            out = redact_text(sample, mask_private=mask_private)
            for leaked in (
                "topsecret_token_999",
                jwt,
                "SuperSecretSig%3D",
                "Base64KeyValue==",
                "MyP@ssword1!",
                "apim_key_12345",
                "proxyuser:proxypass",
                sub_guid,
                tenant_guid,
            ):
                self.assertNotIn(leaked, out, f"leaked {leaked!r} with mask_private={mask_private}")
            self.assertIn("Bearer [REDACTED]", out)
            self.assertIn("[REDACTED_JWT]", out)
            self.assertIn("sig=[REDACTED]", out)
            self.assertIn("[REDACTED]@", out)
            self.assertIn("sub-****abcd", out)
            self.assertIn("tenant-****9876", out)

    def test_private_ips_ipv6_privatelink_and_arm_paths(self):
        self.assertEqual(mask_private_ip("10.20.30.40"), "10.*.*.40")
        self.assertEqual(mask_private_ip("172.16.5.9"), "172.*.*.9")
        self.assertEqual(mask_private_ip("192.168.1.25"), "192.168.*.25")
        self.assertEqual(mask_private_ip("20.42.100.15"), "20.42.100.15")
        self.assertEqual(mask_private_ip("fd12:3456:789a::1a2b"), "fd**:****::1a2b")
        self.assertEqual(mask_private_ip("fe80::1234"), "fd**:****::1234")

        self.assertEqual(
            mask_hostname("my-mcp.privatelink.azure-api.net"),
            "pe-****.privatelink.azure-api.net",
        )
        self.assertEqual(
            mask_hostname("llm.contoso-apim.contoso.example"),
            "host-****.contoso.example",
        )

        arm_text = (
            "/subscriptions/11111111-2222-3333-4444-55555555abcd"
            "/resourceGroups/prod-ai-rg"
            "/providers/Microsoft.Network/privateEndpoints/mcp-prod-pe "
            "resolved 10.20.30.40 and fd12:3456:789a::1a2b "
            "host my-mcp.privatelink.azure-api.net"
        )
        masked = redact_text(arm_text, mask_private=True)
        self.assertIn("/subscriptions/sub-****abcd/", masked)
        self.assertIn("/resourceGroups/rg-****/", masked)
        self.assertIn("/privateEndpoints/pe-****", masked)
        self.assertIn("10.*.*.40", masked)
        self.assertIn("fd**:****::1a2b", masked)
        self.assertIn("pe-****.privatelink.azure-api.net", masked)
        for sensitive in ("prod-ai-rg", "mcp-prod-pe", "10.20.30.40", "fd12:3456", "my-mcp."):
            self.assertNotIn(sensitive, masked)

    def test_report_redaction_idempotent_non_mutating_and_mask_private_false(self):
        sub_guid = "11111111-2222-3333-4444-55555555abcd"
        tenant_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeee9876"
        original = {
            "config_summary": {
                "subscription_id": sub_guid,
                "tenant_id": tenant_guid,
                "foundry_account": "prod-foundry",
                "backend_fqdn": "llm.prod-apim.contoso.example",
                "expected_private_vip": "10.20.30.40",
            },
            "checks": [
                {
                    "id": "check7",
                    "evidence": {
                        "endpoint_host": "my-mcp.privatelink.azure-api.net",
                        "expected_private_ip": "10.20.30.50",
                        "resolved_ips": ["10.20.30.50", "20.42.100.15"],
                        "api_key": "super_secret_api_key",
                        "note": f"Bearer secret_bearer_xyz /subscriptions/{sub_guid}/resourceGroups/rg-prod/providers/Microsoft.Network/virtualNetworks/vnet-prod",
                    },
                }
            ],
        }
        snapshot = copy.deepcopy(original)

        redacted = redact_report(original, mask_private=True)
        # Non-mutating guarantee
        self.assertEqual(original, snapshot)
        # Idempotency guarantee
        self.assertEqual(redact_report(redacted, mask_private=True), redacted)

        self.assertIs(redacted["redacted"], True)
        self.assertEqual(redacted["config_summary"]["subscription_id"], "sub-****abcd")
        self.assertEqual(redacted["config_summary"]["tenant_id"], "tenant-****9876")
        self.assertEqual(redacted["config_summary"]["expected_private_vip"], "10.*.*.40")
        ev = redacted["checks"][0]["evidence"]
        self.assertEqual(ev["api_key"], "[REDACTED]")
        self.assertEqual(ev["endpoint_host"], "pe-****.privatelink.azure-api.net")
        self.assertEqual(ev["resolved_ips"], ["10.*.*.50", "20.42.100.15"])

        # mask_private=False still scrubs secrets and subscription/tenant GUIDs
        unmasked = redact_report(original, mask_private=False)
        self.assertIs(unmasked["redacted"], False)
        self.assertEqual(unmasked["config_summary"]["subscription_id"], "sub-****abcd")
        self.assertEqual(unmasked["config_summary"]["tenant_id"], "tenant-****9876")
        self.assertEqual(unmasked["config_summary"]["expected_private_vip"], "10.20.30.40")
        ev_u = unmasked["checks"][0]["evidence"]
        self.assertEqual(ev_u["api_key"], "[REDACTED]")
        self.assertNotIn("secret_bearer_xyz", ev_u["note"])
        self.assertNotIn(sub_guid, ev_u["note"])
        self.assertEqual(ev_u["endpoint_host"], "my-mcp.privatelink.azure-api.net")

    def test_expanded_auth_headers_secrets_guids_placeholders_and_ip_variants(self):
        sub_guid = "11111111-2222-3333-4444-55555555abcd"
        tenant_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeee9876"

        # Auth headers across schemes (including Proxy-Authorization) + idempotency
        auth_cases = [
            ("Proxy-Authorization: Basic dXNlcjpwYXNz", "Proxy-Authorization: [REDACTED]", "dXNlcjpwYXNz"),
            ("Authorization: SharedKey acct:base64==", "Authorization: [REDACTED]", "acct:base64=="),
            ("Authorization: ApiKey sk-live-999", "Authorization: [REDACTED]", "sk-live-999"),
            ("Authorization: Token tok_secret_42", "Authorization: [REDACTED]", "tok_secret_42"),
            ("Authorization: [REDACTED]", "Authorization: [REDACTED]", "NEVER_PRESENT"),
            ("Authorization: Bearer [REDACTED]", "Authorization: Bearer [REDACTED]", "NEVER_PRESENT"),
        ]
        for raw, expected, secret in auth_cases:
            for mask_private in (True, False):
                out = redact_text(raw, mask_private=mask_private)
                self.assertEqual(out, expected, f"raw={raw!r}, mask_private={mask_private}")
                self.assertNotIn(secret, out)
                # Idempotent on second pass
                self.assertEqual(redact_text(out, mask_private=mask_private), out)

        # Case-insensitive SAS sig, expanded KV secrets, CLI/JSON/prose subscription & tenant GUIDs
        secret_sample = (
            f"blob.core.windows.net/c?SIG=UpperSasSig999&se=2026; "
            f"Server=db;Pwd=SqlPass!42; "
            f"https://gw.example/api?subscription-key=apim_sub_key_777&x=1; "
            f'{{"refresh_token": "rt_secret_888", "client_secret": "cs_secret_999", '
            f'"subscriptionId": "{sub_guid}", "tenantId": "{tenant_guid}"}}; '
            f"--subscription={sub_guid} --tenant={tenant_guid}; "
            f"The subscription '{sub_guid}' could not be found in tenant '{tenant_guid}'."
        )
        for mask_private in (True, False):
            out = redact_text(secret_sample, mask_private=mask_private)
            for leaked in (
                "UpperSasSig999",
                "SqlPass!42",
                "apim_sub_key_777",
                "rt_secret_888",
                "cs_secret_999",
                sub_guid,
                tenant_guid,
            ):
                self.assertNotIn(leaked, out, f"leaked {leaked!r} (mask_private={mask_private})")
            self.assertIn("sig=[REDACTED]", out)
            self.assertIn("sub-****abcd", out)
            self.assertIn("tenant-****9876", out)
            self.assertEqual(redact_text(out, mask_private=mask_private), out)

        # Angle-bracket bypasses cannot hide real GUIDs or secrets
        self.assertEqual(
            redact_value(f"<{sub_guid}>", mask_private=False, key_hint="subscription_id"),
            "sub-****abcd",
        )
        self.assertEqual(
            redact_value(f"<{tenant_guid}>", mask_private=False, key_hint="tenant_id"),
            "tenant-****9876",
        )
        for key_hint in ("resource_group", "endpoint_host", "expected_private_vip", "subscription_id"):
            for mask_private in (True, False):
                scrubbed = redact_value(
                    "<tag> Bearer real_secret_tok",
                    mask_private=mask_private,
                    key_hint=key_hint,
                )
                self.assertNotIn(
                    "real_secret_tok",
                    scrubbed,
                    f"leaked secret under key_hint={key_hint!r}, mask_private={mask_private}",
                )

        # Benign placeholders remain intact
        self.assertEqual(
            redact_value("<your-subscription-guid>", mask_private=True, key_hint="subscription_id"),
            "<your-subscription-guid>",
        )
        self.assertEqual(
            redact_value("10.x.x.x", mask_private=True, key_hint="expected_private_vip"),
            "10.x.x.x",
        )

        # IP keys and IP list keys fall back to redact_text for host:port / CIDR / mixed strings
        self.assertEqual(
            redact_value("10.20.30.40:443", mask_private=True, key_hint="expected_private_vip"),
            "10.*.*.40:443",
        )
        self.assertEqual(
            redact_value("10.20.30.0/24", mask_private=True, key_hint="resolved_ip"),
            "10.*.*.0/24",
        )
        self.assertEqual(
            redact_value(
                ["10.20.30.40:443", "10.20.30.0/24", "20.42.100.15"],
                mask_private=True,
                key_hint="resolved_ips",
            ),
            ["10.*.*.40:443", "10.*.*.0/24", "20.42.100.15"],
        )

    def test_boolean_credential_metadata_flags_preserved(self):
        report = {
            "checks": [
                {
                    "id": "check8",
                    "evidence": {
                        "proxy_credentials_scrubbed": True,
                        "token_redacted": False,
                        "proxy_password": "super-secret-password",
                    },
                }
            ]
        }
        redacted = redact_report(report, mask_private=True)
        ev = redacted["checks"][0]["evidence"]
        self.assertIs(ev["proxy_credentials_scrubbed"], True)
        self.assertIs(ev["token_redacted"], False)
        self.assertEqual(ev["proxy_password"], "[REDACTED]")
        self.assertEqual(redact_report(redacted, mask_private=True), redacted)

    def test_report_redaction_masks_endpoint_target_and_hosts_across_prose_idempotently(self):
        report = {
            "config_summary": {
                "foundry_account": "acme-prod-foundry",
                "foundry_project": "acme-prod-proj",
                "resource_group": "rg-acme-prod",
                "backend_fqdn": "llm.acme-apim.acme.internal",
                "expected_private_vip": "10.20.30.40",
            },
            "checks": [
                {
                    "id": "check1",
                    "summary": "VM resolves llm.acme-apim.acme.internal to 10.20.30.40 on acme-prod-foundry.",
                    "remediation": "Check DNS forwarding for llm.acme-apim.acme.internal in rg-acme-prod.",
                    "evidence": {
                        "dig_answer": "llm.acme-apim.acme.internal. 30 IN A 10.20.30.40",
                        "nslookup": "Name:\tllm.acme-apim.acme.internal\nAddress: 10.20.30.40",
                    },
                },
                {
                    "id": "check7",
                    "summary": "MCP endpoint mcp.acme.internal:443/mcp resolved publicly.",
                    "remediation": "Map mcp.acme.internal to private IP in acme-prod-proj.",
                    "evidence": {
                        "endpoint_host": "mcp.acme.internal",
                        "endpoint_target": "mcp.acme.internal:443/mcp",
                    },
                },
                {
                    "id": "check8",
                    "summary": "Proxy (proxy.acme.internal:3128) missing NO_PROXY.",
                    "remediation": "Bypass proxy.acme.internal:3128 for private link.",
                    "evidence": {
                        "proxy_host": "proxy.acme.internal:3128",
                        "proxy_credentials_scrubbed": True,
                    },
                },
            ],
            "root_cause": {
                "corroboration": (
                    "Backend llm.acme-apim.acme.internal, MCP mcp.acme.internal:443/mcp, "
                    "and proxy proxy.acme.internal:3128 failed."
                ),
            },
            "support_block": (
                "Foundry account/project: acme-prod-foundry / acme-prod-proj (rg-acme-prod)\n"
                "Backend: llm.acme-apim.acme.internal\n"
                "MCP: mcp.acme.internal:443/mcp\n"
                "Proxy: proxy.acme.internal:3128\n"
            ),
        }

        redacted = redact_report(report, mask_private=True)
        self.assertEqual(redact_report(redacted, mask_private=True), redacted)

        # Structured fields masked
        self.assertEqual(redacted["checks"][1]["evidence"]["endpoint_host"], "host-****.acme.internal")
        self.assertEqual(
            redacted["checks"][1]["evidence"]["endpoint_target"],
            "host-****.acme.internal:443/mcp",
        )
        self.assertEqual(
            redacted["checks"][2]["evidence"]["proxy_host"],
            "host-****.acme.internal:3128",
        )
        self.assertIs(redacted["checks"][2]["evidence"]["proxy_credentials_scrubbed"], True)

        # Prose fields masked (port/path/dot suffixes preserved)
        self.assertIn("host-****.acme.internal", redacted["checks"][0]["summary"])
        self.assertIn("host-****.acme.internal.", redacted["checks"][0]["evidence"]["dig_answer"])
        self.assertIn("host-****.acme.internal", redacted["checks"][0]["evidence"]["nslookup"])
        self.assertIn("host-****.acme.internal:443/mcp", redacted["checks"][1]["summary"])
        self.assertIn("host-****.acme.internal:3128", redacted["checks"][2]["summary"])
        self.assertIn("host-****.acme.internal:3128", redacted["root_cause"]["corroboration"])
        self.assertIn("host-****.acme.internal:3128", redacted["support_block"])

        # No raw hosts or resource names leak anywhere in the redacted report
        serialized = repr(redacted)
        for leaked in (
            "llm.acme-apim.acme.internal",
            "mcp.acme.internal",
            "proxy.acme.internal",
            "acme-prod-foundry",
            "acme-prod-proj",
            "rg-acme-prod",
        ):
            self.assertNotIn(leaked, serialized, f"leaked {leaked!r} in redacted report")


class TestReadOnlyGuards(unittest.TestCase):
    def test_mutating_az_verbs_rejected_before_subprocess(self):
        mutating_commands = [
            ["network", "vnet", "create", "--name", "v1"],
            ["network", "vnet", "delete", "--name", "v1"],
            ["network", "vnet", "update", "--name", "v1"],
            ["account", "set", "--subscription", "sub1"],
            ["rest", "--method", "post"],
            ["deployment", "group", "deploy"],
            ["vm", "run-command", "invoke"],
            ["keyvault", "purge", "--name", "kv1"],
        ]
        with mock.patch("src.checks.common.subprocess.run") as mock_subproc:
            for args in mutating_commands:
                with self.assertRaises(ReadOnlyViolationError, msg=f"failed to block az {args}"):
                    az_json(args)
            mock_subproc.assert_not_called()

    def test_non_allowlisted_binaries_rejected(self):
        with mock.patch("src.checks.common.subprocess.run") as mock_subproc:
            for cmd in (
                ["bash", "-c", "id"],
                ["sh", "-c", "id"],
                ["curl", "example.com"],
                ["rm", "-rf", "/"],
            ):
                with self.assertRaises(ReadOnlyViolationError, msg=f"failed to block {cmd[0]}"):
                    run_cmd(cmd)
            mock_subproc.assert_not_called()

    def test_flag_injection_rejected_on_dig_nslookup_and_az(self):
        with mock.patch("src.checks.common.subprocess.run") as mock_subproc:
            with self.assertRaises((InputValidationError, ReadOnlyViolationError)):
                run_cmd(["dig", "+short", "-f/etc/passwd"])
            with self.assertRaises((InputValidationError, ReadOnlyViolationError)):
                run_cmd(["dig", "@1.1.1.1", "example.com"])
            with self.assertRaises((InputValidationError, ReadOnlyViolationError)):
                run_cmd(["nslookup", "-type=any"])
            with self.assertRaises((InputValidationError, ReadOnlyViolationError)):
                az_json(["cognitiveservices", "account", "show", "--name", "-evil"])
            with self.assertRaises((InputValidationError, ReadOnlyViolationError)):
                az_json(["network", "vnet", "subnet", "show", "--ids", "-x"])
            with self.assertRaises((InputValidationError, ReadOnlyViolationError)):
                az_json(["network", "vnet", "show", "--resource-group=-bad"])
            mock_subproc.assert_not_called()

    def test_exact_az_command_and_flag_allowlist_and_at_file_expansion_guards(self):
        disallowed_commands = [
            # Command-path allowlist bypasses (trailing read verb or secret-read commands)
            ["acr", "run", "show"],
            ["config", "unset", "core.output", "show"],
            ["keyvault", "secret", "show", "--name", "my-secret"],
            ["cognitiveservices", "account", "keys", "list", "--name", "acct", "--resource-group", "rg"],
            ["storage", "account", "keys", "list", "--name", "stg", "--resource-group", "rg"],
            # Disallowed flags and attached short flags
            ["account", "show", "--debug"],
            ["account", "show", "--verbose"],
            ["account", "show", "--query", "id"],
            ["cognitiveservices", "account", "connection", "list", "-n-evil", "-g", "rg1"],
            ["cognitiveservices", "account", "connection", "list", "-g-evil", "-n", "acct1"],
            # Unexpected extra positional/flag tokens after valid flags
            ["network", "vnet", "subnet", "show", "--ids", "/subscriptions/1/a", "-evil"],
            ["network", "vnet", "subnet", "show", "--ids", "/subscriptions/1/a", "/subscriptions/1/b"],
            # Disallowed output format
            ["account", "show", "--output", "tsv"],
            ["account", "show", "--output=table"],
            # Azure CLI @file argument expansion attacks
            ["account", "show", "@~/.ssh/id_rsa"],
            ["monitor", "log-analytics", "query", "--workspace", "@/etc/hosts", "--analytics-query", "T | count"],
            ["monitor", "log-analytics", "query", "--workspace=@/etc/hosts", "--analytics-query", "T | count"],
            [
                "monitor",
                "log-analytics",
                "query",
                "--workspace",
                "11111111-2222-3333-4444-555555555555",
                "--analytics-query",
                "@/etc/hosts",
            ],
            ["network", "vnet", "subnet", "show", "--ids", "foo=@/etc/hosts"],
            # Leading '-' on allowlisted command flag values
            ["cognitiveservices", "account", "connection", "list", "--name", "acct", "--resource-group=-bad"],
        ]
        with mock.patch("src.checks.common.subprocess.run") as mock_subproc:
            for args in disallowed_commands:
                with self.assertRaises(
                    (ReadOnlyViolationError, InputValidationError),
                    msg=f"failed to block az {args}",
                ):
                    az_json(args)
            with self.assertRaises(ReadOnlyViolationError):
                run_cmd(["az", "account", "show", "-o", "tsv"])
            with self.assertRaises(ReadOnlyViolationError):
                run_cmd(["az", "account", "show", "-ojson"])
            mock_subproc.assert_not_called()

        # Direct validator guards for '@'
        for bad in ("@/etc/hosts", "  @~/.ssh/id_rsa", "-evil"):
            with self.assertRaises(InputValidationError):
                validate_cli_arg(bad, field_name="test")
            with self.assertRaises(InputValidationError):
                validate_azure_resource_id(bad)
            with self.assertRaises(InputValidationError):
                validate_workspace_id(bad)

        # Allowlisted commands with valid flags pass validation cleanly
        fake_proc = mock.Mock(returncode=0, stdout='{"id": "ok"}', stderr="")
        with (
            mock.patch("src.checks.common.have_tool", return_value=True),
            mock.patch("src.checks.common.subprocess.run", return_value=fake_proc) as mock_subproc,
        ):
            res = az_json([
                "cognitiveservices",
                "account",
                "connection",
                "list",
                "-n",
                "demo-acct",
                "-g",
                "demo-rg",
            ])
            self.assertTrue(res["ok"])
            self.assertEqual(mock_subproc.call_count, 1)


class TestCheckInputGuards(unittest.TestCase):
    def test_check5_kql_and_workspace_injection_never_calls_az(self):
        valid_ws = "11111111-2222-3333-4444-555555555555"
        cases = [
            {"backend_fqdn": "evil' | project *", "dns_resolver_log": {"workspace_id": valid_ws}},
            {"backend_fqdn": "-flag.example", "dns_resolver_log": {"workspace_id": valid_ws}},
            {"backend_fqdn": "llm.contoso.example", "dns_resolver_log": {"workspace_id": "-bad"}},
        ]
        with mock.patch("src.checks.check5_dns_query.az_json") as mock_az:
            for cfg in cases:
                res = check5_dns_query.run(CheckContext(config=cfg, mock=False))
                self.assertEqual(res.status, SKIPPED, cfg)
                self.assertIn("validation_error", res.evidence, cfg)
            mock_az.assert_not_called()

    def test_check6_workspace_injection_skips_and_never_calls_az(self):
        cases = [
            {"apim_gateway_log": {"workspace_id": "-evil"}},
            {"apim_gateway_log": {"workspace_id": "@/etc/hosts"}},
            {"apim_gateway_log": {"workspace_id": "not a valid workspace"}},
        ]
        with mock.patch("src.checks.check6_apim_log.az_json") as mock_az:
            for cfg in cases:
                res = check6_apim_log.run(CheckContext(config=cfg, mock=False))
                self.assertEqual(res.status, SKIPPED, cfg)
                self.assertEqual(res.evidence.get("mode"), "manual_fallback", cfg)
                self.assertIn("validation_error", res.evidence, cfg)
                self.assertTrue(res.remediation)
            mock_az.assert_not_called()

    def test_config_loader_validates_cli_args_and_log_workspaces(self):
        base = {
            "subscription_id": "11111111-2222-3333-4444-555555555555",
            "resource_group": "rg-demo",
            "region": "eastus2",
            "foundry_account": "demo-foundry",
            "foundry_project": "demo-project",
            "backend_fqdn": "llm.demo.example",
            "expected_private_vip": "10.20.30.40",
        }
        self.assertEqual(config_loader.validate(base, mock=False), [])

        for bad_val in ("-evil", "@/etc/hosts", "bad\nval"):
            problems_acct = config_loader.validate(
                dict(base, foundry_account=bad_val), mock=False
            )
            self.assertTrue(any("foundry_account" in p for p in problems_acct), bad_val)

            problems_rg = config_loader.validate(
                dict(base, resource_group=bad_val), mock=False
            )
            self.assertTrue(any("resource_group" in p for p in problems_rg), bad_val)

            problems_dns = config_loader.validate(
                dict(base, dns_resolver_log={"workspace_id": bad_val}), mock=False
            )
            self.assertTrue(any("dns_resolver_log.workspace_id" in p for p in problems_dns), bad_val)

            problems_apim = config_loader.validate(
                dict(base, apim_gateway_log={"workspace_id": bad_val}), mock=False
            )
            self.assertTrue(any("apim_gateway_log.workspace_id" in p for p in problems_apim), bad_val)

        valid_ws = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(
            config_loader.validate(
                dict(
                    base,
                    dns_resolver_log={"workspace_id": valid_ws},
                    apim_gateway_log={"workspace_id": valid_ws},
                ),
                mock=False,
            ),
            [],
        )

    def test_check1_flag_injection_never_invokes_subprocess_or_socket(self):
        with (
            mock.patch("src.checks.check1_resolution.run_cmd") as mock_cmd,
            mock.patch("src.checks.check1_resolution.socket.getaddrinfo") as mock_dns,
        ):
            for bad_host in ("-evil.example", "host;rm -rf /", "bad host.example"):
                res = check1_resolution.run(CheckContext(config={"backend_fqdn": bad_host}, mock=False))
                self.assertEqual(res.status, FAIL)
                self.assertIn("validation_error", res.evidence)
            mock_cmd.assert_not_called()
            mock_dns.assert_not_called()

    def test_check3_flag_injection_never_invokes_az(self):
        cfg = {
            "foundry_account": "-evil-acct",
            "resource_group": "-evil-rg",
            "agent_subnet_id": "-evil-subnet",
        }
        with mock.patch("src.checks.check3_connection.az_json") as mock_az:
            res = check3_connection.run(CheckContext(config=cfg, mock=False))
            self.assertIn("validation_errors", res.evidence)
            self.assertGreaterEqual(len(res.evidence["validation_errors"]), 2)
            mock_az.assert_not_called()


class TestStdlibOnlyInvariant(unittest.TestCase):
    def test_src_uses_python310_stdlib_only(self):
        src_dir = _REPO_ROOT / "src"
        py_files = sorted(src_dir.rglob("*.py"))
        self.assertGreater(len(py_files), 0)

        allowed = set(sys.stdlib_module_names) | {"src"}
        py311_only_modules = {"tomllib"}
        py311_only_attrs = {("datetime", "UTC"), ("enum", "StrEnum"), ("typing", "Self")}

        violations: list[str] = []
        for path in py_files:
            rel = path.relative_to(_REPO_ROOT)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(rel))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        if top not in allowed or top in py311_only_modules:
                            violations.append(f"{rel}: disallowed import '{alias.name}'")
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        top = node.module.split(".", 1)[0]
                        if top not in allowed or top in py311_only_modules:
                            violations.append(f"{rel}: disallowed from-import '{node.module}'")
                        for alias in node.names:
                            if (top, alias.name) in py311_only_attrs:
                                violations.append(
                                    f"{rel}: Python 3.11+-only symbol '{top}.{alias.name}'"
                                )
                elif isinstance(node, ast.Attribute):
                    if isinstance(node.value, ast.Name):
                        if (node.value.id, node.attr) in py311_only_attrs:
                            violations.append(
                                f"{rel}: Python 3.11+-only attribute '{node.value.id}.{node.attr}'"
                            )

        self.assertEqual(violations, [], "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
