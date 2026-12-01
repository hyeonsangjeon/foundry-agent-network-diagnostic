<!-- 언어 토글 -->
**[English](README.md) | 한국어**

<h1 align="center">Foundry Agent Network Diagnostic</h1>

<p align="center">
  <strong>Foundry Standard Agent(BYO VNet)의 프라이빗 APIM · Private MCP · 아웃바운드 이그레스 경로를 한 번에 점검하는 8개 체크 읽기 전용 진단 도구 — 엔지니어와 AI 코딩 에이전트(MCP + SKILL.md) 모두 바로 씁니다.</strong>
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
  <a href="https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html"><img src="docs/media/demo.gif" alt="한 번 실행 — 8개 읽기 전용 체크 — 색상 root-cause 판정" width="860"></a>
</p>

<p align="center">
  <strong>한 번 실행 → 8개 체크 → 공유 가능한 HTML 대시보드 또는 자동 마스킹 JSON 판정.</strong>
</p>

<p align="center">
  <a href="https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html"><img alt="▶ 브라우저 튜토리얼 바로 보기" src="https://img.shields.io/badge/%E2%96%B6%20Live%20Browser%20Tutorial-Watch%20Now-d29922?style=for-the-badge"></a>
  &nbsp;
  <a href="#ai-coding-agents"><img alt="🤖 AI 에이전트 빠른 시작 — MCP + SKILL.md" src="https://img.shields.io/badge/%F0%9F%A4%96%20AI%20Agent%20Quick%20Start-MCP%20%2B%20SKILL.md-8250df?style=for-the-badge"></a>
</p>

<p align="center">
  <b>브라우저 튜토리얼 및 다운로드:</b>
  <a href="https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html">웹에서 바로 보기</a> ·
  <a href="docs/tutorial.html"><code>docs/tutorial.html</code></a> ·
  <a href="https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic/releases/download/v1.1.0/foundry-agent-network-diagnostic-tutorial.ko.mp4">MP4 한국어 (5분)</a> ·
  <a href="https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic/releases/download/v1.1.0/foundry-agent-network-diagnostic-tutorial.en.mp4">MP4 English (5 min)</a> ·
  <a href="SKILL.md"><code>SKILL.md</code></a>
</p>

<p align="center">
  <sub><b>Azure 없이 바로 JSON 데모:</b> <code>python3 src/diagnose.py --mock --json</code> &nbsp;|&nbsp; <b>읽기 전용 stdio MCP 서버:</b> <code>python3 -m src.mcp_server</code></sub>
</p>

> **TL;DR**
> - **무엇을:** 외부 패키지 없는(Python 3.10+ 표준 라이브러리 전용) 읽기 전용 8개 체크 진단 도구.
>   Foundry Standard Agent(BYO VNet)의 프라이빗 APIM / Data Proxy DNS 장애(Check 1–6),
>   **Private MCP 서버 엔드포인트**(Check 7), **에이전트 서브넷 아웃바운드 이그레스**(Check 8)를
>   한 번에 격리합니다.
> - **누구를 위해:** 폐쇄형 VNet에서 Foundry Agent를 운영하는 엔지니어와 Claude Code · OpenAI Codex CLI ·
>   GitHub Copilot CLI 같은 AI 코딩 에이전트.
> - **어떻게:** CLI 한 줄(`--mock --json` 또는 `--config config.json`)이나 MCP 도구 호출 한 번으로
>   자체 완결 `report.html` 또는 자동 마스킹된 스키마 `2.0` JSON과 root-cause 판정을 얻습니다.

---

<a id="ai-coding-agents"></a>

## 🤖 AI 코딩 에이전트에서 바로 쓰기 (MCP 서버 & SKILL.md)

외부 의존성이 없는 내장 **stdio MCP 서버**(`python3 -m src.mcp_server`, JSON-RPC 2.0 over stdio,
Python 3.10+ stdlib 전용)를 연결하고 [`SKILL.md`](SKILL.md)를 에이전트 워크스페이스에 두면 됩니다.
모든 MCP 도구는 `readOnlyHint: true`, `destructiveHint: false`, 필수 마스킹을 강제합니다.

**3줄 설정:**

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
# 선택 스킬: SKILL.md를 .claude/skills/foundry-agent-network-diagnostic/에 복사
```

</td>
<td>

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git && cd foundry-agent-network-diagnostic
codex mcp add foundry-net-diag -- python3 -m src.mcp_server
# 또는 ~/.codex/config.toml에 [mcp_servers.foundry-net-diag] 추가 + SKILL.md 복사
```

</td>
</tr>
</table>

**GitHub Copilot CLI (`~/.copilot/mcp-config.json`)** — 함께 [`SKILL.md`](SKILL.md)를
`~/.copilot/skills/foundry-agent-network-diagnostic/SKILL.md`에 복사하세요:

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
<summary>OpenAI Codex CLI <code>~/.codex/config.toml</code> 설정 예시</summary>

```toml
[mcp_servers.foundry-net-diag]
command = "python3"
args = ["-m", "src.mcp_server"]
cwd = "/path/to/foundry-agent-network-diagnostic"
```

</details>

### 5개 읽기 전용 MCP 도구

5개 도구 모두 `readOnlyHint: true`, `destructiveHint: false`와 필수 마스킹을 적용합니다.

| 도구 | 용도 |
| --- | --- |
| `list_diagnostic_checks` | 8개 체크 목록, 카테고리, 선택 설정 키, 필요한 읽기 권한 조회 |
| `run_network_diagnostic` | 8개 체크 전체 또는 일부 실행(실환경/mock) 후 마스킹된 스키마 `2.0` 리포트와 `root_cause` 반환 |
| `check_private_mcp_endpoint` | Check 7 단독 실행: split-horizon DNS 공인 IP 누수, Private Endpoint 승인 상태, TLS/SNI 인증서, NSG 규칙 점검 |
| `check_outbound_egress` | Check 8 단독 실행: `defaultOutboundAccess`, UDR 강제 터널링/블랙홀, Azure Firewall FQDN/TLS, NSG 서비스 태그, 프록시 `NO_PROXY` 점검 |
| `diff_template16_topology` | Check 4 단독 실행: 공식 Template 16 private-APIM 레퍼런스 대비 5개 축 diff 반환 |

---

## ✨ 주요 기능 (Features)

- **8단계 읽기 전용 진단** — VM 기준 DNS·백엔드 도달성(Check 1–2), Foundry 연결·Template 16 토폴로지
  diff(Check 3–4), DNS 리졸버·APIM 로그 원인 판정(Check 5–6), **Private MCP 서버 엔드포인트 준비 상태**
  (Check 7), **에이전트 서브넷 아웃바운드 이그레스**(Check 8)까지 한 번에 점검합니다.
- **AI 코딩 에이전트 네이티브** — 외부 패키지 없는 stdio MCP 서버(`python3 -m src.mcp_server`),
  [`SKILL.md`](SKILL.md), ANSI 제어 문자 없는 순수 stdout `--json`(스키마 `2.0`)을 제공합니다.
- **Template 16 토폴로지 diff** — 현재 환경 구성을 공식 private-APIM 패턴과 비교하고,
  *공식 / 현재 환경 / 영향* 3열 표로 **왜 깨지는지** 짚어줍니다.
- **읽기 전용 강제 & 자동 마스킹** — 허용 목록 기반 명령 검증(`ReadOnlyViolationError`),
  KQL/CLI 인젝션 차단, 자격 증명·구독/테넌트 ID·프라이빗 IP·Private Endpoint 자동 마스킹을 내장했습니다.
- **단일 파일 정적 HTML 대시보드** — 인터넷·CDN·외부 JS 없이 열리며(폐쇄망 안전), Microsoft 지원
  티켓에 바로 붙일 요약 블록을 함께 만듭니다.
- **BYO VNet 환경 전반 재사용** — 설정 파일 기반, 하드코딩된 식별자 0.

## 🎯 무엇을 진단하나 (What it diagnoses)

**Standard Agent BYO VNet** 환경에서는 크게 세 가지 네트워크 장애가 자주 발생합니다.

1. **Data Proxy → 프라이빗 APIM DNS 실패 (Check 1–6):** 같은 서브넷의 VM에서는 백엔드 호스트네임이
   잘 풀리는데 에이전트 호출만 `Name or service not known`으로 실패합니다. 백엔드나 TLS 문제가 아니라
   **백엔드 도달 전 이름 해석 단계의 끊김**입니다.
2. **Private MCP 서버 엔드포인트 실패 (Check 7):** split-horizon DNS 누수로 공인 IP가 응답되어
   `403` / public-network-access-disabled가 나거나, Private Endpoint가 미승인 상태이거나, TLS/SNI
   인증서 신뢰·만료 문제 또는 NSG 포트 차단이 걸린 경우를 잡습니다.
3. **에이전트 서브넷 아웃바운드 이그레스 끊김 (Check 8):** `defaultOutboundAccess=false`인데 NAT
   Gateway나 NVA가 없는 구성, `0.0.0.0/0` UDR 블랙홀·강제 터널링의 Azure 서비스 태그 우회 누락,
   Azure Firewall의 필수 FQDN 차단 또는 컨트롤 플레인 TLS 검사, 아웃바운드 NSG 차단, 프록시
   `NO_PROXY` 누락을 찾아냅니다.

이 도구는 어느 계층에서 끊겼는지 격리하고, 환경 구성 문제인지 플랫폼 경로 문제인지 구분합니다.

## 🏗️ 동작 원리 (How it works)

```mermaid
flowchart LR
    A[Agent endpoint] --> B[Tools Service]
    B --> C[Data Proxy<br/>managed host layer]
    C -->|DNS + egress| D[(BYO VNet)]
    D --> E[Backend<br/>private APIM]
    D --> M[Private MCP<br/>Check 7]
    D --> O[Outbound Egress<br/>UDR / FW / NSG / Proxy<br/>Check 8]
    E --> F[Model / upstream]
    style C fill:#fff3cd,stroke:#9a6700
    style E fill:#e6f4ea,stroke:#1a7f37
    style M fill:#e8f0fe,stroke:#0969da
    style O fill:#f3e8ff,stroke:#8250df
```

Check 1–2는 백엔드가 살아 있고 VM에서 도달 가능함을 확인하고, Check 3–6은 프라이빗 APIM 장애를
**managed 경로의 해석 단계**로 좁힙니다. Check 7은 **Private MCP 엔드포인트**, Check 8은 **에이전트
서브넷 아웃바운드 이그레스**를 점검합니다. 전체 경로 모델은
[`docs/PLATFORM_PATTERN.md`](docs/PLATFORM_PATTERN.md)를 참고하세요.

## 📋 사전 요구사항 (Prerequisites)

- **Python 3.10+** (표준 라이브러리만 사용 — `pip install` 불필요).
- `--mock` 및 `--mock --json` 데모는 **Azure 없이** 바로 실행됩니다.
- 실환경 진단 시: **VNet 내부 Linux jump-box VM**, 읽기 전용 로그인된 **Azure CLI**(`az login`),
  대상 리소스 및 (선택) Log Analytics 워크스페이스 읽기 권한.

## 🚀 빠른 시작 (Quickstart)

> 🟢 **처음이세요?** 한 줄씩 따라 하는 단계별 가이드는
> **[`docs/QUICKSTART.ko.md`](docs/QUICKSTART.ko.md)** 부터 시작하세요 — 첫 데모에는 Azure가 필요 없습니다.

**1. Azure 없이 바로 실행 (stdout 순수 마스킹 JSON):**

```bash
git clone https://github.com/hyeonsangjeon/foundry-agent-network-diagnostic.git
cd foundry-agent-network-diagnostic
python3 src/diagnose.py --mock --json
```

**2. 로컬에서 8개 체크 HTML 대시보드 바로 보기 (Azure 불필요):**

```bash
python3 src/diagnose.py --config config.sample.json --mock
open report.html        # macOS
# xdg-open report.html  # Linux
```

**3. 실제 BYO VNet 환경 진단 (읽기 전용):**

```bash
az login
cp config.sample.json config.json
# config.json에 환경 값 입력 (gitignore 대상; private_mcp / egress 블록은 선택)

python3 src/diagnose.py --config config.json                   # HTML + JSON + 콘솔
python3 src/diagnose.py --config config.json --json            # stdout 순수 마스킹 JSON
python3 src/diagnose.py --config config.json --checks 7,8 --json
python3 src/diagnose.py --config config.json --checks 1,2,4,7,8 --redact --out-dir ./out
python3 src/diagnose.py --config config.json --no-write --no-color
```

> 팁: `--json` 모드에서는 `--redact`가 기본으로 켜지며, `--out-dir`을 주지 않으면 파일을 디스크에
> 쓰지 않습니다. 로컬 확인용으로 프라이빗 IP/호스트네임을 그대로 보려면 `--no-redact`를 쓰세요
> (자격 증명·토큰·SAS·구독/테넌트 ID는 그래도 항상 마스킹됩니다).

전체 설치/사용 가이드: [`docs/USAGE.ko.md`](docs/USAGE.ko.md).

## 🧭 두 가지 진단 방법

일회용 **재현 랩**을 띄워 처음부터 끝까지 동작을 보거나, **이미 배포된 환경**을 바로 점검할 수
있습니다. 두 방법 모두 동일한 읽기 전용 `report.html`로 끝납니다.
전체 가이드: [`docs/DEPLOYMENT.ko.md`](docs/DEPLOYMENT.ko.md).

| | **방법 1 — 배포 후 검증** | **방법 2 — 기존 환경 검증** |
| --- | --- | --- |
| 사용 시점 | 도구가 동작하는 것을 깔끔하게 보고 싶을 때 | 이미 배포된 환경이 있을 때 |
| Azure 리소스 생성? | 예(본인 소유의 작은 랩) | **아니오** — 읽기 전용 |
| 명령 | `bash deploy/deploy.sh` | `bash deploy/verify-existing.sh` |

**방법 1 — 재현 랩을 배포한 뒤 검증:**

```bash
bash deploy/deploy.sh --what-if --location eastus              # 무료 미리보기, 아무것도 안 만듦
bash deploy/deploy.sh --scenario lab --location eastus --yes   # 배포 → 진단 → report.html
bash deploy/destroy.sh --resource-group rg-agent-net-lab --yes # 끝나면 삭제
```

작은 실제 네트워크 경로(VNet + 위임된 agent subnet + 커스텀 프라이빗 FQDN 뒤의 프라이빗
엔드포인트 백엔드)를 프로비저닝하고, 출력으로 `config.json`을 작성한 뒤 진단을 실행하여
`report.html`을 엽니다. 충실한(단, 약 45분·비용↑) API Management 게이트웨이 경로는
`--scenario apim`을 사용하세요.

**방법 2 — 이미 배포된 환경 검증** (아무것도 만들지 않음):

```bash
bash deploy/verify-existing.sh        # 엔드포인트 + 네트워크 설정을 입력받아 진단
```

> Azure 리소스를 건드리는 것은 `deploy.sh` / `destroy.sh`(사용자가 지정한 리소스 그룹)뿐입니다.
> **진단 자체는 항상 읽기 전용입니다.**

<details>
<summary>콘솔 출력 예시 (mock, v1.2.0 — 8개 체크)</summary>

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

## 🔍 8개의 체크 (The 8 checks)

| # | 체크 | 무엇을 보나 | PASS / WARN / FAIL 의미 |
| --- | --- | --- | --- |
| 1 | **Hostname resolution (VM)** | VM에서 backend FQDN resolve, `/etc/resolv.conf` 덤프 | PASS = VM baseline 정상 · FAIL = VM resolve 실패 |
| 2 | **Backend reachability** | VIP:443에 TCP + TLS (SNI = 대상 FQDN) | PASS = backend 생존·도달 가능 · FAIL = 네트워크/backend 문제 |
| 3 | **Foundry connection topology** | connection category(`ModelGateway` vs `ApiManagement`), agent subnet delegation | WARN = 권장 패턴과 상이 |
| 4 | **Template 16 토폴로지 diff** | 5개 dimension diff: 공식 / 현재 환경 / 영향 | WARN = 지원 패턴과 상이 |
| 5 | **DNS query 관측** ★ | FQDN 질의가 resolver에 도착했나? 3-way 판정 | FAIL = 질의 없음/실패 · root-cause 방향 |
| 6 | **APIM gateway log 대조** | 같은 시각 APIM에 request가 도착했나? | FAIL = APIM 도달 전 실패(DNS 단계) |
| 7 | **Private MCP 서버 엔드포인트 준비 상태** | split-horizon DNS 공인 IP 누수, Private Endpoint 승인 상태, TLS/SNI 인증서 신뢰·만료, NSG 포트 차단 규칙 | PASS = Private MCP 정상 · WARN = IP 불일치 / 만료 임박 · FAIL = 공인 IP 누수, PE 미승인, TLS 오류, NSG 차단 |
| 8 | **아웃바운드 이그레스 경로 준비 상태** | 서브넷 `defaultOutboundAccess`, UDR 강제 터널링/블랙홀, Azure Firewall FQDN/TLS 검사, NSG 아웃바운드 서비스 태그, 프록시 `NO_PROXY` | PASS = 이그레스 정상 · WARN = 부분 가시성 / 강제 터널링 우회 누락 · FAIL = UDR 블랙홀, 방화벽/NSG 차단, TLS 검사, `NO_PROXY` 누락 |

★ Check 5는 **환경 구성**(DNS zone-link / forwarding)과 **플랫폼 경로**(managed resolver 동작)를
가릅니다. Check 7–8은 같은 읽기 전용 근거 모델을 Private MCP 서버와 아웃바운드 이그레스로
확장하며, `config.json`에서 해당 블록을 생략하면 안전하게 `SKIPPED`로 처리됩니다.

## 🧩 Template 16 토폴로지란?

**Template 16**은 이 도구가 공식 Foundry **network-secured Standard Agent + private APIM** 레퍼런스
토폴로지를 부르는 약칭입니다 — [foundry-samples](https://github.com/microsoft-foundry/foundry-samples)
저장소가 번호가 매겨진 Bicep/Terraform 인프라 템플릿으로 배포하는 *지원되는* 네트워크 구성 모양이죠.
**Check 4**가 현재 환경을 이 패턴과 **5개 dimension**으로 비교(diff)합니다.

> **이름 주의:** 공식 샘플은 번호로 관리되며 시간에 따라 바뀝니다. 현재 network-secured Standard
> Agent(private-APIM) 변형은 Bicep `15-private-network-standard-agent-setup` / Terraform
> `15b-…-byovnet`로 배포됩니다. *"Template 16"은 이 자산의 개념적 라벨*이며 공식 제품명이 아닙니다 —
> 실제 번호는 샘플 저장소에서 재확인하세요.

| Dimension | Template 16 기대값 | 왜 중요한가 |
| --- | --- | --- |
| **APIM exposure** | APIM 서비스에 **인바운드 Private Endpoint** | classic internal-VNet 모드의 VIP는 managed Data Proxy resolver 경로가 못 풀 수 있음 |
| **Backend DNS zone** | `privatelink.azure-api.net` (Azure 관리 존) | custom private-only FQDN은 *별도* 존에 있어 resolver 경로에 명시적으로 link되어야 함 |
| **Foundry connection category** | `ApiManagement` | 일반 `ModelGateway`/custom 연결은 호스트네임이 Data Proxy에 제시되는 방식을 바꿀 수 있음 |
| **Agent subnet delegation** | `Microsoft.App/environments`로 위임 | 플랫폼이 managed 호스트를 기대 경로에 배치하려면 필요 |
| **Private DNS zone link** | backend 존이 **agent 경로 resolver/VNet에 link됨** | 존이 맞아도 link 안 되면 실패 — **BYO custom-FQDN에서 가장 흔한 끊김** |

**공식 출처** (Check 4 baseline):

- [foundry-samples — Bicep 인프라 템플릿 (index)](https://github.com/microsoft-foundry/foundry-samples/tree/main/infrastructure/infrastructure-setup-bicep)
- [Network-secured Standard Agent — Bicep `15-private-network-standard-agent-setup`](https://github.com/microsoft-foundry/foundry-samples/tree/main/infrastructure/infrastructure-setup-bicep/15-private-network-standard-agent-setup)
- [BYO VNet Standard Agent — Terraform `15b-private-network-standard-agent-setup-byovnet`](https://github.com/microsoft-foundry/foundry-samples/tree/main/infrastructure/infrastructure-setup-terraform/15b-private-network-standard-agent-setup-byovnet)
- [Connect to API Management using a private endpoint (`privatelink.azure-api.net`)](https://learn.microsoft.com/en-us/azure/api-management/api-management-using-with-private-endpoints)

전체 출처와 검증 노트는 [`docs/REFERENCES.md`](docs/REFERENCES.md) 참고.

## 📊 출력 예시 (Sample output)

<p align="center">
  <img src="examples/sample_report.png" alt="Foundry Agent Network Diagnostic 전체 HTML 대시보드" width="760">
</p>

실행할 때마다 자체 완결 `report.html`(위 [샘플](examples/sample_report.html))과 스키마 `2.0`
`report.json`을 생성하거나, `--json`으로 마스킹된 순수 JSON을 stdout에 출력합니다.

- 상단의 **root-cause 판정 배너** (`--redact` 사용 시 `REDACTED` 배지 표시),
- raw 근거가 담긴 8개의 **색깔 카드** (녹 PASS / 노 WARN / 적 FAIL / 회 SKIPPED),
- **Check 4 토폴로지 표**,
- 하단의 **복붙용 support-case 블록**.

## 🔒 안전성 및 보안 (Safety & Security)

> **이 도구는 엄격한 읽기 전용이며 Azure 리소스를 일절 변경하지 않습니다.**
> 이미 접근 권한이 있는 구성과 로그만 읽습니다. 어떤 리소스도 생성·수정·삭제하지 않습니다.

- **강제 읽기 전용 명령 허용 목록 (`ReadOnlyViolationError`):** `src/checks/common.py`는
  `az`, `dig`, `nslookup`만 허용하며, `az`도 읽기 동사(`show`, `list`, `query`, 유효 라우트/NSG 조회)로
  제한합니다. 변경 동사(`create`, `update`, `delete`, `set`, `rest`, `deploy`, `exec`, `run-command` 등)나
  미허용 바이너리는 즉시 차단합니다.
- **KQL · CLI 인젝션 방어 (`InputValidationError`):** 엄격한 RFC 1123 호스트네임 검증, `-`로 시작하는
  CLI 옵션 인젝션 차단, ARM 리소스 ID · 워크스페이스 ID 검증, KQL 리터럴 새니타이즈(`sanitize_kql_literal`)를
  적용합니다.
- **자동 프라이버시 마스킹 (`src/redaction.py`):** 자격 증명(Bearer 토큰, JWT, SAS 서명, API 키,
  비밀번호, URL 내장 인증 정보), 구독 ID(`sub-****xxxx`), 테넌트 ID(`tenant-****xxxx`)는 `--no-redact`를
  지정해도 **항상** 가립니다. `--redact`가 켜지면(`--json` 기본값, MCP 서버 필수) RFC 1918/ULA 프라이빗 IP,
  `privatelink.*`/내부 호스트네임, ARM 리소스 이름까지 리포트 전체와 `support_block`에서 자동 마스킹합니다.
- **안전한 기본값:** `config.json`과 `.env*.local`은 `.gitignore` 처리되어 저장소에 커밋되지 않습니다.

## 💡 예시 시나리오 (Example scenario)

규제 산업의 한 조직이 BYO VNet에서 Standard Agent를 운영하며, **classic internal-mode APIM**을
**custom private-only FQDN**(`llm.<your-apim>.<your-domain>`) 뒤에 두고 있습니다. agent subnet의 VM은 그
FQDN을 resolve하고 443으로 APIM에 도달하는데도, agent 호출은 `Name or service not known`으로 실패합니다.
이 도구를 실행하면: Check 1–2 **PASS**(VM·backend 정상), Check 4 **WARN**(Template 16 대비 4개 dimension
상이), Check 5–6 **FAIL**(재현 시각에 DNS 질의·APIM request 없음)이 나오고, Private MCP 공인 IP 누수나
UDR/방화벽 이그레스 누락이 있으면 Check 7–8이 함께 포착합니다. 판정: 문제는 **backend 도달 전,
resolution 단계** — 방향은 *플랫폼 경로*, "확인 필요"로 표기.

## ❓ FAQ / 문제 해결

- **무엇을 설치해야 하나요?** 아무것도 없습니다. 8개 체크 진단 엔진과 stdio MCP 서버
  (`python3 -m src.mcp_server`) 모두 Python 3.10+ 표준 라이브러리만 씁니다. `requirements.txt`에는
  SDK A/B 헬퍼용 *선택* 패키지만 적혀 있습니다.
- **`az` 호출이 권한 오류를 냅니다.** 해당 체크는 manual-input fallback과 함께 **SKIPPED**가 됩니다 —
  도구는 크래시하지 않습니다. 가능하면 더 넓은 읽기 권한으로 다시 실행하세요.
- **Check 5/6이 SKIPPED입니다.** Log Analytics workspace를 제공하지 않아 manual 모드로 동작한 것입니다.
  각 체크가 출력하는 질문에 답하거나, `config.json`에 `dns_resolver_log` / `apim_gateway_log`를 추가하세요.
- **Check 7/8이 SKIPPED입니다.** `config.json`의 `private_mcp`와 `egress` 블록은 선택 항목입니다.
  Private MCP나 아웃바운드 이그레스를 점검하려면 `config.sample.json`을 참고해 값을 채우거나
  `--checks 7,8`로 실행하세요.
- **오프라인/폐쇄망에서 실행 가능한가요?** 네. `report.html`은 외부 의존성 없는 단일 파일이며,
  `--mock`과 `--mock --json`은 Azure·네트워크 없이 동작합니다.
- **리포트를 외부에 공유하거나 AI 에이전트에 넘겨도 안전한가요?** 네. `--redact`가(`--json` 기본값,
  MCP 서버 필수) 프라이빗 IP·Private Endpoint·ARM 이름을 자동 마스킹하며, 자격 증명과 구독/테넌트 ID는
  언제나 가려집니다.

## 📚 참고 자료 (References)

- [`SKILL.md`](SKILL.md) — AI 코딩 에이전트 스킬 플레이북 (Claude Code, Codex CLI, Copilot CLI).
- [브라우저 튜토리얼](https://hyeonsangjeon.github.io/foundry-agent-network-diagnostic/tutorial.html)
  ([`docs/tutorial.html`](docs/tutorial.html)) — 5분 따라하기 영상 및 빠른 링크.
- [`docs/QUICKSTART.ko.md`](docs/QUICKSTART.ko.md) — 처음 사용하는 분을 위한 단계별 로컬 실행 가이드.
- [`docs/USAGE.ko.md`](docs/USAGE.ko.md) — 전체 CLI 플래그, 스키마 `2.0`, Check 7–8 설정, MCP 안내.
- [`docs/REFERENCES.md`](docs/REFERENCES.md) — **Template 16** baseline을 정의하는 공식 Microsoft Learn
  문서 및 foundry-samples의 network-secured Standard Agent(private-APIM) 템플릿.
- [`docs/PLATFORM_PATTERN.md`](docs/PLATFORM_PATTERN.md) — Foundry Agent 경로 모델과 internal-mode +
  custom FQDN이 왜 다른지에 대한 해설.
- [`docs/SUPPORT_CASE_GUIDE.md`](docs/SUPPORT_CASE_GUIDE.md) — Microsoft support case에 포함할 항목.
- [`docs/DEPLOYMENT.ko.md`](docs/DEPLOYMENT.ko.md) — 두 가지 진단 방법 + 재현 랩 배포 자동화.

## 📝 변경 이력 (Changelog)

[`CHANGELOG.md`](CHANGELOG.md) 참조. 현재 릴리스: **v1.2.0**.

## 👤 작성자 (Author)

**Hyeonsang Jeon** · Microsoft Global Black Belt AI Apps

---

**[English](README.md) | 한국어** · [MIT](LICENSE) 라이선스.
