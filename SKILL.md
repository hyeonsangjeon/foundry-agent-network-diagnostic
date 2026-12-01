---
name: foundry-agent-network-diagnostic
description: >
  Diagnose Microsoft Foundry Standard Agent (BYO VNet) private network failures
  across private APIM / Data Proxy DNS breaks, private MCP server endpoint
  DNS/split-horizon/Private Endpoint/TLS/NSG failures, and agent subnet outbound
  egress UDR/Azure Firewall/NSG/proxy gaps. Strictly read-only (readOnlyHint: true,
  destructiveHint: false), zero third-party dependencies (Python 3.10+ stdlib only),
  with automatic privacy redaction. Use via stdio MCP server or pure CLI --json in
  Claude Code, OpenAI Codex CLI, and GitHub Copilot CLI.
---

# Foundry Agent Network Diagnostic — Agent Skill

Pinpoint where a **Microsoft Foundry Standard Agent (BYO VNet)** private network path
breaks in one read-only run.

- **Tool version:** `1.2.0` | **JSON schema:** `2.0` | **Checks:** 8 read-only checks
- **Runtime:** Python 3.10+ standard library only (zero third-party dependencies)
- **Stdio MCP server:** `python3 -m src.mcp_server` (JSON-RPC 2.0 over stdio)
- **Live browser tutorial:** <https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html> (source: `docs/tutorial.html`)

---

## Read-Only & Privacy Redaction Contract

This skill and its backing MCP server are **strictly read-only** and safe for regulated,
closed-network, and enterprise VNet triage:

1. **MCP Safety Annotations:** Every MCP tool exposed by `python3 -m src.mcp_server`
   declares `readOnlyHint: true` and `destructiveHint: false`, and enforces **mandatory
   redaction** on all returned payloads.
2. **Command Allowlist (`ReadOnlyViolationError`):** Subprocess execution in
   `src/checks/common.py` permits only `az`, `dig`, and `nslookup`. Azure CLI calls are
   restricted to read-only verbs (`show`, `list`, `query`,
   `list-effective-route-table`, `list-effective-nsg`, `show-effective-route-table`,
   `list-effective-network-security-group`). Any mutating verb (`create`, `update`,
   `delete`, `set`, `rest`, `deploy`, `exec`, `run-command`, etc.) or non-allowlisted
   binary raises `ReadOnlyViolationError`.
3. **Injection Guards (`InputValidationError`):** Hostnames are validated against strict
   RFC 1123 rules, CLI values reject leading `-` flag injection and control characters,
   Azure ARM IDs and workspace IDs are validated, and Log Analytics KQL literals pass
   through `sanitize_kql_literal`.
4. **Automatic Privacy Redaction & Masking (`src/redaction.py`):**
   - **Always scrubbed** (even when `--no-redact` is passed on the CLI): Bearer tokens,
     JWTs, Azure SAS signatures, API keys, passwords/secrets, embedded URL credentials,
     subscription IDs (`sub-****xxxx`), and tenant IDs (`tenant-****xxxx`).
   - **Masked when redaction is active** (default in `--json` mode and mandatory across
     all MCP tools): RFC 1918 / IPv6 ULA private IPs (`10.*.*.40`), private endpoints and
     `privatelink.*` hostnames (`pe-****.privatelink.azure-api.net`), internal hostnames
     (`host-****.example.com`), and ARM resource group / resource names (`rg-****`,
     `acct-****`, `pe-****`, `vnet-****`, `snet-****`, `rt-****`, `fw-****`, `nsg-****`).
5. **No Side Effects by Default:** CLI `--json` mode prints a single pure JSON document to
   stdout with zero ANSI escape sequences and skips disk writes unless `--out-dir` is
   explicitly passed. Do **not** run `deploy/deploy.sh` or `deploy/destroy.sh` during
   read-only diagnosis unless the operator explicitly requests lab provisioning or teardown.

---

## 3-Line Setup (Claude Code, Codex CLI, GitHub Copilot CLI)

All three coding agents use the exact same zero-dependency stdio MCP server
(`python3 -m src.mcp_server`) and this `SKILL.md` file.

### Claude Code

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git && cd foundry-agent-network-diagnostic
claude mcp add foundry-net-diag -- python3 -m src.mcp_server
mkdir -p .claude/skills/foundry-agent-network-diagnostic && cp SKILL.md .claude/skills/foundry-agent-network-diagnostic/SKILL.md
```

### OpenAI Codex CLI

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git && cd foundry-agent-network-diagnostic
codex mcp add foundry-net-diag -- python3 -m src.mcp_server
mkdir -p ~/.codex/skills/foundry-agent-network-diagnostic && cp SKILL.md ~/.codex/skills/foundry-agent-network-diagnostic/SKILL.md
```

Or add the server block directly to `~/.codex/config.toml`:

```toml
[mcp_servers.foundry-net-diag]
command = "python3"
args = ["-m", "src.mcp_server"]
cwd = "/path/to/foundry-agent-network-diagnostic"
```

### GitHub Copilot CLI

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git && cd foundry-agent-network-diagnostic
mkdir -p ~/.copilot/skills/foundry-agent-network-diagnostic && cp SKILL.md ~/.copilot/skills/foundry-agent-network-diagnostic/SKILL.md
# Add the MCP server entry below to ~/.copilot/mcp-config.json
```

`~/.copilot/mcp-config.json`:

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

---

## When to Use Each MCP Tool

All 5 tools run over stdio JSON-RPC 2.0 via `python3 -m src.mcp_server` with
`readOnlyHint: true`, `destructiveHint: false`, and mandatory redaction.

| MCP Tool | Use When | Scope & Output |
| --- | --- | --- |
| `list_diagnostic_checks` | You need to discover available checks, categories, optional config keys, or required Azure read permissions before running probes | Local metadata for Checks 1–8; zero network or Azure calls |
| `run_network_diagnostic` | You want an end-to-end 8-check triage (live config or zero-Azure mock) or a targeted subset with synthesized `root_cause` and `recommended_actions` | Runs selected Checks 1–8 and returns a redacted schema `2.0` diagnostic report |
| `check_private_mcp_endpoint` | A Foundry Agent fails calling a private MCP server (403 / public-network-access-disabled, split-horizon public IP leak, unapproved Private Endpoint, untrusted/expiring TLS cert, or NSG port deny) | Runs Check 7 directly against the MCP endpoint and returns redacted evidence + verdict |
| `check_outbound_egress` | A Foundry Agent in a BYO VNet suffers outbound timeouts, token/image pull failures, `defaultOutboundAccess=false` drops, UDR forced-tunneling gaps, Azure Firewall FQDN/TLS blocks, NSG denies, or proxy `NO_PROXY` issues | Runs Check 8 directly against subnet/UDR/Firewall/NSG/proxy settings and returns redacted evidence + verdict |
| `diff_template16_topology` | You want a fast, read-only comparison of a private-APIM / BYO VNet layout against the official Template 16 5-dimension reference pattern without querying Log Analytics | Runs Check 4 and returns the official / observed / impact topology diff rows |

---

## CLI `--json` Quick Reference

When calling the CLI directly instead of MCP, use `--json` for pure, redacted schema `2.0`
output on stdout (no ANSI codes, no disk writes unless `--out-dir` is given):

```bash
# 1. Zero-Azure mock run — pure redacted schema 2.0 JSON on stdout
python3 src/diagnose.py --mock --json

# 2. Full 8-check live run against config.json (redacted JSON on stdout)
python3 src/diagnose.py --config config.json --json

# 3. Targeted Private MCP + Outbound Egress checks only
python3 src/diagnose.py --config config.json --checks 7,8 --json

# 4. Run a subset, emit redacted JSON to stdout, and write report.html / report.json
python3 src/diagnose.py --config config.json --checks 1,2,4,7,8 --out-dir ./out --redact --json

# 5. Plain console summary without writing report files
python3 src/diagnose.py --config config.json --no-write --no-color

# 6. Keep private IPs/hostnames unmasked locally (secrets & subscription/tenant IDs stay scrubbed)
python3 src/diagnose.py --config config.json --json --no-redact
```

| CLI Flag | Default | Behavior |
| --- | --- | --- |
| `--config` | `config.json` | Path to diagnostic config JSON (optional in `--mock` mode) |
| `--mock` | off | Run with built-in mock scenario (zero Azure or network calls) |
| `--checks` | all (`1..8`) | Comma-separated check numbers, e.g. `1,2,4,7,8` or `7,8` |
| `--out-dir` | `.` (console) / none (`--json`) | Directory for `report.html` and `report.json` |
| `--no-color` | off | Disable ANSI color codes in console output |
| `--json` | off | Emit pure schema `2.0` JSON to stdout; defaults to `--redact` and skips disk writes unless `--out-dir` is set |
| `--redact` | on in `--json`, off in console | Mask private IPs, `privatelink.*` / internal hostnames, and ARM names |
| `--no-redact` | off | Keep private IPs/hostnames unmasked; credentials, tokens, SAS, subscription IDs, and tenant IDs remain scrubbed |
| `--no-write` | off | Suppress writing `report.html` and `report.json` to disk |

---

## 8-Check Root-Cause Triage Matrix

Use the check results and `root_cause.suspected_layer` to route next actions. Always
present remediation as operator-approved changes — never mutate Azure resources from this
read-only skill.

| # | Check ID & Name | Category | Typical Failure Layer / Signal | Non-Mutating Operator Remediation Path |
| --- | --- | --- | --- | --- |
| 1 | `check1` — Hostname resolution (VM perspective) | `dns` | `vnet_dns_baseline`: VM cannot resolve `backend_fqdn` or resolves to the wrong IP | Verify Private DNS Zone A record, VNet link on the resolver VNet, and custom DNS server settings (`resolv.conf`) before testing managed agent traffic |
| 2 | `check2` — Backend reachability (network layer) | `reachability` | `vnet_backend_tcp_tls`: TCP:443 timeout/refused or TLS/SNI handshake failure from VM | Verify NSG inbound 443 on the backend/PE subnet, UDR path to `expected_private_vip`, and TLS certificate SNI binding on the backend |
| 3 | `check3` — Foundry connection topology | `topology` | Connection category (`ModelGateway` vs `ApiManagement`) or missing subnet delegation | Review the Foundry gateway connection type in Azure Portal and confirm the agent subnet is delegated to `Microsoft.App/environments` |
| 4 | `check4` — Topology diff vs official Template 16 | `topology` | `apim_private_topology`: divergence across APIM exposure, DNS zone, connection category, delegation, or DNS zone link | Align the environment with the official private-APIM reference pattern (inbound Private Endpoint, `privatelink.azure-api.net`, `ApiManagement` connection, `Microsoft.App/environments` delegation, linked Private DNS Zone) |
| 5 | `check5` — DNS query observation (root-cause) | `dns` | `no_query` (`managed_agent_dns_resolver`) vs `nxdomain_or_timeout` (`private_dns_zone_or_forwarding`) vs `answered_but_failed` | For `nxdomain_or_timeout`: fix Private DNS Zone link or conditional forwarding. For `no_query` / `answered_but_failed`: corroborate with Check 6 and attach `support_block` to a Microsoft support case |
| 6 | `check6` — APIM gateway log correlation | `logs` | `apim_gateway_ingress`: zero APIM hits vs hits present during repro window | Zero APIM hits corroborate a pre-APIM break (DNS/network); APIM hits shift triage to APIM policies, authentication, or upstream model routing |
| 7 | `check7` — Private MCP server endpoint readiness | `private_mcp` | `private_mcp_dns_split_horizon` (`public_ip_leak`), `private_endpoint_approval` (`pe_not_approved`), `private_mcp_tls_certificate` (`tls_untrusted_or_mismatch` / `cert_expiring_soon`), `private_mcp_nsg_rules` (`nsg_blocked`) | Link the Private DNS Zone to stop public-IP leaks, approve Pending Private Endpoint connections, deploy a CA-trusted cert (>= TLS 1.2, matching SAN/SNI, >30 days validity), and allow TCP on the MCP port through NSGs |
| 8 | `check8` — Outbound egress path readiness | `outbound_egress` | `agent_subnet_outbound_nat`, `agent_subnet_udr_routing`, `egress_azure_firewall_rules`, `egress_azure_firewall_tls`, `agent_subnet_nsg_outbound`, `explicit_proxy_no_proxy` | Attach NAT Gateway or valid NVA UDR when `defaultOutboundAccess=false`; remove `0.0.0.0/0 -> None` blackholes; add service-tag bypass routes or allow required Foundry FQDNs in Azure Firewall (disable TLS inspection for control-plane traffic); allow required outbound NSG service tags; add `168.63.129.16`, `.privatelink.*`, and private backend/MCP domains to `NO_PROXY` |
