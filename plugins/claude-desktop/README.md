# AetherStack Projects for Claude Desktop

This desktop extension connects Claude to the AetherStack Hub on the same computer. It exposes the Hub's project and Ground Truth tools, including project listings, shared records, and cited answers from the configured Ground Truth model team. The Hub controls project permissions and invitation confirmations.

### Claude Desktop plugin upload (Cowork)

Start the local Hub and make sure Node.js 20 or later is available. In **Customize → Plugins**, upload the [ready-to-install plugin ZIP](https://github.com/piksliviksi/aetherstack-public/releases/download/claude-desktop-v0.3.353/aetherstack-projects-plugin-0.3.353.zip) directly. Open a Cowork session and ask Claude to list your AetherStack projects. The plugin connects to port 8766 by default and reads `AETHER_DESKTOP_HUB_PORT` and `AETHER_DESKTOP_HUB_TOKEN` from its environment if configured.

### Claude Desktop chat extension

1. Start AetherStack and check that its Hub is reachable at `http://127.0.0.1:8766`.
2. In Claude Desktop, open **Settings → Desktop app → Extensions → Manage → Advanced settings → Install Extension** and select the `.mcpb` bundle.
3. Keep the port at **8766** unless your local Hub uses another one. Enter your own Hub access token only if your Hub requires authentication.
4. In a new Claude conversation, enable **AetherStack Projects** in the connector menu and ask it to list your AetherStack projects.

Claude can receive the shared records you select and the results of its tool calls. Use the Hub directly for information that needs to stay outside Claude. A Ground Truth answer can take a few minutes. The connector relays the Hub's completion status and citations.

If the connector cannot reach the Hub, check the Hub port and whether AetherStack is running. An access error from an authenticated Hub may mean your token expired. For official desktop installation instructions, see the [Claude Help Center](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop).

## Build from source

From the repository root, stage `manifest.json`, `server.cjs`, and this README from `integrations/claude-desktop` alongside the repository's `LICENSE` in an empty bundle directory. Run `npx --yes @anthropic-ai/mcpb@2.1.2 pack <bundle-directory> dist/aetherstack-projects.mcpb`. The connector uses Node.js built-ins.
