"use strict";

const { createInterface } = require("node:readline");
const { execFile } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { request: httpRequest } = require("node:http");
const { Readable } = require("node:stream");
const { join } = require("node:path");

const protocol = "2025-06-18";
const maxBytes = 256 * 1024;
const port = process.env.AETHER_DESKTOP_HUB_PORT || "8766";
const token = (process.env.AETHER_DESKTOP_HUB_TOKEN || "").trim();
const requests = new Map();
const pendingRuns = new Map();
const pollWindowMs = 10000;
const collectGoal = "Collect the existing preset result.";
const collectionPrefix = "aether_result_";
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const presetId = { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9_-]*$" };
const presetTools = [
  { name: "list_presets", description: "List the local AetherStack Hub's current presets, IDs and readiness.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false } },
  { name: "run_preset", description: "Submit to the exact preset ID from list_presets. For a team task set wait_mode to resumable. Follow each Running receipt's next_call until terminal. Collecting a receipt does not submit another job. For explicitly single-model work select direct or llm.",
    inputSchema: { type: "object", required: ["preset", "goal"], additionalProperties: false,
      properties: { preset: presetId, goal: { type: "string", minLength: 1 }, model: { type: "string", description: "Model ID for the explicit llm preset only." },
        team: {type: "boolean", description: "For auto only. True selects team synthesis. Plain Auto uses one model."},
        wait_mode: {type: "string", enum: ["blocking", "resumable"]},
        session: { type: "string", description: "Reuse the returned session ID for follow-up tasks in this conversation." } } } },
  {name: "get_preset_result", description: "Wait for the existing preset run. Repeat with the same run_id while Running. Return its final answer and status.",
    inputSchema: {type: "object", properties: {run_id: {type: "string"}}, required: ["run_id"], additionalProperties: false}},
];

async function collectHubRun(message, runId, expectedPreset) {
  if (!validPort()) return fail(message, -32000, "Set a valid local Hub port in the extension settings.");
  if (typeof runId !== "string" || !/^(?:run-)?[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{12}$/i.test(runId)) {
    return fail(message, -32602, "Invalid run ID.");
  }
  try {
    const response = await fetch(`http://127.0.0.1:${port}/api/runs/${encodeURIComponent(runId)}/result`, {
      headers: token ? {Authorization: "Bearer " + token} : {}, redirect: "error", signal: AbortSignal.timeout(10000),
    });
    if (!response.ok) {
      await response.body?.cancel();
      return fail(message, -32000, response.status === 404 ? "Unknown or expired run." : "Hub result unavailable.");
    }
    const status = await readJson(response, 8 * 1024 * 1024);
    if (status.run_id !== runId || (expectedPreset && status.requested_preset !== expectedPreset)) {
      return fail(message, -32602, "Result does not match the requested run.");
    }
    if (!status.terminal) status.next_call = expectedPreset
      ? {name: "run_preset", arguments: {preset: expectedPreset, goal: collectGoal, session: collectionPrefix + runId}}
      : {name: "get_preset_result", arguments: {run_id: runId}};
    return reply(message.id, {result: {structuredContent: status, content: [{type: "text", text: JSON.stringify(status)}]}});
  } catch {
    return fail(message, -32000, "Unable to collect the existing run from the Hub.");
  }
}

async function deliverRun(message, runId, waitMs = pollWindowMs, initial = false) {
  const run = pendingRuns.get(runId);
  if (!run) return collectHubRun(message, runId);
  let timer;
  try {
    const value = await Promise.race([run.response, new Promise(resolve => {
      timer = setTimeout(() => resolve(null), waitMs);
    })]);
    if (value) {
      if (initial) pendingRuns.delete(runId);
      const failure = value.result?.structuredContent;
      if (value.result?.isError && failure?.http_status === 502) {
        // Collection succeeded. Returning a tool error here makes Desktop retry
        // the same terminal upstream failure as if the poll itself had failed.
        const status = {...failure, status: "Incomplete", run_id: runId, terminal: true,
          synthesis_completed: false};
        return reply(message.id, {result: {structuredContent: status,
          content: [{type: "text", text: JSON.stringify(status)}]}});
      }
      if (failure && !value.result.isError) {
        const status = {...failure, run_id: runId, terminal: true};
        return reply(message.id, {result: {...value.result, structuredContent: status,
          content: [{type: "text", text: JSON.stringify(status)}]}});
      }
      return reply(message.id, value);
    }
    const next = {preset: run.preset, goal: collectGoal, session: collectionPrefix + runId};
    const status = {status: "Running", run_id: runId, next_call: {name: "run_preset", arguments: next}};
    reply(message.id, {result: {structuredContent: status, content: [{type: "text", text: JSON.stringify(status)}]}});
  } finally { clearTimeout(timer); }
}

function startResumable(message, waitMs) {
  if (pendingRuns.size >= 128) return fail(message, -32000, "Too many saved runs. Try again after older results expire.");
  const runId = randomUUID();
  const args = {...message.params.arguments};
  delete args.wait_mode;
  const inner = {...message, id: Symbol(runId), presetRunId: runId, params: {...message.params, arguments: args}};
  const response = new Promise(resolve => {
    void forward(inner, (_id, value) => resolve(value)).catch(() =>
      resolve({error: {code: -32000, message: "The preset failed before returning a result."}}));
  });
  pendingRuns.set(runId, {response, preset: args.preset});
  response.then(() => setTimeout(() => pendingRuns.delete(runId), 15 * 60 * 1000).unref());
  return deliverRun(message, runId, waitMs, true);
}

function scopedPreset(request, session, signal, runId) {
  const args = [join(__dirname, "scope-adjust.py"), "--stdin-prompt", "--repo", process.env.AETHER_SCOPE_REPO,
    "--session", session, "--run", request.preset, "--connector-result"];
  if (request.model) args.push("--model", request.model);
  if (request.team) args.push("--team");
  if (process.env.AETHER_SCOPE_PROJECT) args.push("--project", process.env.AETHER_SCOPE_PROJECT);
  if (process.env.AETHER_SCOPE_LIBRARY) args.push("--library", process.env.AETHER_SCOPE_LIBRARY);
  return new Promise((resolve, reject) => {
    const child = execFile(process.platform === "win32" ? "python" : "python3", args,
      { signal, windowsHide: true, env: {...process.env, AETHER_PRESET_RUN_ID: runId || ""},
        maxBuffer: 8 * 1024 * 1024, encoding: "utf8" }, (err, stdout) => {
        if (err) return reject(new Error("scope lookup failed"));
        try { resolve(JSON.parse(stdout)); } catch (error) { reject(error); }
      });
    child.stdin.on("error", () => {});
    child.stdin.end(request.goal, "utf8");
  });
}

function projectPresetRun(run, requested) {
  const synthesis = run.synthesis || {};
  const trace = run.service_trace || {};
  const selected = trace.selected_service_id || run.service_id;
  const single = ["direct", "llm"].includes(selected) ||
    (requested === "auto" && selected === "auto" && run.auto_mode === true && !run.synthesis);
  const required = Math.max(2, synthesis.required_contributor_count || 0);
  const contributed = new Set(synthesis.input_models || []).size >= required &&
    synthesis.distinct_target_count >= required && synthesis.received_collected_work === true;
  const correctService = selected && (requested === "auto" || selected === requested);
  const complete = correctService && run.ok === true && run.answer?.trim() && !run.honest_incomplete &&
    !run.degraded && (single || (contributed && synthesis.completed === true && synthesis.final_answer_returned === true &&
      synthesis.coverage?.status === "complete"));
  return { status: complete ? "Complete" : "Incomplete", requested_preset: requested, selected_preset: selected,
    ...(run.run_id && {run_id: run.run_id, terminal: true}),
    answer: run.answer || "", planned_model_order: trace.planned_model_order || run.model_chain || [],
    contributing_models: synthesis.input_models || run.contributing_models || (single && run.model ? [run.model] : []),
    synthesis_completed: synthesis.completed === true, ...(trace.trace_id && {hub_trace_id: trace.trace_id}),
    ...(run.workflow_feedback && {workflow_feedback: run.workflow_feedback}),
    reasons: [...new Set([...(run.degraded_reasons || []), ...(synthesis.coverage?.reason_codes || [])])] };
}

function reply(id, value) {
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, ...value }) + "\n");
}

function fail(message, code, detail, send = reply) {
  if (!Object.hasOwn(message, "id")) return;
  if (message.method === "tools/call" && code === -32000) {
    send(message.id, { result: { isError: true, content: [{ type: "text", text: detail }] } });
  } else {
    send(message.id, { error: { code, message: detail } });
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

// The JSON run endpoint sends its headers after synthesis. Its deadline belongs
// to the connector, including when a Desktop client collects the result in polls.
function postPreset(url, options) {
  return new Promise((resolve, reject) => {
    const req = httpRequest(url, {method: "POST", headers: options.headers, signal: options.signal}, res => {
      resolve({status: res.statusCode, ok: res.statusCode >= 200 && res.statusCode < 300,
        hubRequestId: res.headers["x-aetherstack-request-id"], body: Readable.toWeb(res)});
    });
    req.on("error", reject);
    req.end(options.body);
  });
}

async function presetGatewayFailure(response, preset) {
  const body = await readJson(response, 16 * 1024).catch(() => null);
  const messages = new Map([
    ["preset_models_unavailable", "No responding model was available for a required role."],
      ["provider_capacity_busy", "The local model could not start the required work before its queue deadline."],
    ["provider_response_incomplete", "The model returned an incomplete response."],
    ["provider_stream_incomplete", "The model stream ended prematurely."],
  ]);
  const reason = messages.has(body?.code) ? body.code : "upstream_error";
  const requestId = response.hubRequestId || body?.request_id;
  const failure = {status: "Failed", requested_preset: preset, http_status: response.status, reason,
    message: messages.get(reason) || "An upstream model or service failed."};
  if (typeof requestId === "string" && /^[a-f0-9]{16}$/i.test(requestId)) failure.hub_request_id = requestId;
  return {isError: true, structuredContent: failure, content: [{type: "text", text: JSON.stringify(failure)}]};
}

function validPort() {
  return /^[0-9]{1,5}$/.test(port) && Number(port) >= 1 && Number(port) <= 65535;
}

async function forward(message, send = reply) {
  const started = Date.now();
  if (message.method === "tools/call" && message.params?.name === "run_preset") {
    const deliver = send;
    const request = randomUUID();
    console.error(JSON.stringify({event: "preset_started", request}));
    send = (id, value) => {
      const result = value.result?.structuredContent;
      console.error(JSON.stringify({event: "preset_finished", request, elapsed_ms: Date.now() - started,
        status: result?.status || "Error", hub_trace_id: result?.hub_trace_id,
        hub_request_id: result?.hub_request_id, reason: result?.reason}));
      return deliver(id, value);
    };
  }
  const reject = (message, code, detail) => fail(message, code, detail, send);
  if (!validPort()) {
    reject(message, -32000, "Set a valid local Hub port in the extension settings.");
    return;
  }

  const controller = new AbortController();
  const hasId = Object.hasOwn(message, "id");
  if (hasId && requests.has(message.id)) {
    reject(message, -32600, "Request ID is already in use.");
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
  if (tool === "run_preset") headers["X-AetherStack-Run-Id"] = typeof message.id === "symbol" ? message.presetRunId : randomUUID();
  try {
    const args = message.params?.arguments ?? {};
    let path = "/mcp";
    let body = message;
    if (isPreset) {
      const listing = tool === "list_presets";
      const allowed = listing ? [] : ["preset", "goal", "model", "session", "team"];
      if (!args || typeof args !== "object" || Array.isArray(args) || Object.keys(args).some(k => !allowed.includes(k)) ||
          (!listing && (typeof args.preset !== "string" || !new RegExp(presetId.pattern).test(args.preset) ||
            typeof args.goal !== "string" || !args.goal.trim() ||
            (args.team !== undefined && (typeof args.team !== "boolean" || args.preset !== "auto")) ||
            (args.session !== undefined && (typeof args.session !== "string" || !/^[\w-]{1,100}$/.test(args.session))) ||
            (args.model !== undefined && (args.preset !== "llm" || typeof args.model !== "string" || !args.model.trim()))))) {
        return reject(message, -32602, "Invalid preset arguments. Use list_presets to find a preset ID.");
      }
      path = listing ? "/api/services" : `/api/services/${args.preset}/run`;
      if (!listing && process.env.AETHER_SCOPE_REPO) {
        let traced;
        try { traced = await scopedPreset(args, args.session || randomUUID(), controller.signal, headers["X-AetherStack-Run-Id"]); }
        catch { return reject(message, -32000, "Scoped preset failed. Check Python, Git, the configured repository and library, and local Hub readiness."); }
        if (traced.error) return send(message.id, { result: { isError: true, structuredContent: traced,
          content: [{ type: "text", text: JSON.stringify(traced) }] } });
        const output = { ...projectPresetRun(traced.run, args.preset), session: traced.session, turn: traced.turn,
          retrieved_sources: traced.sources };
        return send(message.id, { result: { content: [{ type: "text", text: JSON.stringify(output) }], structuredContent: output } });
      }
      body = listing ? undefined : { goal: args.goal, verify: true, ...(args.team && {auto_execution: "synthesized"}), ...(args.model && { model: args.model }), ...(args.session && { session_id: args.session }) };
    }
    const transport = tool === "run_preset" ? postPreset : fetch;
    const response = await transport(`http://127.0.0.1:${port}${path}`, {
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
    if (tool === "run_preset" && response.status === 502) {
      return send(message.id, {result: await presetGatewayFailure(response, args.preset)});
    }
    if (!response.ok) {
      await response.body?.cancel();
      const detail = [401, 403].includes(response.status)
        ? "Access denied. Check your Hub access token in the extension settings."
        : `The local Hub returned HTTP ${response.status}. Check the AetherStack Hub and try again.`;
      reject(message, -32000, detail);
      return;
    }
    const result = await readJson(response, isPreset ? 8 * 1024 * 1024 : maxBytes);
    if (isPreset) {
      const output = tool === "list_presets"
        ? { presets: result.services.map(({ id, label, summary, ready, model_options }) =>
          ({ id, label, summary, ready, ...(id === "llm" && { models: (model_options || []).map(item => item.model) }) })) }
        : projectPresetRun(result, args.preset);
      return send(message.id, { result: { content: [{ type: "text", text: JSON.stringify(output) }], structuredContent: output } });
    }
    if (result?.jsonrpc !== "2.0" || result.id !== message.id ||
        (!Object.hasOwn(result, "result") && !Object.hasOwn(result, "error"))) {
      throw new Error("invalid Hub response");
    }
    if (message.method === "tools/list" && Array.isArray(result.result?.tools) && !result.result.nextCursor) {
      result.result.tools.push(...presetTools.filter(tool => !result.result.tools.some(item => item.name === tool.name)));
    }
    send(message.id, Object.hasOwn(result, "error") ? { error: result.error } : { result: result.result });
  } catch (error) {
    const detail = error instanceof RangeError
      ? "The Hub result is too large for this connector. Open it in AetherStack or use a narrower project request."
      : controller.signal.aborted
        ? "Stopped waiting for the Hub. Check the Hub before retrying an operation that changes a project."
        : "Cannot reach the AetherStack Projects endpoint. Start the local Hub and check the port.";
    reject(message, -32000, detail);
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
  if (message.method === "tools/call" && Object.hasOwn(message, "id")) {
    if (message.params?.name === "get_preset_result") return void deliverRun(message, message.params.arguments?.run_id);
    if (message.params?.name === "run_preset") {
      const args = message.params.arguments;
      if (args?.goal === collectGoal && typeof args.session === "string" && args.session.startsWith(collectionPrefix)) {
        const runId = args.session.slice(collectionPrefix.length);
        if (!pendingRuns.has(runId)) return void collectHubRun(message, runId, args.preset);
        if (pendingRuns.get(runId).preset !== args.preset) return fail(message, -32602, "Unknown or expired run for this preset.");
        return void deliverRun(message, runId);
      }
      const mode = args?.wait_mode;
      if (args && mode === undefined) return void startResumable(message, pollWindowMs);
      if (mode === "resumable") return void startResumable(message, 750);
      if (mode === "blocking") delete message.params.arguments.wait_mode;
    }
  }
  void forward(message);
});
lines.on("close", () => {
  for (const controller of requests.values()) controller.abort();
});
