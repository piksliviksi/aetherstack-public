"use strict";

const { createInterface } = require("node:readline");
const { execFile } = require("node:child_process");
const { createHash, randomUUID } = require("node:crypto");
const { request: httpRequest } = require("node:http");
const { Readable } = require("node:stream");
const { setTimeout: delay } = require("node:timers/promises");
const { join } = require("node:path");
const { homedir } = require("node:os");
const { existsSync, readFileSync } = require("node:fs");

const connectorSha256 = createHash("sha256").update(readFileSync(__filename)).digest("hex");
const protocol = "2025-06-18";
const maxBytes = 256 * 1024;
// A Hub working copy can hold 256 KiB of raw bytes. MCP carries those bytes as base64.
const encodedEditBytes = 4 * Math.ceil(maxBytes / 3);
const editRequestBytes = encodedEditBytes + 16 * 1024;
// Four versions in an explicit review, in both MCP text and structured content.
const editReviewBytes = 8 * encodedEditBytes + 64 * 1024;
function configuredValue(name) {
  const value = process.env[name] || "";
  // Claude Desktop can pass unsubstituted manifest values for unset options.
  return /^\$\{user_config\.[a-z_]+\}$/.test(value.trim()) ? "" : value;
}

function configuredHubPort() {
  const explicit = configuredValue("AETHER_DESKTOP_HUB_PORT");
  if (explicit && explicit !== "0") return explicit;
  let state;
  if (process.platform === "win32") {
    if (process.env.LOCALAPPDATA) state = join(process.env.LOCALAPPDATA, "AetherStack");
  } else if (process.platform === "darwin") {
    state = join(homedir(), "Library", "Application Support", "AetherStack");
  } else {
    state = join(process.env.XDG_DATA_HOME || join(homedir(), ".local", "share"), "aetherstack");
  }
  if (state) {
    try {
      const { port: saved } = JSON.parse(readFileSync(join(state, "desktop-hub.json"), "utf8"));
      if (Number.isInteger(saved) && saved > 0 && saved <= 65535) return String(saved);
    } catch {
      // A connector installed without standalone setup keeps the standard default.
    }
  }
  return "8766";
}

const port = configuredHubPort();
const token = configuredValue("AETHER_DESKTOP_HUB_TOKEN").trim();
const scopeRepo = configuredValue("AETHER_SCOPE_REPO");
const scopeProject = configuredValue("AETHER_SCOPE_PROJECT");
const scopeLibrary = configuredValue("AETHER_SCOPE_LIBRARY");
const requests = new Map();
const pendingRuns = new Map();
const pollWindowMs = 10000;
const collectWindowMs = 25000;
const maxPresetRequestMs = 900000;
const collectGoal = "Collect the existing preset result.";
const collectionPrefix = "aether_result_";
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const presetId = { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9_-]*$" };
const humanInputId = "human-input";
const maxHumanAnswers = 40;
const answerWithUser = "When a result says the run is waiting for the user's answers, ask the user those questions and do not answer them yourself; then call run_preset again with the same preset, goal, model and session plus answers, or with stop_run true if the user does not want to answer.";
const displayPresetAnswer = "Display the full answer from a Complete receipt verbatim before the run metadata. Put unfenced code in a fenced code block and preserve straight quotes, indentation, and all other code characters.";
const presetTools = [
  { name: "list_presets", description: "List Hub presets and readiness. For the llm preset, choose an ID from models. The unavailable_models list explains excluded options.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false } },
  { name: "run_preset", description: "Submit a known preset and model directly. Use list_presets when you need to discover an ID or check availability. For a team task set wait_mode to resumable. Follow each Running receipt's next_call until terminal. A collection call only reads the existing job. For explicitly single-model work select direct or llm. " + answerWithUser + " " + displayPresetAnswer,
    inputSchema: { type: "object", required: ["preset", "goal"], additionalProperties: false,
      properties: { preset: presetId, goal: { type: "string", minLength: 1 }, model: { type: "string", description: "Select an available ID from the llm preset's models list. Required for llm only." },
        reasoning_effort: {type: "string", enum: ["none", "low", "medium", "high"], description: "For explicit LLM. Use none for local Ollama, or low, medium, or high for a supported host CLI."},
        team: {type: "boolean", description: "For auto only. True selects team synthesis. Plain Auto uses one model."},
        local_only: {type: "boolean", description: "Restrict the Hub to local models for this run, including fallbacks. Claude Desktop still processes the conversation."},
        wait_mode: {type: "string", enum: ["blocking", "resumable"]},
        run_budget_ms: {type: "integer", minimum: 1, maximum: 2147483647, description: "Total Hub execution budget across the preset, in milliseconds."},
        wait_ms: {type: "integer", minimum: 0, maximum: collectWindowMs, description: "In resumable mode, wait up to this budget for the answer on the first call. Zero requests an immediate receipt."},
        session: { type: "string", description: "Reuse the returned session ID for follow-up tasks in this conversation." },
        answers: {type: "array", maxItems: maxHumanAnswers, description: "Only after a result waiting for the user's answers: what the user answered, one entry per question in the order asked, as text or {question, answer}. An empty answer lets the plan state an assumption.",
          items: {anyOf: [{type: "string"}, {type: "object", required: ["answer"], additionalProperties: false,
            properties: {question: {type: "string"}, answer: {type: "string"}}}]}},
        stop_run: {type: "boolean", description: "Only after a result waiting for the user's answers: true when the user wants the run stopped instead of answering."} } } },
  {name: "get_preset_result", description: "Read the existing Hub receipt by run_id, including after a lost connection. Keep collecting that same ID while Running. For a long run, use wait_ms within the client request budget to reduce tool calls. If the conversation ends, collect the same ID in a follow-up. " + answerWithUser + " " + displayPresetAnswer,
    inputSchema: {type: "object", properties: {
      run_id: {type: "string"},
      wait_ms: {type: "integer", minimum: 0, maximum: maxPresetRequestMs,
        description: "How long this call can wait for the existing run. Default 25000 ms. Zero reads its current state once."},
    }, required: ["run_id"], additionalProperties: false}},
];

/** The plain request to the calling assistant when a run stopped to ask the user, else "". */
function waitingForAnswers(receipt) {
  const request = receipt?.input_required;
  const questions = Array.isArray(request?.questions) ? request.questions.map(String).filter(item => item.trim()) : [];
  if (!questions.length) return "";
  return [
    `This run is waiting for the user's answers${request.label ? ` (${request.label})` : ""}. Ask the user these questions; do not answer them yourself.`,
    ...(request.prompt ? [String(request.prompt)] : []),
    ...questions.map((question, index) => `${index + 1}. ${question}`),
    "Then call run_preset again with the same preset, goal, model and session as the call that started this run, adding answers: one string per question in this order. An empty string lets the plan state an assumption. If the user does not want to answer, call it with stop_run: true instead.",
  ].join("\n");
}

/** Valid answers or stop request from run_preset arguments: true, false when malformed. */
function validHumanInput(args) {
  if (args.stop_run !== undefined && typeof args.stop_run !== "boolean") return false;
  if (args.answers === undefined) return true;
  return Array.isArray(args.answers) && args.answers.length <= maxHumanAnswers && args.answers.every(item =>
    typeof item === "string" || (item && typeof item === "object" && !Array.isArray(item) && typeof item.answer === "string" &&
      (item.question === undefined || typeof item.question === "string") &&
      Object.keys(item).every(key => key === "question" || key === "answer")));
}

/** The Hub approvals that carry the user's answers or stop decision, or undefined when none were given. */
function humanInputApprovals(args) {
  if (args.stop_run === true) return {[humanInputId]: {approved: false, approver: "user", reason: "The user stopped the run."}};
  if (args.answers === undefined) return undefined;
  const answers = args.answers.map(item => typeof item === "string"
    ? {question: "", answer: item} : {question: item.question || "", answer: item.answer});
  return {[humanInputId]: {approved: true, approver: "user", answers}};
}

function presetToolResult(receipt) {
  const content = [{type: "text", text: JSON.stringify(receipt)}];
  const waiting = waitingForAnswers(receipt);
  if (waiting) content.push({type: "text", text: waiting, annotations: {audience: ["assistant"], priority: 1}});
  if (receipt.status === "Complete" && typeof receipt.answer === "string" && receipt.answer.trim()) {
    content.push({type: "text", text: receipt.answer, annotations: {audience: ["user", "assistant"], priority: 1}});
  }
  return {structuredContent: receipt, content};
}

async function collectHubRun(message, runId, expectedPreset, legacy = Boolean(expectedPreset), requestedModel, waitMs = collectWindowMs) {
  if (!validPort()) return fail(message, -32000, "Set a valid local Hub port in the extension settings.");
  if (typeof runId !== "string" || !/^(?:run-)?[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{12}$/i.test(runId)) {
    return fail(message, -32602, "Invalid run ID.");
  }
  const controller = new AbortController();
  requests.set(message.id, controller);
  const until = performance.now() + waitMs;
  try {
    let status;
    do {
      const pollStarted = performance.now();
      const remaining = Math.min(collectWindowMs, Math.max(0, Math.ceil(until - pollStarted)));
      const response = await fetch(`http://127.0.0.1:${port}/api/runs/${encodeURIComponent(runId)}/result`, {
        headers: {"X-AetherStack-Wait-Ms": String(remaining), ...(token && {Authorization: "Bearer " + token})}, redirect: "error",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(remaining + 2000)]),
      });
      if (!response.ok) {
        await response.body?.cancel();
        return fail(message, -32000, response.status === 404 ? "Unknown or expired run." : "Hub result unavailable.");
      }
      status = await readJson(response, 8 * 1024 * 1024);
      if (status.run_id !== runId || (expectedPreset && status.requested_preset !== expectedPreset)) {
        return fail(message, -32602, "Result does not match the requested run.");
      }
      if (status.terminal || performance.now() + 2000 >= until) break;
      // Older Hubs can return Running immediately rather than holding the GET.
      if (performance.now() - pollStarted < 2000) {
        await delay(2000, undefined, {signal: controller.signal});
      }
    } while (true);
    if (!status.terminal) Object.assign(status, runningReceipt(runId, legacy ? expectedPreset : undefined, waitMs));
    if (status.requested_preset === "llm" && status.terminal && status.status === "Complete") {
      const model = requestedModel?.trim() || status.requested_model || status.planned_model_order?.[0];
      const matches = models => Array.isArray(models) && models.length === 1 && models[0] === model;
      if (!model || (status.requested_model && status.requested_model !== model) ||
          !matches(status.planned_model_order) || !matches(status.contributing_models) || status.synthesis_completed === true) {
        status.status = "Incomplete";
        status.reasons = [...new Set([...(status.reasons || []), "selected_model_mismatch"])];
      }
    }
    return reply(message.id, {result: presetToolResult(status)});
  } catch {
    return fail(message, -32000, "Unable to collect the existing run from the Hub.");
  } finally {
    requests.delete(message.id);
  }
}

function runningReceipt(runId, legacyPreset, waitMs = collectWindowMs) {
  const next = legacyPreset
    ? {name: "run_preset", arguments: {preset: legacyPreset, goal: collectGoal, session: collectionPrefix + runId}}
    : {name: "get_preset_result", arguments: {run_id: runId, ...(waitMs > collectWindowMs && {wait_ms: waitMs})}};
  return {status: "Running", terminal: false, run_id: runId, next_call: next,
    ...(legacyPreset && {collection_hint: "This reserved collection call only reads the original run. If get_preset_result is listed, use it with this run_id."})};
}

async function deliverRun(message, runId, waitMs = collectWindowMs, initial = false) {
  const run = pendingRuns.get(runId);
  if (!run) return collectHubRun(message, runId, undefined, undefined, undefined, waitMs);
  const legacy = message.params?.name === "run_preset" && !message.params.arguments?.wait_mode;
  const controller = new AbortController();
  requests.set(message.id, controller);
  try {
    const value = await Promise.race([run.response, delay(waitMs, null, {signal: controller.signal})]);
    if (value) {
      if (value.collectFromHub) return collectHubRun(message, runId, run.preset, legacy, run.model, initial ? collectWindowMs : waitMs);
      if (initial) pendingRuns.delete(runId);
      const failure = value.result?.structuredContent;
      if (value.result?.isError && [400, 502].includes(failure?.http_status)) {
        // Collection succeeded. Returning a tool error here makes Desktop retry
        // the same terminal upstream failure as if the poll itself had failed.
        const status = {...failure, status: "Incomplete", run_id: runId, terminal: true,
          synthesis_completed: false};
        return reply(message.id, {result: presetToolResult(status)});
      }
      if (failure && !value.result.isError) {
        const status = {...failure, run_id: runId, terminal: true};
        return reply(message.id, {result: {...value.result, ...presetToolResult(status)}});
      }
      return reply(message.id, value);
    }
    const status = runningReceipt(runId, legacy ? run.preset : undefined, initial ? collectWindowMs : waitMs);
    reply(message.id, {result: presetToolResult(status)});
  } catch (error) {
    if (!controller.signal.aborted) throw error;
  } finally {
    if (requests.get(message.id) === controller) requests.delete(message.id);
    controller.abort();
  }
}

function startResumable(message, waitMs) {
  if (pendingRuns.size >= 128) return fail(message, -32000, "Too many saved runs. Try again after older results expire.");
  const runId = randomUUID();
  const args = {...message.params.arguments};
  delete args.wait_mode;
  delete args.wait_ms;
  const inner = {...message, id: Symbol(runId), presetRunId: runId, params: {...message.params, arguments: args}};
  const response = new Promise(resolve => {
    void forward(inner, (_id, value) => resolve(value)).catch(() =>
      resolve({error: {code: -32000, message: "The preset failed before returning a result."}}));
  });
  pendingRuns.set(runId, {response, preset: args.preset, model: args.model});
  response.then(() => setTimeout(() => pendingRuns.delete(runId), 15 * 60 * 1000).unref());
  return deliverRun(message, runId, waitMs, true);
}

function scopedPreset(request, session, signal, runId, approvals) {
  const args = [join(__dirname, "scope-adjust.py"), "--stdin-prompt", "--repo", scopeRepo,
    "--session", session, "--run", request.preset, "--connector-result"];
  if (request.model) args.push("--model", request.model);
  if (request.reasoning_effort === "none") args.push("--no-thinking");
  else if (request.reasoning_effort) args.push("--reasoning-effort", request.reasoning_effort);
  if (request.team) args.push("--team");
  if (request.run_budget_ms) args.push("--run-budget-ms", String(request.run_budget_ms));
  if (scopeProject) args.push("--project", scopeProject);
  if (scopeLibrary) args.push("--library", scopeLibrary);
  return new Promise((resolve, reject) => {
    const child = execFile(process.platform === "win32" ? "python" : "python3", args,
      { signal, windowsHide: true, env: {...process.env, AETHER_PRESET_RUN_ID: runId || "",
        AETHER_PRESET_APPROVALS: approvals ? JSON.stringify(approvals) : ""},
        maxBuffer: 8 * 1024 * 1024, encoding: "utf8" }, (err, stdout) => {
        if (err) return reject(new Error("scope lookup failed"));
        try { resolve(JSON.parse(stdout)); } catch (error) { reject(error); }
      });
    child.stdin.on("error", () => {});
    child.stdin.end(request.goal, "utf8");
  });
}

function projectPresetRun(run, requested, requestedModel) {
  const synthesis = run.synthesis || {};
  const trace = run.service_trace || {};
  const selected = trace.selected_service_id || run.service_id;
  const single = ["direct", "llm"].includes(selected) ||
    (requested === "auto" && selected === "auto" && run.auto_mode === true && !run.synthesis);
  const required = Math.max(2, synthesis.required_contributor_count || 0);
  const contributed = new Set(synthesis.input_models || []).size >= required &&
    synthesis.distinct_target_count >= required && synthesis.received_collected_work === true;
  const correctService = selected && (requested === "auto" || selected === requested);
  const selection = run.selection || {};
  const explicit = selected === "llm" && selection.source === "explicit-model" ? selection.model : undefined;
  const planned = [trace.planned_model_order, run.model_chain, selection.model_chain]
    .find(chain => Array.isArray(chain) && chain.length) || (explicit ? [explicit] : []);
  const contributors = synthesis.input_models || run.contributing_models || (single && run.model ? [run.model] : []);
  const expected = requested === "llm" && requestedModel?.trim() || explicit;
  const needsProof = run.ok === true || Boolean(run.answer?.trim());
  const matches = models => models.length === 1 && models[0] === expected;
  const mismatch = Boolean(expected && (
    (selection.model && selection.model !== expected) || (run.model && run.model !== expected) ||
    (planned.length && !matches(planned)) || (contributors.length && !matches(contributors)) || synthesis.completed ||
    (needsProof && (explicit !== expected || run.model !== expected || !matches(planned) || !matches(contributors)))
  ));
  const complete = correctService && !mismatch && run.ok === true && run.answer?.trim() && !run.honest_incomplete &&
    !run.degraded && (single || (contributed && synthesis.completed === true && synthesis.final_answer_returned === true &&
      synthesis.coverage?.status === "complete"));
  return { status: complete ? "Complete" : "Incomplete", requested_preset: requested, selected_preset: selected,
    ...(run.run_id && {run_id: run.run_id, terminal: true}),
    answer: run.answer || "", planned_model_order: planned,
    contributing_models: contributors,
    synthesis_completed: synthesis.completed === true, ...(trace.trace_id && {hub_trace_id: trace.trace_id}),
    ...(run.workflow_checks && {workflow_checks: run.workflow_checks}),
    ...(run.workflow_feedback && {workflow_feedback: run.workflow_feedback}),
    ...(run.input_required && typeof run.input_required === "object" && {input_required: run.input_required}),
    reasons: [...new Set([...(run.degraded_reasons || []), ...(synthesis.coverage?.reason_codes || []),
      ...(mismatch ? ["selected_model_mismatch"] : [])])] };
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

async function presetRunFailure(response, preset, stopped = false) {
  const body = await readJson(response, 16 * 1024).catch(() => null);
  const messages = new Map([
    ["preset_models_unavailable", "No responding model was available for a required role."],
    ["provider_capacity_busy", "The local model could not start the required work before its queue deadline."],
    ["provider_host_memory", "The host does not have enough memory to run this CLI."],
    ["provider_limit_reached", "The selected model provider reported an account or usage limit."],
    ["invalid_request", "The Hub rejected the preset arguments. Check the preset ID and select an available model from list_presets for llm."],
    ["policy_restricted_local_only", "This run allows only local models. Select an available local Ollama model or use Auto with local_only."],
    ["provider_response_incomplete", "The model returned an incomplete response."],
    ["provider_stream_incomplete", "The model stream ended prematurely."],
    ["stopped_by_user", "The user stopped the run instead of answering its questions. No answer was produced."],
  ]);
  const code = body?.code === "invalid_request" && typeof body.error === "string" &&
    body.error.endsWith(": policy_restricted_local_only") ? "policy_restricted_local_only" : body?.code;
  const reason = stopped && response.status === 400 ? "stopped_by_user"
    : messages.has(code) ? code : response.status === 400 ? "invalid_request" : "upstream_error";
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
  const tool = message.method === "tools/call" && message.params?.name;
  const runId = tool === "run_preset"
    ? (typeof message.id === "symbol" ? message.presetRunId : randomUUID())
    : undefined;
  let logPreset;
  let hubRequestId;
  if (runId) {
    const deliver = send;
    const request = randomUUID();
    const started = performance.now();
    logPreset = (event, details) => console.error(JSON.stringify({
      event, request, run_id: runId, at_ms: Date.now(), elapsed_ms: Math.round(performance.now() - started), ...details,
    }));
    logPreset("preset_started", {connector_sha256: connectorSha256});
    send = (id, value) => {
      const result = value.result?.structuredContent;
      logPreset(value.collectFromHub ? "preset_receipt_recovery" : "preset_finished", {
        status: value.collectFromHub ? undefined : result?.status || "Error", hub_trace_id: result?.hub_trace_id,
        hub_request_id: result?.hub_request_id || hubRequestId, reason: result?.reason,
      });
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
  const isPreset = presetTools.some(item => item.name === tool);
  const timeout = setTimeout(() => controller.abort(), tool === "run_preset" ? maxPresetRequestMs : tool ? 240000 : 10000);
  timeout.unref();
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
    "MCP-Protocol-Version": protocol,
  };
  if (token) headers.Authorization = "Bearer " + token;
  if (runId) headers["X-AetherStack-Run-Id"] = runId;
  try {
    const args = message.params?.arguments ?? {};
    let path = "/mcp";
    let body = message;
    if (isPreset) {
      const listing = tool === "list_presets";
      const allowed = listing ? [] : ["preset", "goal", "model", "session", "team", "run_budget_ms", "reasoning_effort", "local_only", "answers", "stop_run"];
      if (!args || typeof args !== "object" || Array.isArray(args) || Object.keys(args).some(k => !allowed.includes(k)) ||
          (!listing && (typeof args.preset !== "string" || !new RegExp(presetId.pattern).test(args.preset) ||
            typeof args.goal !== "string" || !args.goal.trim() ||
            (args.run_budget_ms !== undefined && (!Number.isInteger(args.run_budget_ms) || args.run_budget_ms < 1 || args.run_budget_ms > 2147483647)) ||
            (args.team !== undefined && (typeof args.team !== "boolean" || args.preset !== "auto")) ||
            (args.local_only !== undefined && typeof args.local_only !== "boolean") || !validHumanInput(args) ||
            (args.session !== undefined && (typeof args.session !== "string" || !/^[\w-]{1,100}$/.test(args.session))) ||
            (args.reasoning_effort !== undefined && (args.preset !== "llm" || !["none", "low", "medium", "high"].includes(args.reasoning_effort))) ||
            (args.model !== undefined && (args.preset !== "llm" || typeof args.model !== "string" || !args.model.trim()))))) {
        return reject(message, -32602, "Invalid preset arguments. Use list_presets to find a preset ID.");
      }
      path = listing ? "/api/services" : `/api/services/${args.preset}/run`;
      if (!listing && scopeRepo && existsSync(join(__dirname, "scope-adjust.py"))) {
        let traced;
        logPreset?.("preset_dispatched", {transport: "scope-adjuster"});
        try { traced = await scopedPreset(args, args.session || randomUUID(), controller.signal, runId, humanInputApprovals(args)); }
        catch { return reject(message, -32000, "Scoped preset failed. Check Python, Git, the configured repository and library, and local Hub readiness."); }
        if (traced.error) return send(message.id, { result: { isError: true, structuredContent: traced,
          content: [{ type: "text", text: JSON.stringify(traced) }] } });
        const output = { ...projectPresetRun(traced.run, args.preset, args.model), session: traced.session, turn: traced.turn,
          retrieved_sources: traced.sources };
        return send(message.id, { result: presetToolResult(output) });
      }
      body = listing ? undefined : {
        goal: args.goal,
        verify: true,
        ...(args.local_only && {classification: "restricted"}),
        ...(args.run_budget_ms && {run_budget_ms: args.run_budget_ms}),
        ...(args.team && {auto_execution: "synthesized"}),
        ...(args.model && {model: args.model}),
        ...(args.reasoning_effort && {reasoning_effort: args.reasoning_effort}),
        ...(args.session && {session_id: args.session}),
        ...(humanInputApprovals(args) && {approvals: humanInputApprovals(args)}),
      };
    }
    const transport = tool === "run_preset" ? postPreset : fetch;
    const payload = JSON.stringify(body);
    logPreset?.("preset_dispatched", {transport: "hub-http"});
    const response = await transport(`http://127.0.0.1:${port}${path}`, {
      method: body === undefined ? "GET" : "POST",
      headers,
      body: payload,
      redirect: "error",
      signal: controller.signal,
    });
    if (typeof response.hubRequestId === "string" && /^[a-f0-9]{16}$/i.test(response.hubRequestId)) {
      hubRequestId = response.hubRequestId;
    }
    if (!hasId) {
      await response.body?.cancel();
      return;
    }
    if (tool === "run_preset" && [400, 502].includes(response.status)) {
      return send(message.id, {result: await presetRunFailure(response, args.preset, args.stop_run === true)});
    }
    if (!response.ok) {
      await response.body?.cancel();
      const detail = [401, 403].includes(response.status)
        ? "Access denied. Check your Hub access token in the extension settings."
        : `The local Hub returned HTTP ${response.status}. Check the AetherStack Hub and try again.`;
      reject(message, -32000, detail);
      return;
    }
    const fullReview = tool === "review_file_edit" && args.include_contents === true;
    const responseLimit = fullReview ? editReviewBytes : tool === "read_file" ? 2 * editRequestBytes : maxBytes;
    const result = await readJson(response, isPreset ? 8 * 1024 * 1024 : responseLimit);
    if (isPreset) {
      const output = tool === "list_presets"
        ? { presets: result.services.map(({ id, label, summary, ready, readiness_reason, readiness_message, model_options }) =>
          ({ id, label, summary, ready, ...(readiness_reason && { readiness_reason, readiness_message }), ...(id === "llm" && {
            models: (model_options || []).filter(item => item.available === true).map(item => item.model),
            unavailable_models: (model_options || []).filter(item => item.available !== true)
              .map(item => ({model: item.model, reason: item.availability_reason || "Availability unconfirmed"})),
          }) })) }
        : projectPresetRun(result, args.preset, args.model);
      return send(message.id, { result: presetToolResult(output) });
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
    if (typeof message.id === "symbol" && message.presetRunId && !(error instanceof RangeError)) {
      // The response channel can expire after the Hub accepted the job. The
      // submitter already supplied its run ID. Recover only by reading it.
      return send(message.id, {collectFromHub: true});
    }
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
    const size = Buffer.byteLength(line);
    if (size > editRequestBytes) throw new RangeError();
    message = JSON.parse(line);
    if (size > maxBytes) {
      const { name, arguments: args } = message?.params || {};
      const fileWrite = name === "propose_file_edit" || name === "publish_file_edit" ||
        (name === "share_record" && args?.kind === "file");
      if (message?.method !== "tools/call" || !fileWrite) throw new RangeError();
    }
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
    if (message.params?.name === "get_preset_result") {
      const args = message.params.arguments;
      const waitMs = args?.wait_ms;
      if (waitMs !== undefined && (!Number.isInteger(waitMs) || waitMs < 0 || waitMs > maxPresetRequestMs)) {
        return fail(message, -32602, "wait_ms must be an integer from 0 to 900000 milliseconds.");
      }
      return void deliverRun(message, args?.run_id, waitMs);
    }
    if (message.params?.name === "run_preset") {
      const args = message.params.arguments;
      if (args?.goal === collectGoal && typeof args.session === "string" && args.session.startsWith(collectionPrefix)) {
        const runId = args.session.slice(collectionPrefix.length);
        if (!pendingRuns.has(runId)) return void collectHubRun(message, runId, args.preset);
        if (pendingRuns.get(runId).preset !== args.preset) return fail(message, -32602, "Unknown or expired run for this preset.");
        return void deliverRun(message, runId);
      }
      const mode = args?.wait_mode;
      if (args?.wait_ms !== undefined && (mode !== "resumable" || !Number.isInteger(args.wait_ms) ||
          args.wait_ms < 0 || args.wait_ms > collectWindowMs)) {
        return fail(message, -32602, "wait_ms requires resumable mode and a first-call budget of 0 to 25000 milliseconds.");
      }
      if (args && mode === undefined) return void startResumable(message, pollWindowMs);
      if (mode === "resumable") return void startResumable(message, args.wait_ms ?? 750);
      if (mode === "blocking") delete message.params.arguments.wait_mode;
    }
  }
  void forward(message);
});
lines.on("close", () => {
  for (const controller of requests.values()) controller.abort();
});
