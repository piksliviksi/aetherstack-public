---
name: kratt-synthetic
description: Run The Kratt's offline 17-rule AST Synthetic Code & Code-Integrity detector (SYNTH-001..SYNTH-017) before committing, reviewing PRs, or shipping code.
---

# Kratt Free Synthetic Code Detector (`kratt-synthetic`)

Use this skill whenever you finish writing or editing security-sensitive code, before committing changes, or when reviewing AI-generated code for silent bypasses and placeholder gates.

## When to run
- Before every `git commit` or pull request
- After editing authentication, authorization, TLS, JWT, CORS, Cosign/signing, or exception-handling code
- When verifying that a reported finding was genuinely fixed (not suppressed or deleted)

## Commands
- **Standard scan (fail on high/critical):**
  ```bash
  kratt-synthetic . --fail-on high
  ```
- **Strict scan (include medium undeclared imports):**
  ```bash
  kratt-synthetic . --fail-on medium --json
  ```
- **SARIF 2.1.0 for VS Code Problems / GitHub Code Scanning:**
  ```bash
  kratt-synthetic . --sarif > kratt-synthetic.sarif
  ```
- **Snapshot -> Prove receipt (verifies fixes without suppression/deletion):**
  ```bash
  kratt-synthetic . --snapshot before.json
  # ... apply fix ...
  kratt-synthetic . --prove before.json
  ```
- **MCP tool (when configured via `kratt-synthetic --mcp`):**
  Call `kratt_check_synthetic` with `{"repo_path": ".", "fail_on": "high"}`.

## Exit codes
- `0`: Clean (no blocking findings)
- `1`: Blocking findings detected (or `HOLD` on `--prove`)
- `2`: Incomplete scan (syntax/parse/read error — fail closed)

## Suppressions
Never add a bare `# kratt-ignore` comment (triggers `SYNTH-017`). If a rare suppression is genuinely justified, include both the rule ID and a concrete reason:
`# kratt-ignore SYNTH-011 reason: fixed static command with no user input`
