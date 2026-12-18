# AetherStack Help

## Output-token limits in 0.4.2

In an authenticated Team Server, open **Admin → Usage limits**. Select a user or project, enter the ID and tenant, set **Output tokens per run**, then save. Use `*` for all users or projects of that kind. Saving replaces the rule, so include any time and concurrency limits to retain.

For a single preset request on Desktop or Team Server, include a positive integer in the request body. For example, send this JSON to `POST /api/services/ground-truth/run` on a Hub with the required local models configured.

```json
{
  "goal": "Summarize this observation in one sentence. The sensor recorded 18 degrees at noon.",
  "output_tokens_per_run": 8000
}
```

The smallest applicable limit wins. With a 12000-token project limit, this example uses 8000. Without an applicable limit, existing behavior continues.

The Hub reserves tokens before each attempt. Parallel calls share the allowance. Failed or unmetered attempts retain their reservations. The result reports the ceiling and charged amount in `output_token_budget`. A length stop, an exhausted allowance or a host CLI that cannot enforce a limit makes the run **Incomplete**. Choose a provider that honors output limits. Input tokens, background processing, daily quotas and monetary costs are outside this control.

## Get started

1. Install and start [Docker Desktop or Docker Engine](https://docs.docker.com/get-started/get-docker/) with Docker Compose.
2. Install [AetherStack for VS Code](https://marketplace.visualstudio.com/items?itemName=AetherStack.aetherstack).
3. In VS Code, open the Command Palette and run **AetherStack: Start All Services**. The extension sets up its bundled runtime on the first start.
4. Open [Onboarding](http://127.0.0.1:8766/onboarding) and click **Scan this computer**. Components and Model status show the detailed results.
5. Open [Setup](http://127.0.0.1:8766/) to review the current configuration, edit a preset, or run a preset example.

## Start with Claude Desktop

Download the [standalone setup bundle](https://github.com/piksliviksi/aetherstack-public/releases/download/v0.4.1/AetherStack-Desktop-Setup.zip), extract it, and run **Install AetherStack.cmd** on Windows or **Install AetherStack.command** on macOS and Linux. If your Hub is already running, install the connector from [the release](https://github.com/piksliviksi/aetherstack-public/releases/tag/v0.3.356).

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
