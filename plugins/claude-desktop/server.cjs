"use strict";

const { createInterface } = require("node:readline");

const protocol = "2025-06-18";
const maxBytes = 256 * 1024;
const port = process.env.AETHER_DESKTOP_HUB_PORT || "8766";
const token = (process.env.AETHER_DESKTOP_HUB_TOKEN || "").trim();
const requests = new Map();
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });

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

async function readJson(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let length = 0;
  let text = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return JSON.parse(text + decoder.decode());
      length += value.byteLength;
      if (length > maxBytes) throw new RangeError("response too large");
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
  const timeout = setTimeout(() => controller.abort(), message.method === "tools/call" ? 240000 : 10000);
  timeout.unref();
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
    "MCP-Protocol-Version": protocol,
  };
  if (token) headers.Authorization = "Bearer " + token;
  try {
    const response = await fetch(`http://127.0.0.1:${port}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify(message),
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
    const result = await readJson(response);
    if (result?.jsonrpc !== "2.0" || result.id !== message.id ||
        (!Object.hasOwn(result, "result") && !Object.hasOwn(result, "error"))) {
      throw new Error("invalid Hub response");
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
