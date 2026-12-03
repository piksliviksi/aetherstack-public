# AetherStack Help

## Get started

1. Install and start [Docker Desktop or Docker Engine](https://docs.docker.com/get-started/get-docker/) with Docker Compose.
2. Install [AetherStack for VS Code](https://marketplace.visualstudio.com/items?itemName=AetherStack.aetherstack).
3. In VS Code, open the Command Palette and run **AetherStack: Start All Services**. The extension sets up its bundled runtime on the first start.
4. Open [Onboarding](http://127.0.0.1:8766/onboarding) and click **Scan this computer**. Components and Model status show the detailed results.
5. Open [Setup](http://127.0.0.1:8766/) to review the current configuration, edit a preset, or run a preset example.

## Start with Claude Desktop

Download the [standalone setup bundle](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.3.356/AetherStack-Desktop-Setup.zip), extract it, and run **Install AetherStack.cmd** on Windows or **Install AetherStack.command** on macOS and Linux. If your Hub is already running, install the connector from [the release](https://github.com/piksliviksi/aetherstack-public/releases/tag/v0.3.356).

## Choose how to answer

- **Auto** uses one available model through your configured priority order.
- **Team synthesis** or `/team` uses multiple models. Specialist presets have their own roles and model order.
- **Evidence review** checks project evidence. To create a Ground Truth library, open **Setup ? Ground Truth library**, choose a folder, model and destination, then review and publish the document maps.

## Troubleshoot

- **Docker or Compose needs attention**. Check that the engine is running with `docker version` and that `docker compose version` succeeds. Start AetherStack again from VS Code.
- **A model needs sign-in**. Use **Connect accounts** in Onboarding or sign in with the provider's CLI, then scan again.
- **Host checks are unavailable**. Open the AetherStack extension in VS Code. After an extension update, reload the window when VS Code prompts you.
- **A team answer is incomplete**. Open the run details to see which model, review, or synthesis stage needs attention.

For Ground Truth library settings and GDPR controls, use [Setup](http://127.0.0.1:8766/). For more detail, open the [Help page in your running Hub](http://127.0.0.1:8766/help/).

## Claude Desktop

Download the `.mcpb` bundle from [Releases](https://github.com/piksliviksi/aetherstack-public/releases) and follow the [connector guide](../plugins/claude-desktop/README.md).
