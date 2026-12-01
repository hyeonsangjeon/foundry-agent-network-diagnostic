<!-- Language toggle -->
**English | [한국어](README.ko.md)**

<h1 align="center">Foundry Agent Network Diagnostic</h1>

<p align="center">
  <strong>8-check read-only diagnostic for Foundry Standard Agent (BYO VNet) private APIM, Private MCP, and outbound egress paths — built for both engineers and AI coding agents (MCP + SKILL.md).</strong>
</p>

<p align="center">
  <a href="https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic/actions/workflows/ci.yml"><img src="https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue.svg" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/license-MIT-green.svg" alt="License: MIT">
  <img src="https://img.shields.io/badge/mode-read--only-1a7f37.svg" alt="Read-only">
  <img src="https://img.shields.io/badge/Foundry-Agent%20networking-0078D4.svg" alt="Foundry Agent">
  <img src="https://img.shields.io/badge/status-active-brightgreen.svg" alt="Status: active">
  <img src="https://img.shields.io/badge/dependencies-stdlib%20only-555.svg" alt="stdlib only">
  <img src="https://img.shields.io/badge/checks-8%20read--only-0969da.svg" alt="8 Checks">
  <a href="#ai-coding-agents"><img src="https://img.shields.io/badge/MCP-ready%20(stdio)-8250df.svg" alt="MCP Ready (stdio)"></a>
  <a href="SKILL.md"><img src="https://img.shields.io/badge/agent-SKILL.md-1f883d.svg" alt="SKILL.md"></a>
</p>

<p align="center">
  <a href="https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html"><img src="docs/media/demo.gif" alt="One command — eight read-only checks — a color-coded root-cause verdict" width="860"></a>
</p>

<p align="center">
  <strong>One command → eight checks → a shareable HTML dashboard or redacted JSON verdict.</strong>
</p>

<p align="center">
  <a href="https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html"><img alt="▶ Live Browser Tutorial" src="https://img.shields.io/badge/%E2%96%B6%20Live%20Browser%20Tutorial-Watch%20Now-d29922?style=for-the-badge"></a>
  &nbsp;
  <a href="#ai-coding-agents"><img alt="🤖 AI Agent Quick Start — MCP + SKILL.md" src="https://img.shields.io/badge/%F0%9F%A4%96%20AI%20Agent%20Quick%20Start-MCP%20%2B%20SKILL.md-8250df?style=for-the-badge"></a>
</p>

<p align="center">
  <b>Browser tutorial &amp; downloads:</b>
  <a href="https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html">Watch online</a> ·
  <a href="docs/tutorial.html"><code>docs/tutorial.html</code></a> ·
  <a href="https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic/releases/download/v1.1.0/foundry-agent-network-diagnostic-tutorial.en.mp4">MP4 English (5 min)</a> ·
  <a href="https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic/releases/download/v1.1.0/foundry-agent-network-diagnostic-tutorial.ko.mp4">MP4 한국어 (5분)</a> ·
  <a href="SKILL.md"><code>SKILL.md</code></a>
</p>

<p align="center">
  <sub><b>Instant zero-Azure JSON demo:</b> <code>python3 src/diagnose.py --mock --json</code> &nbsp;|&nbsp; <b>Read-only stdio MCP server:</b> <code>python3 -m src.mcp_server</code></sub>
</p>

> **TL;DR**
> - **What:** a strictly read-only, zero-dependency (Python 3.10+ stdlib) 8-check diagnostic that
>   isolates *where* a Foundry Standard Agent (BYO VNet) network path breaks — across private APIM
>   / Data Proxy DNS resolution (Checks 1–6), **Private MCP server endpoints** (Check 7), and
>   **agent subnet outbound egress** (Check 8).
> - **Who:** engineers operating Foundry Agents in locked-down VNets, plus AI coding agents
>   (Claude Code, OpenAI Codex CLI, GitHub Copilot CLI) via stdio MCP and `SKILL.md`.
> - **How:** one CLI command (`--mock --json` or `--config config.json`) or one MCP tool call →
>   self-contained `report.html` and/or automatically redacted schema `2.0` JSON with a root-cause verdict.

---

<a id="ai-coding-agents"></a>

## 🤖 Use from AI Coding Agents (MCP Server & SKILL.md)

Run the built-in **zero-dependency stdio MCP server** (`python3 -m src.mcp_server`, JSON-RPC 2.0
over stdio, Python 3.10+ stdlib only) and drop [`SKILL.md`](SKILL.md) into your agent workspace.
Every tool enforces `readOnlyHint: true`, `destructiveHint: false`, and mandatory privacy redaction.

**3-line setup:**

<table>
<tr>
<th>Claude Code</th>
<th>OpenAI Codex CLI</th>
</tr>
<tr>
<td>

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git && cd foundry-agent-network-diagnostic
claude mcp add foundry-net-diag -- python3 -m src.mcp_server
# Optional skill: copy SKILL.md to .claude/skills/foundry-agent-network-diagnostic/
```

</td>
<td>

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git && cd foundry-agent-network-diagnostic
codex mcp add foundry-net-diag -- python3 -m src.mcp_server
# Or add [mcp_servers.foundry-net-diag] to ~/.codex/config.toml + copy SKILL.md
```

</td>
</tr>
</table>

**GitHub Copilot CLI (`~/.copilot/mcp-config.json`)** — plus copy [`SKILL.md`](SKILL.md) into
`~/.copilot/skills/foundry-agent-network-diagnostic/SKILL.md`:

```json
{
  "mcpServers": {
    "foundry-net-diag": {
      "type": "local",
      "command": "python3",
      "args": ["-m", "src.mcp_server"],
      "cwd": "/path/to/foundry-agent-network-diagnostic",
      "tools": ["*"]
    }
  }
}
```

<details>
<summary>OpenAI Codex CLI <code>~/.codex/config.toml</code> snippet</summary>

```toml
[mcp_servers.foundry-net-diag]
command = "python3"
args = ["-m", "src.mcp_server"]
cwd = "/path/to/foundry-agent-network-diagnostic"
```

</details>

### 5 Read-Only MCP Tools

All five tools expose `readOnlyHint: true`, `destructiveHint: false`, and mandatory redaction:

| Tool | Purpose |
| --- | --- |
| `list_diagnostic_checks` | List all 8 checks, categories, optional config keys, and required read-only permissions |
| `run_network_diagnostic` | Execute all 8 checks (or a subset, live or mock) and return a redacted schema `2.0` report + `root_cause` |
| `check_private_mcp_endpoint` | Run Check 7 directly: split-horizon DNS public-IP leak, Private Endpoint state, TLS/SNI cert, and NSG rules |
| `check_outbound_egress` | Run Check 8 directly: `defaultOutboundAccess`, UDR forced tunneling/blackholes, Azure Firewall FQDNs/TLS, NSG tags, and proxy `NO_PROXY` |
| `diff_template16_topology` | Run Check 4 directly: 5-dimension diff against the official Template 16 private-APIM reference pattern |

---

## ✨ Features

- **8-check read-only pipeline** — covers VM baseline DNS and backend reachability (Checks 1–2),
  Foundry connection & Template 16 topology diff (Checks 3–4), DNS resolver & APIM log root-cause
  verdict (Checks 5–6), **Private MCP server endpoint readiness** (Check 7), and **agent subnet
  outbound egress posture** (Check 8).
- **AI coding agent native** — zero-dependency stdio MCP server (`python3 -m src.mcp_server`),
  portable [`SKILL.md`](SKILL.md), and pure stdout `--json` (schema `2.0`) with no ANSI escapes.
- **Template 16 topology diff** — compares your config to the official private-APIM pattern, with an
  *official / your environment / impact* table that explains **why** the path fails.
- **Enforced read-only & automatic privacy redaction** — allowlisted read commands
  (`ReadOnlyViolationError`), KQL/CLI injection guards, and automatic masking of credentials,
  subscription/tenant IDs, private IPs, and private endpoints.
- **Static single-file HTML dashboard** — opens with no internet, no CDN, no JS dependencies
  (closed-network safe), plus a copy-paste Microsoft support-case block.
- **Reusable across BYO VNet environments** — config-driven, zero hardcoded identifiers.

## 🎯 What it diagnoses

In a **Standard Agent BYO VNet** environment, three network failure classes regularly stall
deployments:

1. **Data Proxy → private APIM DNS failures (Checks 1–6):** a VM in the same subnet resolves the
   backend hostname fine, yet the agent call fails with `Name or service not known` — a
   name-resolution break before the backend is ever reached.
2. **Private MCP server endpoint failures (Check 7):** split-horizon DNS leaks resolving a private
   MCP hostname to a public IP (`403` / public-network-access-disabled), unapproved Private
   Endpoints, untrusted or expiring TLS/SNI certificates, or explicit NSG Deny rules on the MCP port.
3. **Agent subnet outbound egress breaks (Check 8):** private subnets with
   `defaultOutboundAccess=false` and no NAT Gateway/NVA, UDR `0.0.0.0/0` blackholes or forced
   tunneling missing Azure service-tag bypasses, Azure Firewall blocking required FQDNs or applying
   TLS inspection to control-plane traffic, outbound NSG denies, or proxy `NO_PROXY` gaps.

This tool isolates which stage breaks and separates environment configuration issues from platform
path issues.

## 🏗️ How it works

```mermaid
flowchart LR
    A[Agent endpoint] --> B[Tools Service]
    B --> C[Data Proxy<br/>managed host layer]
    C -->|DNS + egress| D[(Your VNet)]
    D --> E[Backend<br/>private APIM]
    D --> M[Private MCP<br/>Check 7]
    D --> O[Outbound Egress<br/>UDR / FW / NSG / Proxy<br/>Check 8]
    E --> F[Model / upstream]
    style C fill:#fff3cd,stroke:#9a6700
    style E fill:#e6f4ea,stroke:#1a7f37
    style M fill:#e8f0fe,stroke:#0969da
    style O fill:#f3e8ff,stroke:#8250df
```

Checks 1–2 prove the backend is healthy and reachable from a VM; Checks 3–6 localize private APIM
failures to the **resolution stage on the managed path**; Check 7 audits **private MCP endpoints**;
Check 8 audits **agent subnet outbound egress**. See
[`docs/PLATFORM_PATTERN.md`](docs/PLATFORM_PATTERN.md) for the full path model.

## 📋 Prerequisites

- **Python 3.10+** (standard library only — nothing to `pip install`).
- **Zero Azure needed** for `--mock` or `--mock --json`.
- For live diagnostics: a **Linux jump-box VM inside the VNet**, **Azure CLI** authenticated
  read-only (`az login`), and read access to the relevant resources / Log Analytics workspaces.

## 🚀 Quickstart

> 🟢 **New here?** For a slower, copy-paste, step-by-step walkthrough, start with
> **[`docs/QUICKSTART.md`](docs/QUICKSTART.md)** — no Azure needed for the first demo.

**1. Try it right now with zero Azure (pure redacted JSON on stdout):**

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git
cd foundry-agent-network-diagnostic
python3 src/diagnose.py --mock --json
```

**2. Render the full 8-check HTML dashboard locally (zero Azure):**

```bash
python3 src/diagnose.py --config config.sample.json --mock
open report.html        # macOS
# xdg-open report.html  # Linux
```

**3. Run against your real BYO VNet environment (read-only):**

```bash
az login
cp config.sample.json config.json
# edit config.json (config.json is gitignored; private_mcp and egress blocks are optional)

python3 src/diagnose.py --config config.json                   # HTML + JSON + console
python3 src/diagnose.py --config config.json --json            # pure redacted JSON on stdout
python3 src/diagnose.py --config config.json --checks 7,8 --json
python3 src/diagnose.py --config config.json --checks 1,2,4,7,8 --redact --out-dir ./out
python3 src/diagnose.py --config config.json --no-write --no-color
```

> Tip: `--json` enables `--redact` by default and skips writing files unless `--out-dir` is passed.
> Pass `--no-redact` only for local troubleshooting (credentials, tokens, SAS, subscription IDs, and
> tenant IDs are still scrubbed).

Full install/usage walkthrough: [`docs/USAGE.md`](docs/USAGE.md).

## 🧭 Two ways to diagnose

You can either spin up a throwaway **reproduction lab** and watch the tool work end to
end, or point it at an **environment you already have**. Both end at the same read-only
`report.html`. Full guide: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

| | **Method 1 — deploy & verify** | **Method 2 — verify existing** |
| --- | --- | --- |
| Use when | You want a clean lab to see it work | You already have a deployed environment |
| Creates Azure resources? | Yes (a small lab you own) | **No** — read-only |
| Command | `bash deploy/deploy.sh` | `bash deploy/verify-existing.sh` |

**Method 1 — deploy a reproduction lab, then verify:**

```bash
bash deploy/deploy.sh --what-if --location eastus          # free preview, creates nothing
bash deploy/deploy.sh --scenario lab --location eastus --yes   # deploy → diagnose → report.html
bash deploy/destroy.sh --resource-group rg-agent-net-lab --yes # tear it down when done
```

It provisions a small real network path (VNet + delegated agent subnet + private-endpoint
backend behind a custom private FQDN), writes `config.json` from the outputs, runs the
diagnostic, and opens `report.html`. Use `--scenario apim` for a faithful (but ~45-min,
costlier) API Management gateway path.

**Method 2 — verify an environment that is already deployed** (creates nothing):

```bash
bash deploy/verify-existing.sh        # prompts for endpoint + network settings, then diagnoses
```

> Only `deploy.sh` / `destroy.sh` touch Azure resources (a resource group you name). The
> **diagnostic itself is always read-only.**

<details>
<summary>Example console output (mock, v1.2.0 — 8 checks)</summary>

```
Foundry Agent Network Diagnostic
  mode=mock  generated=2026-12-01T14:09:05.138678+00:00  v1.2.0
------------------------------------------------------------------------
            [PASS]  Hostname resolution (VM perspective)
            [PASS]  Backend reachability (network layer)
            [WARN]  Foundry connection topology
            [WARN]  Topology diff vs official Template 16
            [FAIL]  DNS query observation (root-cause)
            [FAIL]  APIM gateway log correlation
            [FAIL]  Private MCP server endpoint readiness
            [WARN]  Outbound egress path readiness
------------------------------------------------------------------------
  PASS=2  WARN=3  FAIL=3  SKIPPED=0  INFO=0

  VERDICT: DNS query never reached your resolver — the managed agent path appears to bypass this VNet DNS path
           Check 6 corroborates: no request reached APIM in the window — the break is before the backend.
```
</details>

## 🔍 The 8 checks

| # | Check | What it looks at | PASS / WARN / FAIL means |
| --- | --- | --- | --- |
| 1 | **Hostname resolution (VM)** | Resolves the backend FQDN from the VM; dumps `/etc/resolv.conf` | PASS = VM baseline OK · FAIL = VM can't resolve |
| 2 | **Backend reachability** | TCP + TLS to the VIP:443 (SNI = your FQDN) | PASS = backend alive & reachable · FAIL = network/backend issue |
| 3 | **Foundry connection topology** | Connection category (`ModelGateway` vs `ApiManagement`); agent subnet delegation | WARN = diverges from recommended |
| 4 | **Topology diff vs Template 16** | 5-dimension diff: official / your environment / impact | WARN = config diverges from the supported pattern |
| 5 | **DNS query observation** ★ | Did a query for the FQDN reach the resolver? 3-way verdict | FAIL = no query / failed query · root-cause direction |
| 6 | **APIM gateway log correlation** | Did a request reach APIM in the same window? | FAIL = break is before APIM (DNS stage) |
| 7 | **Private MCP server endpoint readiness** | Split-horizon DNS public-IP leak, Private Endpoint approval state, TLS/SNI cert trust & expiry, NSG port deny rules | PASS = private MCP ready · WARN = IP mismatch / expiring cert · FAIL = public-IP leak, PE not approved, TLS error, or NSG deny |
| 8 | **Outbound egress path readiness** | Subnet `defaultOutboundAccess`, UDR forced tunneling/blackholes, Azure Firewall FQDNs/TLS inspection, NSG outbound service tags, proxy `NO_PROXY` | PASS = egress posture healthy · WARN = partial visibility or forced-tunnel gaps · FAIL = UDR blackhole, blocked firewall/NSG, TLS inspection, or `NO_PROXY` gap |

★ Check 5 splits **environment configuration** (DNS zone-link / forwarding) from the **platform
path** (managed resolver behavior); Checks 7–8 extend the same read-only evidence model to Private
MCP servers and agent subnet outbound egress (both are optional and gracefully `SKIPPED` when
omitted from `config.json`).

## 🧩 Template 16 topology explained

**Template 16** is this tool's shorthand for the official Foundry **network-secured Standard Agent +
private APIM** reference topology — the *supported* network shape that the
[foundry-samples](https://github.com/microsoft-foundry/foundry-samples) repo publishes as numbered
Bicep/Terraform infrastructure templates. **Check 4** diffs your actual environment against it across
**5 dimensions**.

> **Naming note:** the official samples are numbered and evolve over time. Today the network-secured
> Standard Agent (private-APIM) variant ships as Bicep `15-private-network-standard-agent-setup` /
> Terraform `15b-…-byovnet`. *"Template 16" is this asset's conceptual label*, not an official product
> name — always confirm the current number in the samples repo.

| Dimension | Template 16 expects | Why it matters |
| --- | --- | --- |
| **APIM exposure** | Inbound **Private Endpoint** on the APIM service | A classic internal-VNet-mode VIP may not be resolvable by the managed Data Proxy resolver path |
| **Backend DNS zone** | `privatelink.azure-api.net` (Azure-managed zone) | A custom private-only FQDN lives in a *separate* zone that must be explicitly linked into the resolver path |
| **Foundry connection category** | `ApiManagement` | A generic `ModelGateway`/custom connection can change how the hostname is presented to the Data Proxy |
| **Agent subnet delegation** | Delegated to `Microsoft.App/environments` | Required so the platform can place its managed hosts on the expected network path |
| **Private DNS zone link** | Backend zone **linked to the agent-path resolver/VNet** | Even a correct zone fails if it isn't linked — the **single most common break in BYO custom-FQDN setups** |

**Official sources** (the Check 4 baseline):

- [foundry-samples — Bicep infrastructure templates (index)](https://github.com/microsoft-foundry/foundry-samples/tree/main/infrastructure/infrastructure-setup-bicep)
- [Network-secured Standard Agent — Bicep `15-private-network-standard-agent-setup`](https://github.com/microsoft-foundry/foundry-samples/tree/main/infrastructure/infrastructure-setup-bicep/15-private-network-standard-agent-setup)
- [BYO VNet Standard Agent — Terraform `15b-private-network-standard-agent-setup-byovnet`](https://github.com/microsoft-foundry/foundry-samples/tree/main/infrastructure/infrastructure-setup-terraform/15b-private-network-standard-agent-setup-byovnet)
- [Connect to API Management using a private endpoint (`privatelink.azure-api.net`)](https://learn.microsoft.com/en-us/azure/api-management/api-management-using-with-private-endpoints)

See [`docs/REFERENCES.md`](docs/REFERENCES.md) for the full source list and verification notes.

## 📊 Sample output

<p align="center">
  <img src="examples/sample_report.png" alt="Foundry Agent Network Diagnostic full HTML dashboard" width="760">
</p>

Every run writes a self-contained `report.html` (the [sample](examples/sample_report.html) shown
above) and `report.json` (schema `2.0`), or emits pure redacted JSON to stdout with `--json`:

- a **root-cause verdict banner** at the top (plus a `REDACTED` badge when `--redact` is active),
- eight **color-coded cards** (green PASS / amber WARN / red FAIL / grey SKIPPED) with raw evidence,
- the **Check 4 topology table**, and
- a **copy-paste support-case block** at the bottom.

## 🔒 Safety & Security

> **This tool is strictly read-only and makes NO changes to your Azure resources.**
> It only reads configuration and logs you already have access to. No resource is ever created,
> updated, or deleted.

- **Enforced read-only command allowlist (`ReadOnlyViolationError`):** `src/checks/common.py`
  permits only `az`, `dig`, and `nslookup`, and restricts `az` to read-only verbs (`show`, `list`,
  `query`, and effective route/NSG reads). Any mutating verb (`create`, `update`, `delete`, `set`,
  `rest`, `deploy`, `exec`, `run-command`, etc.) or non-allowlisted binary fails closed.
- **KQL & CLI injection guards (`InputValidationError`):** Strict RFC 1123 hostname validation,
  leading-`-` CLI option injection guards, ARM resource ID / workspace ID validation, and KQL
  literal sanitization (`sanitize_kql_literal`).
- **Automatic privacy redaction (`src/redaction.py`):** Credentials (Bearer tokens, JWTs, SAS
  signatures, API keys, passwords, embedded URL credentials), subscription IDs (`sub-****xxxx`),
  and tenant IDs (`tenant-****xxxx`) are **always** scrubbed — even with `--no-redact`. When
  `--redact` is enabled (default in `--json` mode and mandatory across all MCP server tools),
  RFC 1918/ULA private IPs, `privatelink.*` / internal hostnames, and ARM resource names are masked
  across the entire report and `support_block`.
- **Safe defaults:** `config.json` and `.env*.local` are gitignored so environment values are never
  committed.

## 💡 Example scenario

A regulated enterprise runs a Standard Agent in a BYO VNet, with a **classic internal-mode APIM**
behind a **custom private-only FQDN** (`llm.<your-apim>.<your-domain>`). A VM in the agent subnet
resolves that FQDN and reaches APIM on 443 — yet the agent call fails with `Name or service not
known`. Running this tool produces: Checks 1–2 **PASS** (VM + backend fine), Check 4 **WARN**
(four dimensions diverge from Template 16), Checks 5–6 **FAIL** (no DNS query and no APIM request at
repro time), plus Check 7/8 signals if a private MCP endpoint leaks a public IP or UDR/firewall
rules miss required Foundry egress paths. Verdict: the break is **before the backend, at the
resolution stage** — direction *platform path*, marked "needs verification".

## ❓ FAQ / Troubleshooting

- **Do I need to install anything?** No — both the 8-check diagnostic and the stdio MCP server
  (`python3 -m src.mcp_server`) use Python 3.10+ standard library only. `requirements.txt` only
  lists *optional* extras for the SDK A/B helper.
- **`az` calls return permission errors.** Those checks become **SKIPPED** with a manual-input
  fallback — the tool never crashes. Re-run with broader read access if you can.
- **Check 5/6 are SKIPPED.** You didn't provide a Log Analytics workspace, so they ran in manual
  mode. Answer the single question each prints, or add `dns_resolver_log` / `apim_gateway_log` to
  `config.json`.
- **Check 7/8 are SKIPPED.** `private_mcp` and `egress` blocks in `config.json` are optional —
  populate them (see `config.sample.json`) or pass `--checks 7,8` when diagnosing Private MCP or
  outbound egress.
- **Can I run it offline / in a closed network?** Yes. `report.html` is a single self-contained file
  with no external dependencies. `--mock` and `--mock --json` run with no Azure or network at all.
- **Is it safe to share the report or pipe it into an AI agent?** Yes — use `--redact` (default in
  `--json` mode and mandatory in the MCP server) to mask private IPs, private endpoints, and ARM
  names automatically. Secrets and subscription/tenant IDs are always scrubbed.

## 📚 References

- [`SKILL.md`](SKILL.md) — AI coding agent skill playbook (Claude Code, Codex CLI, Copilot CLI).
- [Live Browser Tutorial](https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html)
  ([`docs/tutorial.html`](docs/tutorial.html)) — 5-minute walkthrough video and quick links.
- [`docs/QUICKSTART.md`](docs/QUICKSTART.md) — step-by-step, run-it-locally guide for first-time users.
- [`docs/USAGE.md`](docs/USAGE.md) — full CLI flags, schema `2.0`, Checks 7–8 config, and MCP guide.
- [`docs/REFERENCES.md`](docs/REFERENCES.md) — official Microsoft Learn pages and the foundry-samples
  network-secured Standard Agent (private-APIM) templates that define the **Template 16** baseline.
- [`docs/PLATFORM_PATTERN.md`](docs/PLATFORM_PATTERN.md) — the Foundry Agent path model and why
  internal-mode + custom FQDN diverges.
- [`docs/SUPPORT_CASE_GUIDE.md`](docs/SUPPORT_CASE_GUIDE.md) — what to include in a Microsoft support case.
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — the two diagnostic methods + the reproduction-lab deploy automation.

## 📝 Changelog

See [`CHANGELOG.md`](CHANGELOG.md). Current release: **v1.2.0**.

## 👤 Author

**Hyeonsang Jeon** · Microsoft Global Black Belt AI Apps

---

**English | [한국어](README.ko.md)** · Licensed under [MIT](LICENSE).
