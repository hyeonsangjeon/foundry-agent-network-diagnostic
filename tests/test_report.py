"""Report rendering: single-file HTML guarantee + JSON round-trip."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src import diagnose
from src.report.html_renderer import render_html
from src.report.json_writer import format_json, write_json

_REPORT = {
    "schema_version": diagnose.SCHEMA_VERSION,
    "tool": "foundry-agent-network-diagnostic",
    "version": diagnose.VERSION,
    "generated_utc": "2026-06-22T00:00:00+00:00",
    "generated_at": "2026-06-22T00:00:00+00:00",
    "mode": "mock",
    "read_only": True,
    "redacted": False,
    "summary_counts": {"PASS": 1, "WARN": 1, "FAIL": 1},
    "verdict": {
        "direction": "platform",
        "headline": "DNS query never reached your resolver",
        "detail": "No query observed in the window.",
        "corroboration": "Check 6 corroborates.",
    },
    "support_block": "Support case summary\n  line",
    "checks": [
        {
            "id": "check4",
            "name": "Topology diff vs official Template 16",
            "status": "WARN",
            "summary": "4 of 5 dimensions diverge.",
            "remediation": "",
            "evidence": {
                "diverge_count": 4,
                "rows": [
                    {
                        "dimension": "APIM exposure",
                        "official": "Inbound Private Endpoint",
                        "observed": "Classic internal VNet mode",
                        "verdict": "diverge",
                        "impact": "Publishes a VIP the resolver may not resolve.",
                    }
                ],
            },
        }
    ],
}


class TestHtmlSingleFile(unittest.TestCase):
    def setUp(self):
        self.html = render_html(_REPORT)

    def test_is_standalone_document(self):
        self.assertTrue(self.html.lstrip().startswith("<!DOCTYPE html>"))

    def test_no_external_resources(self):
        lowered = self.html.lower()
        self.assertNotIn("<script", lowered)
        self.assertNotIn("http://", lowered)
        self.assertNotIn("https://", lowered)
        self.assertNotIn("cdn", lowered)
        self.assertNotIn("src=", lowered)

    def test_topology_header_is_neutral(self):
        self.assertIn("Your environment", self.html)
        self.assertNotIn("customer", self.html.lower())
        self.assertIn("Classic internal VNet mode", self.html)

    def test_version_alignment(self):
        self.assertEqual(diagnose.VERSION, "1.2.0")
        self.assertEqual(diagnose.SCHEMA_VERSION, "2.0")
        self.assertIn("v1.2.0", self.html)

    def test_full_8_check_mock_html_offline_and_neutral(self):
        for redact in (True, False):
            report = diagnose.run_diagnostic(None, mock=True, redact=redact)
            self.assertEqual(len(report["checks"]), 8)
            rendered = render_html(report)
            self.assertTrue(rendered.lstrip().startswith("<!DOCTYPE html>"))

            lowered = rendered.lower()
            self.assertNotIn("<script", lowered)
            self.assertNotIn("http://", lowered)
            self.assertNotIn("https://", lowered)
            self.assertNotIn("cdn", lowered)
            self.assertNotIn("src=", lowered)
            self.assertNotIn("customer", lowered)

            if redact:
                self.assertIn('<span class="ro">REDACTED</span>', rendered)
            else:
                self.assertNotIn('<span class="ro">REDACTED</span>', rendered)

            for check in report["checks"]:
                self.assertIn(check["name"], rendered)


class TestJsonWriter(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_json(_REPORT, os.path.join(tmp, "report.json"))
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), _REPORT)

    def test_format_json_parses_cleanly(self):
        raw = format_json(_REPORT)
        self.assertTrue(raw.endswith("\n"))
        self.assertEqual(json.loads(raw), _REPORT)


if __name__ == "__main__":
    unittest.main()
