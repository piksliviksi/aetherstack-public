"use strict";

const { createInterface } = require("node:readline");

const protocol = "2025-06-18";
const maxBytes = 256 * 1024;
const port = process.env.AETHER_DESKTOP_HUB_PORT || "8766";
const token = (process.env.AETHER_DESKTOP_HUB_TOKEN || "").trim();
const requests = new Map();
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const presetId = { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9_-]*$" };
const presetTools = [
  { name: "list_presets", description: "List the local AetherStack Hub's current presets, IDs and readiness.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false } },
  { name: "run_preset", description: "Send the user's task to an AetherStack preset. For a coding task use coding. Return the Hub answer and report its status and reasons, including Incomplete.",
    inputSchema: { type: "object", required: ["preset", "goal"], additionalProperties: false,
      properties: { preset: presetId, goal: { type: "string", minLength: 1 }, model: { type: "string", description: "Model ID for the explicit llm preset only." } } } },
];

function projectPresetRun(run, requested) {
  const synthesis = run.synthesis || {};
  const trace = run.service_trace || {};
  const single = ["direct", "llm"].includes(run.service_id) || run.auto_mode === true;
  const selected = trace.selected_service_id || run.service_id;
  const correctService = selected && (requested === "auto" || selected === requested);
  const complete = correctService && run.ok === true && run.answer?.trim() && !run.honest_incomplete &&
    !run.degraded && (single || (synthesis.completed === true && synthesis.final_answer_returned === true &&
      synthesis.coverage?.status === "complete"));
  return { status: complete ? "Complete" : "Incomplete", requested_preset: requested, selected_preset: selected,
    answer: run.answer || "", planned_model_order: trace.planned_model_order || run.model_chain || [],
    contributing_models: synthesis.input_models || run.contributing_models || (single && run.model ? [run.model] : []),
    synthesis_completed: synthesis.completed === true,
    reasons: [...new Set([...(run.degraded_reasons || []), ...(synthesis.coverage?.reason_codes || [])])] };
}

function reply(id, value) {
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, ...value }) + "\n");
}

function fail(message, code, detail) {
  if (!Object.hasOwn(message, "id")) return;
  if (message.method === "tools/call" && code === -32000) {
    reply(message.id, { result: { isError: true, content: [{ type: "text", text: detail }] } });
  } else {
    reply(message.id, { error: { code, message: detail } });
  }
}

async function readJson(response, limit = maxBytes) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let length = 0;
  let text = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return JSON.parse(text + decoder.decode());
      length += value.byteLength;
      if (length > limit) throw new RangeError("response too large");
      text += decoder.decode(value, { stream: true });
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

async function forward(message) {
  if (!/^[0-9]{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
    fail(message, -32000, "Set a valid local Hub port in the extension settings.");
    return;
  }

  const controller = new AbortController();
  const hasId = Object.hasOwn(message, "id");
  if (hasId && requests.has(message.id)) {
    fail(message, -32600, "Request ID is already in use.");
    return;
  }
  if (hasId) requests.set(message.id, controller);
  const tool = message.method === "tools/call" && message.params?.name;
  const isPreset = presetTools.some(item => item.name === tool);
  const timeout = setTimeout(() => controller.abort(), tool === "run_preset" ? 900000 : tool ? 240000 : 10000);
  timeout.unref();
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
    "MCP-Protocol-Version": protocol,
  };
  if (token) headers.Authorization = "Bearer " + token;
  try {
    const args = message.params?.arguments ?? {};
    let path = "/mcp";
    let body = message;
    if (isPreset) {
      const listing = tool === "list_presets";
      const allowed = listing ? [] : ["preset", "goal", "model"];
      if (!args || typeof args !== "object" || Array.isArray(args) || Object.keys(args).some(k => !allowed.includes(k)) ||
          (!listing && (typeof args.preset !== "string" || !new RegExp(presetId.pattern).test(args.preset) ||
            typeof args.goal !== "string" || !args.goal.trim() ||
            (args.model !== undefined && (args.preset !== "llm" || typeof args.model !== "string" || !args.model.trim()))))) {
        return fail(message, -32602, "Invalid preset arguments. Use list_presets to find a preset ID.");
      }
      path = listing ? "/api/services" : `/api/services/${args.preset}/run`;
      body = listing ? undefined : { goal: args.goal, verify: true, ...(args.model && { model: args.model }) };
    }
    const response = await fetch(`http://127.0.0.1:${port}${path}`, {
      method: body === undefined ? "GET" : "POST",
      headers,
      body: JSON.stringify(body),
      redirect: "error",
      signal: controller.signal,
    });
    if (!hasId) {
      await response.body?.cancel();
      return;
    }
    if (!response.ok) {
      await response.body?.cancel();
      const detail = [401, 403].includes(response.status)
        ? "Access denied. Check your Hub access token in the extension settings."
        : `The local Hub returned HTTP ${response.status}. Check the AetherStack Hub and try again.`;
      fail(message, -32000, detail);
      return;
    }
    const result = await readJson(response, isPreset ? 8 * 1024 * 1024 : maxBytes);
    if (isPreset) {
      const output = tool === "list_presets"
        ? { presets: result.services.map(({ id, label, summary, ready, model_options }) =>
          ({ id, label, summary, ready, ...(id === "llm" && { models: (model_options || []).map(item => item.model) }) })) }
        : projectPresetRun(result, args.preset);
      return reply(message.id, { result: { content: [{ type: "text", text: JSON.stringify(output) }], structuredContent: output } });
    }
    if (result?.jsonrpc !== "2.0" || result.id !== message.id ||
        (!Object.hasOwn(result, "result") && !Object.hasOwn(result, "error"))) {
      throw new Error("invalid Hub response");
    }
    if (message.method === "tools/list" && Array.isArray(result.result?.tools) && !result.result.nextCursor) {
      result.result.tools.push(...presetTools.filter(tool => !result.result.tools.some(item => item.name === tool.name)));
    }
    reply(message.id, Object.hasOwn(result, "error") ? { error: result.error } : { result: result.result });
  } catch (error) {
    const detail = error instanceof RangeError
      ? "The Hub result is too large for this connector. Open it in AetherStack or use a narrower project request."
      : controller.signal.aborted
        ? "Stopped waiting for the Hub. Check the Hub before retrying an operation that changes a project."
        : "Cannot reach the AetherStack Projects endpoint. Start the local Hub and check the port.";
    fail(message, -32000, detail);
  } finally {
    clearTimeout(timeout);
    if (hasId) requests.delete(message.id);
  }
}

lines.on("line", line => {
  if (!line.trim()) return;
  let message;
  try {
    if (Buffer.byteLength(line) > maxBytes) throw new RangeError();
    message = JSON.parse(line);
  } catch {
    reply(null, { error: { code: -32700, message: "Invalid or oversized JSON-RPC message." } });
    return;
  }
  if (message?.jsonrpc !== "2.0" || typeof message.method !== "string") {
    reply(message?.id ?? null, { error: { code: -32600, message: "Invalid JSON-RPC request." } });
    return;
  }
  if (message.method === "notifications/cancelled") {
    requests.get(message.params?.requestId)?.abort();
    return;
  }
  void forward(message);
});
lines.on("close", () => {
  for (const controller of requests.values()) controller.abort();
});
