# Kratt Free Synthetic Code CLI (`kratt-synthetic`)

Deterministic, 100% offline, zero-dependency AST detector for synthetic code security defects, silent compliance bypasses, and broken code integrity.

- **Pure Python 3.10+ standard library** — single file, zero third-party packages, zero telemetry
- **17 high-signal rules (`SYNTH-001`..`SYNTH-017`)** — catches rubber-stamped security checks, silent exception swallowing, disabled TLS/JWT verification, wildcard Cosign/CORS/IAM policies, ignored security inputs, undeclared imports, and unjustified suppressions
- **Four surfaces in one binary:** CLI, built-in stdio MCP server (`--mcp`), SARIF 2.1.0 (`--sarif`), and drop-in Agent Skills (`SKILL.md`, Claude Code plugin, OpenClaw)

---

## Install (one line)

```sh
curl -fsSL https://raw.githubusercontent.com/piksliviksi/aetherstack-public/main/kratt-synthetic-cli/install.sh | sh
```

Installs `kratt-synthetic` into `~/.local/bin/kratt-synthetic` (override with `KRATT_INSTALL_DIR=/usr/local/bin`). Requires Python 3.10+.

---

## How it works

`kratt-synthetic` parses Python source files into an Abstract Syntax Tree (`ast`) and scans JSON, shell, YAML, JS/TS, and Go files offline. It never executes target code and makes zero network requests.

- **Reason-required suppression ledger:** `# kratt-ignore SYNTH-011 reason: <why>` is recorded in the audit ledger; bare or unjustified ignores trigger `SYNTH-017`.
- **Fail-closed:** Any unreadable file or Python syntax error exits `2` (`INCOMPLETE`) rather than silently passing.
- **Snapshot → Prove receipts:** `--snapshot` + `--prove` emits `FIXED` only if the finding is genuinely gone — returning `HOLD` if it was suppressed or the function/file was deleted.

### Rules

| Rule | Severity | What it catches |
|---|---|---|
| `SYNTH-001` | critical | Security/validation function unconditionally returns `PASS`/`True` |
| `SYNTH-002` | critical | Rubber-stamped unconditional `PASS` branch inside evaluator/check dispatch |
| `SYNTH-003` | critical | Wildcard Cosign OIDC verification (`.*` / `*`) accepting any signer |
| `SYNTH-004` | high | Wildcard CORS origin (`*`) combined with `allow_credentials=True` |
| `SYNTH-005` | high | Wildcard IAM/policy `Effect=Allow`, `Action=*`, `Resource=*` |
| `SYNTH-006` | high | TLS certificate verification disabled (`verify=False`, `curl -k`, etc.) |
| `SYNTH-007` | critical | JWT signature verification disabled (`verify_signature=False`) |
| `SYNTH-008` | high | Bare silent `except: pass` swallowing errors and security failures |
| `SYNTH-009` | critical | Production code reading test/bypass env vars (`PYTEST_CURRENT_TEST`, `SKIP_AUTH`, etc.) |
| `SYNTH-010` | critical | Trust-anchor or auth/licensing endpoint overridden via env var |
| `SYNTH-011` | high | `subprocess` invoked with `shell=True` |
| `SYNTH-012` | critical | Failure reported as success (`except` returning `PASS`/`True`/`ok`) |
| `SYNTH-013` | critical | Security function (`verify_*`, `authenticate_*`) never reads its token/signature parameter |
| `SYNTH-014` | high | `return` inside `finally` silently swallowing exceptions |
| `SYNTH-015` | critical | Placeholder security gate (`pass`, `...`, `NotImplementedError`, log-only return) |
| `SYNTH-016` | medium | Undeclared third-party import missing from stdlib, local modules, and repo manifests |
| `SYNTH-017` | high | Inline `kratt-ignore` missing a specific rule ID or mandatory `reason: <text>` |

---

## Usage

### 1. CLI

```sh
# Scan a repository (fails on high/critical)
kratt-synthetic . --fail-on high

# Strict JSON output (includes medium undeclared imports)
kratt-synthetic . --fail-on medium --json

# Soft CI mode (report without failing build)
kratt-synthetic . --ci-mode soft

# Baseline existing findings
kratt-synthetic . --write-baseline .kratt-baseline.json
kratt-synthetic . --baseline .kratt-baseline.json

# Snapshot -> Prove receipt (FIXED vs HOLD)
kratt-synthetic . --snapshot before.json
# ... fix findings ...
kratt-synthetic . --prove before.json
```

**Exit codes:**
- `0` — Clean (no blocking findings)
- `1` — Blocking findings found (or `HOLD` in `--prove`)
- `2` — Incomplete scan (syntax error, unreadable file, or missing path)

### 2. Built-in MCP Server (`--mcp`)

Run the exact same binary as a stdio JSON-RPC 2.0 MCP server exposing `kratt_check_synthetic`:

**Claude Code:**
```sh
claude mcp add kratt-synthetic -- kratt-synthetic --mcp
```

**VS Code (`.vscode/mcp.json`) / Cursor (`.cursor/mcp.json`) / Grok:**
```json
{
  "mcpServers": {
    "kratt-synthetic": {
      "command": "kratt-synthetic",
      "args": ["--mcp"]
    }
  }
}
```

### 3. SARIF 2.1.0 (`--sarif`)

Render inline squiggles in **VS Code** (SARIF Viewer) or PR annotations in **GitHub Code Scanning**:

```sh
kratt-synthetic . --sarif > kratt-synthetic.sarif
```

### 4. Agent Skills

Drop-in skill files are included in this folder:
- Generic (Claude Code / Cursor / Grok): [`SKILL.md`](./SKILL.md)
- Claude Code plugin: [`.claude-plugin/manifest.json`](./.claude-plugin/manifest.json) + [`skills/kratt-synthetic/SKILL.md`](./skills/kratt-synthetic/SKILL.md)
- OpenClaw: [`openclaw/kratt-synthetic/SKILL.md`](./openclaw/kratt-synthetic/SKILL.md)

---

Need Cosign-signed **Pan-EU (CRA / NIS2 / DORA)**, **Estonian E-ITS 2026**, or **German BSI TR-03183-2 v2.1.0** audit evidence packs? Visit **[thekratt.com](https://thekratt.com)**.
