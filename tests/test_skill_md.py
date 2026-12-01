"""Tests for SKILL.md, synchronized README/docs contracts, and tutorial.html invariants."""

from __future__ import annotations

import importlib
import io
import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from tests import _bootstrap  # noqa: F401  (sys.path side effect)

from src import diagnose

REPO_ROOT = Path(_bootstrap.REPO_ROOT)
SKILL_MD_PATH = REPO_ROOT / "SKILL.md"
README_EN_PATH = REPO_ROOT / "README.md"
README_KO_PATH = REPO_ROOT / "README.ko.md"
TUTORIAL_HTML_PATH = REPO_ROOT / "docs" / "tutorial.html"

CANONICAL_MCP_TOOLS = {
    "list_diagnostic_checks",
    "run_network_diagnostic",
    "check_private_mcp_endpoint",
    "check_outbound_egress",
    "diff_template16_topology",
}

CANONICAL_CLI_FLAGS = {
    "--config",
    "--mock",
    "--checks",
    "--out-dir",
    "--no-color",
    "--json",
    "--redact",
    "--no-redact",
    "--no-write",
}

LIVE_TUTORIAL_URL = "https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html"
DEMO_GIF_REL = "docs/media/demo.gif"

# Constructed dynamically so the test file itself stays free of the disallowed word.
_DISALLOWED_WORD = "cust" + "omer"


def _parse_yaml_frontmatter(markdown_text: str) -> dict[str, str]:
    """Parse minimal YAML frontmatter (single-line and folded/literal block scalars) using stdlib."""
    lines = markdown_text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        raise AssertionError("SKILL.md must start with a YAML frontmatter '---' delimiter")

    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise AssertionError("SKILL.md YAML frontmatter is missing a closing '---' delimiter")

    fm_lines = lines[1:end_idx]
    parsed: dict[str, str] = {}
    i = 0
    while i < len(fm_lines):
        raw = fm_lines[i]
        if not raw.strip() or raw.lstrip().startswith("#"):
            i += 1
            continue
        match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw)
        if not match:
            raise AssertionError(f"Invalid YAML frontmatter line: {raw!r}")
        key, val = match.group(1), match.group(2).strip()
        if val in (">", "|-", ">-", "|"):
            block: list[str] = []
            i += 1
            while i < len(fm_lines) and (fm_lines[i].startswith((" ", "\t")) or fm_lines[i].strip() == ""):
                if fm_lines[i].strip():
                    block.append(fm_lines[i].strip())
                i += 1
            joiner = " " if val.startswith(">") else "\n"
            parsed[key] = joiner.join(block).strip()
        else:
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            parsed[key] = val
            i += 1
    return parsed


def _diagnose_parser_long_flags() -> set[str]:
    """Capture the exact long CLI flags registered on src/diagnose.py's ArgumentParser."""
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(io.StringIO()):
        try:
            diagnose.main(["--help"])
        except SystemExit:
            pass
    help_text = buf.getvalue()
    return set(re.findall(r"(?<![A-Za-z0-9-])(--[a-z][a-z0-9-]*)", help_text))


def _extract_mcp_tool_names(definitions: Any) -> set[str]:
    if isinstance(definitions, dict):
        return {str(k) for k in definitions.keys()}
    names: set[str] = set()
    for item in definitions:
        if isinstance(item, dict) and "name" in item:
            names.add(str(item["name"]))
        elif hasattr(item, "name"):
            names.add(str(item.name))
    return names


class TestSkillMdAndDocs(unittest.TestCase):
    def test_skill_md_exists_and_has_valid_frontmatter(self):
        self.assertTrue(SKILL_MD_PATH.is_file(), "SKILL.md must exist at repository root")
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        fm = _parse_yaml_frontmatter(text)

        self.assertEqual(fm.get("name"), "foundry-agent-network-diagnostic")
        desc = fm.get("description", "")
        self.assertTrue(len(desc) >= 40, "SKILL.md frontmatter description must be non-empty and descriptive")
        lower_desc = desc.lower()
        for keyword in ("foundry", "read-only", "mcp", "egress"):
            self.assertIn(keyword, lower_desc)

    def test_skill_md_documents_safety_agents_and_json_mode(self):
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        lower = text.lower()

        self.assertIn("readOnlyHint", text)
        self.assertIn("destructiveHint", text)
        self.assertIn("redact", lower)
        self.assertIn("mask", lower)
        self.assertIn("Claude Code", text)
        self.assertIn("Codex", text)
        self.assertIn("Copilot CLI", text)
        self.assertIn("python3 -m src.mcp_server", text)
        self.assertIn("--json", text)

        for check_id in (f"check{i}" for i in range(1, 9)):
            self.assertIn(check_id, text, f"SKILL.md must reference {check_id}")

    def test_skill_md_cli_flags_exist_in_diagnose_parser(self):
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        parser_flags = _diagnose_parser_long_flags()
        self.assertTrue(
            CANONICAL_CLI_FLAGS.issubset(parser_flags),
            f"diagnose.py parser missing canonical flags: {CANONICAL_CLI_FLAGS - parser_flags}",
        )

        # Every long --flag documented in SKILL.md must be registered in src/diagnose.py.
        doc_flags = set(re.findall(r"(?<![A-Za-z0-9-])(--[a-z][a-z0-9-]*)", text))
        self.assertTrue(doc_flags, "SKILL.md should document CLI flags")
        unknown = doc_flags - parser_flags
        self.assertEqual(
            unknown,
            set(),
            f"SKILL.md references CLI flag(s) not present in src/diagnose.py: {sorted(unknown)}",
        )
        missing_canonical = CANONICAL_CLI_FLAGS - doc_flags
        self.assertEqual(
            missing_canonical,
            set(),
            f"SKILL.md is missing canonical CLI flag(s): {sorted(missing_canonical)}",
        )

        # Smoke-check the documented zero-Azure pure JSON invocation directly.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = diagnose.main(["--mock", "--checks", "7,8", "--json", "--no-write"])
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["schema_version"], "2.0")
        self.assertEqual(payload["version"], "1.2.0")

    def test_skill_md_documents_all_canonical_mcp_tools(self):
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        for tool_name in sorted(CANONICAL_MCP_TOOLS):
            self.assertIn(tool_name, text, f"SKILL.md must document MCP tool {tool_name!r}")

        try:
            mcp_server = importlib.import_module("src.mcp_server")
        except ImportError:
            mcp_server = None

        if mcp_server is not None and hasattr(mcp_server, "get_tool_definitions"):
            server_tools = _extract_mcp_tool_names(mcp_server.get_tool_definitions())
            self.assertEqual(
                server_tools,
                CANONICAL_MCP_TOOLS,
                "Canonical MCP tools in SKILL.md must exactly match src.mcp_server.get_tool_definitions()",
            )

    def test_docs_do_not_contain_disallowed_word(self):
        checked_paths = [
            SKILL_MD_PATH,
            README_EN_PATH,
            README_KO_PATH,
            TUTORIAL_HTML_PATH,
            REPO_ROOT / "docs" / "QUICKSTART.md",
            REPO_ROOT / "docs" / "QUICKSTART.ko.md",
            REPO_ROOT / "docs" / "USAGE.md",
            REPO_ROOT / "docs" / "USAGE.ko.md",
        ]
        for path in checked_paths:
            self.assertTrue(path.is_file(), f"Expected file to exist: {path}")
            content = path.read_text(encoding="utf-8").lower()
            self.assertNotIn(
                _DISALLOWED_WORD,
                content,
                f"Disallowed framing word found in {path.relative_to(REPO_ROOT)}",
            )

    def test_readmes_link_demo_gif_live_tutorial_and_agent_quickstart(self):
        for readme_path in (README_EN_PATH, README_KO_PATH):
            text = readme_path.read_text(encoding="utf-8")
            rel = readme_path.relative_to(REPO_ROOT)
            self.assertIn(DEMO_GIF_REL, text, f"{rel} must embed {DEMO_GIF_REL}")
            self.assertIn(LIVE_TUTORIAL_URL, text, f"{rel} must link {LIVE_TUTORIAL_URL}")
            self.assertIn("SKILL.md", text, f"{rel} must link SKILL.md")
            self.assertIn("python3 -m src.mcp_server", text, f"{rel} must show MCP server command")
            self.assertIn("python3 src/diagnose.py --mock --json", text, f"{rel} must show --mock --json")
            for tool_name in sorted(CANONICAL_MCP_TOOLS):
                self.assertIn(tool_name, text, f"{rel} must list MCP tool {tool_name!r}")

    def test_tutorial_html_self_contained_with_media_and_agent_links(self):
        html = TUTORIAL_HTML_PATH.read_text(encoding="utf-8")
        lower = html.lower()

        # Self-contained: zero external CDN JS/CSS
        self.assertNotIn("<script", lower)
        self.assertNotIn("rel=\"stylesheet\"", lower)
        self.assertNotIn("cdn.", lower)

        # Preserved existing video, poster, and GIF links + new agent/CLI quick links
        self.assertIn("<video", lower)
        self.assertIn("./media/social-preview.png", html)
        self.assertIn("./media/demo.gif", html)
        self.assertIn("SKILL.md", html)
        self.assertIn("python3 src/diagnose.py --mock --json", html)
        self.assertIn("python3 -m src.mcp_server", html)


if __name__ == "__main__":
    unittest.main()
