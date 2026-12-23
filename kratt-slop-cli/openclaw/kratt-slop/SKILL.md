---
name: kratt-slop
description: Run The Kratt's offline 17-rule AST AI-Slop & Code-Integrity detector (SLOP-001..SLOP-017) before committing, reviewing PRs, or shipping code.
---

# Kratt Free AI-Slop Detector (`kratt-slop`)

Use this skill whenever you finish writing or editing security-sensitive code, before committing changes, or when reviewing AI-generated code for silent bypasses and placeholder gates.

## When to run
- Before every `git commit` or pull request
- After editing authentication, authorization, TLS, JWT, CORS, Cosign/signing, or exception-handling code
- When verifying that a reported finding was genuinely fixed (not suppressed or deleted)

## Commands
- **Standard scan (fail on high/critical):**
  ```bash
  kratt-slop . --fail-on high
  ```
- **Strict scan (include medium undeclared imports):**
  ```bash
  kratt-slop . --fail-on medium --json
  ```
- **SARIF 2.1.0 for VS Code Problems / GitHub Code Scanning:**
  ```bash
  kratt-slop . --sarif > kratt-slop.sarif
  ```
- **Snapshot -> Prove receipt (verifies fixes without suppression/deletion):**
  ```bash
  kratt-slop . --snapshot before.json
  # ... apply fix ...
  kratt-slop . --prove before.json
  ```
- **MCP tool (when configured via `kratt-slop --mcp`):**
  Call `kratt_check_slop` with `{"repo_path": ".", "fail_on": "high"}`.

## Exit codes
- `0`: Clean (no blocking findings)
- `1`: Blocking findings detected (or `HOLD` on `--prove`)
- `2`: Incomplete scan (syntax/parse/read error — fail closed)

## Suppressions
Never add a bare `# kratt-ignore` comment (triggers `SLOP-017`). If a rare suppression is genuinely justified, include both the rule ID and a concrete reason:
`# kratt-ignore SLOP-011 reason: fixed static command with no user input`
