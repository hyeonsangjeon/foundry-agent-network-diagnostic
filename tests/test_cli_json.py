"""CLI --json contract, redaction defaults, file-write controls, and v2.0 schema tests."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src import diagnose
from src.checks.common import CheckResult
from src.report.html_renderer import render_html


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = diagnose.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestCliJsonMode(unittest.TestCase):
    def test_mock_json_pure_stdout_redacted_and_no_disk_writes(self):
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                code, stdout, stderr = _run_cli(["--mock", "--json"])
            finally:
                os.chdir(orig_cwd)

            self.assertEqual(code, 0)
            self.assertEqual(stderr, "")
            self.assertNotIn("\x1b", stdout)

            # Must not write report files when --out-dir is omitted in --json mode
            self.assertFalse(os.path.exists(os.path.join(tmp, "report.html")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "report.json")))

        report = json.loads(stdout)
        self.assertEqual(report["schema_version"], "2.0")
        self.assertEqual(report["version"], "1.2.0")
        self.assertIs(report["read_only"], True)
        self.assertIs(report["redacted"], True)
        self.assertEqual(report["mode"], "mock")
        self.assertEqual(report["generated_utc"], report["generated_at"])

        checks = report["checks"]
        self.assertEqual(len(checks), 8)
        self.assertEqual([c["id"] for c in checks], [f"check{i}" for i in range(1, 9)])

        expected_categories = {m["id"]: m["category"] for m in diagnose.CHECK_METADATA}
        for c in checks:
            self.assertEqual(c["category"], expected_categories[c["id"]])

        summary = report["summary"]
        for key in ("total", "pass", "warn", "fail", "skipped", "info", "overall_status"):
            self.assertIn(key, summary)
        self.assertEqual(summary["total"], 8)
        self.assertEqual(summary["overall_status"], "FAIL")

        rc = report["root_cause"]
        for key in (
            "direction",
            "category",
            "confidence",
            "headline",
            "detail",
            "corroboration",
            "suspected_layer",
            "recommended_actions",
        ):
            self.assertIn(key, rc)
        self.assertIn(rc["confidence"], ("high", "medium", "low"))
        self.assertIsInstance(rc["recommended_actions"], list)
        self.assertGreater(len(rc["recommended_actions"]), 0)

        # Private IPs and privatelink hostnames masked in redacted JSON output
        self.assertNotIn("10.20.30.40", stdout)
        self.assertIn("10.*.*.40", stdout)
        self.assertNotIn("10.20.30.50", stdout)
        self.assertIn("10.*.*.50", stdout)
        self.assertNotIn("mcp-tools.privatelink.azure-api.net", stdout)
        self.assertIn("pe-****.privatelink.azure-api.net", stdout)
        self.assertNotIn("cust" + "omer", stdout.lower())

    def test_mock_json_with_out_dir_writes_files_and_keeps_stdout_pure(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, stdout, stderr = _run_cli(["--mock", "--json", "--out-dir", tmp])
            self.assertEqual(code, 0)
            self.assertEqual(stderr, "")
            self.assertNotIn("\x1b", stdout)

            parsed = json.loads(stdout)
            html_path = Path(tmp) / "report.html"
            json_path = Path(tmp) / "report.json"
            self.assertTrue(html_path.exists())
            self.assertTrue(json_path.exists())

            disk_report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_report, parsed)

            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn('<span class="ro">REDACTED</span>', html_text)
            lowered = html_text.lower()
            for forbidden in ("<script", "http://", "https://", "cdn", "src="):
                self.assertNotIn(forbidden, lowered)

    def test_mock_json_no_redact_still_scrubs_secrets_and_guids(self):
        sub_guid = "11111111-2222-3333-4444-55555555abcd"
        tenant_guid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeee9876"
        secret_token = "SuperSecretBearerToken987654"
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "custom.json"
            cfg_path.write_text(
                json.dumps({
                    "subscription_id": sub_guid,
                    "tenant_id": tenant_guid,
                    "region": f"eastus2 Bearer {secret_token}",
                }),
                encoding="utf-8",
            )
            code, stdout, stderr = _run_cli([
                "--config", str(cfg_path),
                "--mock",
                "--json",
                "--no-redact",
            ])
            self.assertEqual(code, 0)
            self.assertEqual(stderr, "")

        report = json.loads(stdout)
        self.assertIs(report["redacted"], False)
        # Private IPs remain unmasked when --no-redact is explicitly requested
        self.assertIn("10.20.30.40", stdout)
        # Secrets, subscription GUID, and tenant GUID are STILL scrubbed
        self.assertNotIn(sub_guid, stdout)
        self.assertNotIn(tenant_guid, stdout)
        self.assertNotIn(secret_token, stdout)
        self.assertEqual(report["config_summary"]["subscription_id"], "sub-****abcd")
        self.assertEqual(report["config_summary"]["tenant_id"], "tenant-****9876")
        self.assertIn("Bearer [REDACTED]", report["config_summary"]["region"])

    def test_mock_checks_7_8_json_synthesizes_root_cause(self):
        code, stdout, stderr = _run_cli(["--mock", "--checks", "7,8", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")

        report = json.loads(stdout)
        self.assertEqual([c["id"] for c in report["checks"]], ["check7", "check8"])
        self.assertEqual(report["summary"]["total"], 2)
        self.assertEqual(report["summary"]["overall_status"], "FAIL")

        rc = report["root_cause"]
        self.assertEqual(rc["direction"], "configuration")
        self.assertEqual(rc["category"], "private_mcp")
        self.assertEqual(rc["confidence"], "high")
        self.assertEqual(rc["suspected_layer"], "private_mcp_dns_split_horizon")
        self.assertIn("Check 8", rc["corroboration"])
        self.assertGreaterEqual(len(rc["recommended_actions"]), 2)

        # Subset run without Check 5 must align verdict, support_block, and HTML banner with root_cause
        verdict = report["verdict"]
        for field in ("direction", "headline", "detail", "corroboration"):
            self.assertEqual(verdict[field], rc[field])

        stale_banner = "Undetermined — provide a DNS resolver log"
        self.assertNotIn(stale_banner, verdict["headline"])
        self.assertNotIn(stale_banner, report["support_block"])
        self.assertIn(verdict["headline"], report["support_block"])

        rendered_html = render_html(report)
        self.assertNotIn(stale_banner, rendered_html)
        self.assertIn("Split-horizon DNS public-IP leak", rendered_html)
        lowered_html = rendered_html.lower()
        for forbidden in ("<script", "http://", "https://", "cdn", "src="):
            self.assertNotIn(forbidden, lowered_html)

    def test_render_html_defensive_fallback_prefers_root_cause_when_verdict_unknown(self):
        report = diagnose.run_diagnostic(None, mock=True, checks=[7, 8], redact=True)
        # Simulate an older/unaligned caller passing verdict.direction == "unknown"
        report["verdict"] = {
            "direction": "unknown",
            "headline": "Undetermined — provide a DNS resolver log or manual input for Check 5",
            "detail": "Check 5 could not observe DNS resolver activity.",
            "corroboration": "Check 6 (APIM log) was not run.",
        }
        rendered_html = render_html(report)
        self.assertNotIn("Undetermined — provide a DNS resolver log", rendered_html)
        self.assertIn("Split-horizon DNS public-IP leak", rendered_html)

    def test_no_write_suppresses_output_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, _ = _run_cli(["--mock", "--out-dir", tmp, "--no-write", "--no-color"])
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(os.path.join(tmp, "report.html")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "report.json")))


class TestEngineHelpers(unittest.TestCase):
    def test_parse_checks_dynamic_upper_bound(self):
        self.assertEqual(diagnose.parse_checks(None), [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(diagnose.parse_checks("7,8"), [7, 8])
        self.assertEqual(diagnose.parse_checks("1, 2, 4, 7, 8"), [1, 2, 4, 7, 8])
        self.assertEqual(diagnose.parse_checks("8,8,7"), [8, 7])
        self.assertEqual(diagnose.parse_checks("99,abc"), [1, 2, 3, 4, 5, 6, 7, 8])

    def test_check_metadata_covers_all_registered_checks(self):
        self.assertEqual(len(diagnose.CHECK_METADATA), len(diagnose.CHECKS))
        required_keys = {
            "number",
            "id",
            "name",
            "category",
            "description",
            "requires_azure_cli",
            "optional_config_keys",
            "read_only_permissions",
        }
        for (num, mod), meta in zip(diagnose.CHECKS, diagnose.CHECK_METADATA):
            self.assertEqual(meta["number"], num)
            self.assertEqual(meta["id"], mod.CHECK_ID)
            self.assertTrue(required_keys.issubset(meta.keys()))

    def test_build_summary_overall_statuses(self):
        self.assertEqual(diagnose.build_summary({"FAIL": 1, "PASS": 7}, 8)["overall_status"], "FAIL")
        self.assertEqual(diagnose.build_summary({"WARN": 2, "PASS": 6}, 8)["overall_status"], "DEGRADED")
        self.assertEqual(diagnose.build_summary({"PASS": 6, "SKIPPED": 2}, 8)["overall_status"], "HEALTHY")
        self.assertEqual(diagnose.build_summary({"SKIPPED": 2}, 2)["overall_status"], "INCONCLUSIVE")

    def test_build_root_cause_check8_only_and_healthy(self):
        c8 = CheckResult(
            id="check8",
            name="Outbound egress path readiness",
            status="FAIL",
            summary="NSG outbound rules block required service tags.",
            remediation="Add higher-priority Outbound Allow rules on port 443.",
            evidence={"verdict": "nsg_blocked"},
            category="outbound_egress",
        )
        rc8 = diagnose.build_root_cause({"check8": c8}, diagnose.build_verdict({"check8": c8}))
        self.assertEqual(rc8["category"], "outbound_egress")
        self.assertEqual(rc8["confidence"], "high")
        self.assertEqual(rc8["suspected_layer"], "agent_subnet_nsg_outbound")
        self.assertEqual(rc8["recommended_actions"], [c8.remediation])

        c7_ok = CheckResult(
            id="check7",
            name="Private MCP server endpoint readiness",
            status="PASS",
            summary="Private MCP endpoint verified.",
            evidence={"verdict": "ok"},
            category="private_mcp",
        )
        rc_ok = diagnose.build_root_cause({"check7": c7_ok}, diagnose.build_verdict({"check7": c7_ok}))
        self.assertEqual(rc_ok["category"], "healthy")
        self.assertEqual(rc_ok["direction"], "none")
        self.assertEqual(rc_ok["confidence"], "high")


if __name__ == "__main__":
    unittest.main()
