// 只接入已核对的 DSH 决策循环。版本漂移时启动失败。
import { appendFileSync, existsSync, readFileSync, unlinkSync } from "node:fs";
import { registerHooks } from "node:module";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

import { repairToolHistory } from "./tool_history.mjs";

const directory = process.env.WAA_WIRE_DIR;
const journal = join(directory, "gate.jsonl");
const approval = join(directory, "permit");
const stop = join(directory, "stop");
const deadline = Number(process.env.WAA_DEADLINE_MS);
const requestTimeout = Number(process.env.WAA_MODEL_TIMEOUT_MS);

while (!existsSync(join(directory, "boot"))) {
  if (Date.now() >= deadline) process.exit(1);
  await sleep(20);
}
await import(process.env.WAA_WIRE_HOOK);

function log(event, step, extra = {}) {
  appendFileSync(journal, JSON.stringify({event, step, ...extra}) + "\n");
}

globalThis.waaBudgetGate = async function(step) {
  log("boundary", step);
  while (Date.now() < deadline && !existsSync(stop)) {
    if (existsSync(approval)) {
      unlinkSync(approval);
      return false;
    }
    await sleep(20);
  }
  return true;
};

registerHooks({
  load(url, context, nextLoad) {
    if (!url.endsWith("/@deepseek-ai/dsh-agent-loop/lib/index.js")) return nextLoad(url, context);
    let source = readFileSync(new URL(url), "utf8");
    const anchor = 'this.session.append("step/start", {';
    if (source.split(anchor).length !== 2) {
      throw new Error("Unexpected DSH decision loop");
    }
    source = source.replace(anchor, 'if (await globalThis.waaBudgetGate(step - 1)) { turnEnds = { kind: "completed" }; break; }\n' + anchor);
    log("hook_installed", 0);
    return { format: "module", shortCircuit: true, source };
  },
});

const fetchWithTrace = globalThis.fetch;
globalThis.fetch = function(input, init) {
  // 与历史 WAA wire hook 共用 fetch，以每个主模型请求的完整响应流为边界。
  if (typeof init?.body !== "string" || !init.body.includes('"model"')) {
    return fetchWithTrace(input, init);
  }
  const body = JSON.parse(init.body);
  if (Array.isArray(body.messages) && repairToolHistory(body.messages)) {
    init = {...init, body: JSON.stringify(body)};
  }
  const timeout = AbortSignal.timeout(Math.max(1, Math.min(requestTimeout, deadline - Date.now())));
  const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout;
  return fetchWithTrace(input, {...init, signal});
};
