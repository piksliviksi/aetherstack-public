# AetherStack Projects for Claude Desktop

Plain Auto uses the first eligible model in your priority order. To request team synthesis, call `run_preset` with `preset: "auto"` and `team: true`. Named presets such as Bugfixing run their configured workflow.

Ask Claude to “Use AetherStack's coding preset to write a Python function and tests.” Claude can discover available presets with `list_presets` and send the task to the local Hub with `run_preset`. The result includes the answer, completion status, participating models, and any reported gaps. The same connector supports shared projects, invitations, and cited Ground Truth answers.

Coding and Bugfixing on a Hub with workflow learning use failed assignments, denied tools, missing evidence and rejected model outputs to adjust later, similar plans. The `workflow_feedback` result shows the planned scope, worker assignments, observed signals and the earlier run IDs that affected planning. This works without selecting a Git repository. The optional repository setting also supplies local commits and Ground Truth passages. Turning off Hub memory disables lesson storage and recall.

### Claude Desktop plugin upload (Cowork)

Start the local Hub and make sure Node.js 20 or later is available. In **Customize → Plugins**, upload the [ready-to-install plugin ZIP](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.3.356/AetherStack-plugin.zip) directly. Open a Cowork session and ask Claude to list your AetherStack projects. The plugin connects to port 8766 by default and reads `AETHER_DESKTOP_HUB_PORT` and `AETHER_DESKTOP_HUB_TOKEN` from its environment if configured.

### Installing the stack with Claude Desktop alone

Extract the complete AetherStack Desktop Setup ZIP. On Windows, double-click **Install AetherStack.cmd**. On macOS or Linux, run **Install AetherStack.command**. The launcher checks for a local Hub, stages the bundled runtime when needed, and opens Onboarding and the Desktop connector. The first startup needs Docker with Compose v2 and network access to obtain container images.

### Claude Desktop chat extension

For repository-aware preset runs, configure **Project repository** in the desktop extension, or set `AETHER_SCOPE_REPO` in the local plugin host environment. Git and Python 3.9+ are required for this mode. Optionally select a Ground Truth project or Markdown directory. Each preset call then reads relevant commits, changes and local lessons, sends the bounded evidence to the Hub under restricted classification, and returns a session and turn ID. The Claude client receives the answer and retrieved source excerpts. Reuse the session ID on follow-up calls. The local scope tool's `--show-session ID` displays the original prompts, answers, and document snapshots. The local trace database contains the prompt and answer in readable form under the current user's AetherStack data directory.

1. Start AetherStack and check that its Hub is reachable at `http://127.0.0.1:8766`.
2. In Claude Desktop, open **Settings → Desktop app → Extensions → Manage → Advanced settings → Install Extension** and select the `.mcpb` bundle.
3. Keep the port at **8766** unless your local Hub uses another one. Enter your own Hub access token only if your Hub requires authentication.
4. In a new Claude conversation, enable **AetherStack Projects** in the connector menu and ask it to list your AetherStack projects.

Claude can receive the shared records you select and the results of its tool calls. Use the Hub directly for information that needs to stay outside Claude. A Ground Truth answer can take a few minutes. The connector relays the Hub's completion status and citations.

If the connector cannot reach the Hub, check the Hub port and whether AetherStack is running. An access error from an authenticated Hub may mean your token expired. For official desktop installation instructions, see the [Claude Help Center](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop).

## Collecting results and reusing verified fixes

To collect an existing run, give Claude the run ID and ask it to call `get_preset_result`. A run submitted through the AetherStack CLI can be collected through the same Hub and account after reconnecting Claude. The Hub keeps terminal results for 24 hours.

For Coding and Bugfixing, the lead can assign individual Ground Truth passages to each worker. The result records each assigned source reference and digest. To make a verified fix available to future plans, run the scope helper with `--check-regression path/test_file.py::test_case` before and after the fix. For an existing documented rule, add `--fact-source docs/rules.md:12` on the passing check. Both checks use the same local repository, project, store and unchanged test.

## Build from source

From the repository root, stage `manifest.json`, `server.cjs`, and this README from `integrations/claude-desktop` alongside `scripts/scope-adjust.py` and the repository's `LICENSE` in an empty bundle directory. Run `npx --yes @anthropic-ai/mcpb@2.1.2 pack <bundle-directory> dist/aetherstack-projects.mcpb`. For a Cowork ZIP, use the same files with `.claude-plugin/plugin.json` at its archive path. The connector uses Node.js built-ins. Scoped coding also uses Python's standard library and local Git.

By default, `run_preset` returns the answer or, after ten seconds, a Running receipt. Follow its `next_call` on the same connector until the result is terminal. This works even when Cowork lists only the original tools. Clients can request an earlier receipt with `wait_mode: "resumable"`, poll by ID with `get_preset_result`, or explicitly select `wait_mode: "blocking"`. Polling reuses the original Hub run. For an explicitly single-model task, use the Direct preset or choose a model with LLM.
