# AetherStack

Run local models and authenticated AI providers through one Hub. Choose one model for Auto or a team preset for a synthesized answer.

## What is new in 0.4.3

Backup, privacy and session-memory writes now fail closed when they cannot be persisted, instead of returning success after the write was dropped. A corrupt backup configuration is rejected rather than replaced with defaults. The Synthetic Code integrity scan reports zero findings.

Source tests, artifact identity and package verifiers passed. Live Hub activation and a synthesized multi-model answer on an installed 0.4.3 runtime were not exercised.

## What is new in 0.4.2

A preset can share an output-token limit across the lead, parallel workers, retries, review and synthesis. Team Server administrators can set a limit per user or project. A request can lower the allowance. See [setting output-token limits](help/README.md#output-token-limits-in-042).

A run that runs out of tokens or requires a host CLI that cannot enforce the limit returns **Incomplete**. Check the terminal result before relying on an answer. The cap applies to generated tokens. Prompt tokens and monetary spend are separate.

All eight CI jobs passed. End-to-end verification of all 17 presets in the installed CLI and Claude Desktop remains incomplete.

## What is new in 0.4.1

- Code Map: a read-only index of C++ code for model workers. Look up a folder map, a symbol with its calls, or exact lines; every answer names the file revision it came from and says whether a name was found, is absent, or lies outside the indexed folder. Available to the agent loop, the Hub MCP server, the HTTP API and the terminal (`aetherstack code`).
- Since 0.4.0: an agent loop with workspace tools, skills and gates; Planning stops to ask you its open questions; only critical and high review findings block an answer and the rest are listed as caveats; the Hub shows whether each model is working, quiet or lost.

## Install

- **VS Code** — [Install from Marketplace](https://marketplace.visualstudio.com/items?itemName=AetherStack.aetherstack) or [download the VSIX](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.4.3/aetherstack-0.4.3.vsix).
- **Claude Desktop first install** — [Download setup](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.4.3/AetherStack-Desktop-Setup.zip), extract the archive and run the installer for your platform.
- **Claude Desktop with a running Hub** — [Install the MCP connector](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.4.3/AetherStack.mcpb). For Cowork, [upload the plugin ZIP](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.4.3/AetherStack-plugin.zip).

Open [Onboarding](http://127.0.0.1:8766/onboarding) to scan your computer. Use [Setup](http://127.0.0.1:8766/) to select models, generate a library and inspect session decisions.

[Setup help](https://github.com/piksliviksi/aetherstack-public/tree/main/help) · [Release files and checksums](https://github.com/piksliviksi/aetherstack-public/releases/latest) · [Report an issue](https://github.com/piksliviksi/aetherstack-public/issues)
