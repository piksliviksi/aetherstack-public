# Kratt Free AI-Slop CLI (`kratt-slop`)

Deterministic, 100% offline, zero-dependency AST detector for AI-generated security slop, silent compliance bypasses, and broken code integrity.

- **Pure Python 3.10+ standard library** — single file, zero third-party packages, zero telemetry
- **17 high-signal rules (`SLOP-001`..`SLOP-017`)** — catches rubber-stamped security checks, silent exception swallowing, disabled TLS/JWT verification, wildcard Cosign/CORS/IAM policies, ignored security inputs, undeclared imports, and unjustified suppressions
- **Four surfaces in one binary:** CLI, built-in stdio MCP server (`--mcp`), SARIF 2.1.0 (`--sarif`), and drop-in Agent Skills (`SKILL.md`, Claude Code plugin, OpenClaw)

---

## Install (one line)

```sh
curl -fsSL https://raw.githubusercontent.com/piksliviksi/aetherstack-public/main/kratt-slop-cli/install.sh | sh
```

Installs `kratt-slop` into `~/.local/bin/kratt-slop` (override with `KRATT_INSTALL_DIR=/usr/local/bin`). Requires Python 3.10+.

---

## How it works

`kratt-slop` parses Python source files into an Abstract Syntax Tree (`ast`) and scans JSON, shell, YAML, JS/TS, and Go files offline. It never executes target code and makes zero network requests.

- **Reason-required suppression ledger:** `# kratt-ignore SLOP-011 reason: <why>` is recorded in the audit ledger; bare or unjustified ignores trigger `SLOP-017`.
- **Fail-closed:** Any unreadable file or Python syntax error exits `2` (`INCOMPLETE`) rather than silently passing.
- **Snapshot → Prove receipts:** `--snapshot` + `--prove` emits `FIXED` only if the finding is genuinely gone — returning `HOLD` if it was suppressed or the function/file was deleted.

### Rules

| Rule | Severity | What it catches |
|---|---|---|
| `SLOP-001` | critical | Security/validation function unconditionally returns `PASS`/`True` |
| `SLOP-002` | critical | Rubber-stamped unconditional `PASS` branch inside evaluator/check dispatch |
| `SLOP-003` | critical | Wildcard Cosign OIDC verification (`.*` / `*`) accepting any signer |
| `SLOP-004` | high | Wildcard CORS origin (`*`) combined with `allow_credentials=True` |
| `SLOP-005` | high | Wildcard IAM/policy `Effect=Allow`, `Action=*`, `Resource=*` |
| `SLOP-006` | high | TLS certificate verification disabled (`verify=False`, `curl -k`, etc.) |
| `SLOP-007` | critical | JWT signature verification disabled (`verify_signature=False`) |
| `SLOP-008` | high | Bare silent `except: pass` swallowing errors and security failures |
| `SLOP-009` | critical | Production code reading test/bypass env vars (`PYTEST_CURRENT_TEST`, `SKIP_AUTH`, etc.) |
| `SLOP-010` | critical | Trust-anchor or auth/licensing endpoint overridden via env var |
| `SLOP-011` | high | `subprocess` invoked with `shell=True` |
| `SLOP-012` | critical | Failure reported as success (`except` returning `PASS`/`True`/`ok`) |
| `SLOP-013` | critical | Security function (`verify_*`, `authenticate_*`) never reads its token/signature parameter |
| `SLOP-014` | high | `return` inside `finally` silently swallowing exceptions |
| `SLOP-015` | critical | Placeholder security gate (`pass`, `...`, `NotImplementedError`, log-only return) |
| `SLOP-016` | medium | Undeclared third-party import missing from stdlib, local modules, and repo manifests |
| `SLOP-017` | high | Inline `kratt-ignore` missing a specific rule ID or mandatory `reason: <text>` |

---

## Usage

### 1. CLI

```sh
# Scan a repository (fails on high/critical)
kratt-slop . --fail-on high

# Strict JSON output (includes medium undeclared imports)
kratt-slop . --fail-on medium --json

# Soft CI mode (report without failing build)
kratt-slop . --ci-mode soft

# Baseline existing findings
kratt-slop . --write-baseline .kratt-baseline.json
kratt-slop . --baseline .kratt-baseline.json

# Snapshot -> Prove receipt (FIXED vs HOLD)
kratt-slop . --snapshot before.json
# ... fix findings ...
kratt-slop . --prove before.json
```

**Exit codes:**
- `0` — Clean (no blocking findings)
- `1` — Blocking findings found (or `HOLD` in `--prove`)
- `2` — Incomplete scan (syntax error, unreadable file, or missing path)

### 2. Built-in MCP Server (`--mcp`)

Run the exact same binary as a stdio JSON-RPC 2.0 MCP server exposing `kratt_check_slop`:

**Claude Code:**
```sh
claude mcp add kratt-slop -- kratt-slop --mcp
```

**VS Code (`.vscode/mcp.json`) / Cursor (`.cursor/mcp.json`) / Grok:**
```json
{
  "mcpServers": {
    "kratt-slop": {
      "command": "kratt-slop",
      "args": ["--mcp"]
    }
  }
}
```

### 3. SARIF 2.1.0 (`--sarif`)

Render inline squiggles in **VS Code** (SARIF Viewer) or PR annotations in **GitHub Code Scanning**:

```sh
kratt-slop . --sarif > kratt-slop.sarif
```

### 4. Agent Skills

Drop-in skill files are included in this folder:
- Generic (Claude Code / Cursor / Grok): [`SKILL.md`](./SKILL.md)
- Claude Code plugin: [`.claude-plugin/manifest.json`](./.claude-plugin/manifest.json) + [`skills/kratt-slop/SKILL.md`](./skills/kratt-slop/SKILL.md)
- OpenClaw: [`openclaw/kratt-slop/SKILL.md`](./openclaw/kratt-slop/SKILL.md)

---

Need Cosign-signed **Pan-EU (CRA / NIS2 / DORA)**, **Estonian E-ITS 2026**, or **German BSI TR-03183-2 v2.1.0** audit evidence packs? Visit **[thekratt.com](https://thekratt.com)**.
