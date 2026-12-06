import assert from "node:assert/strict";
import test from "node:test";
import {repairToolHistory} from "./tool_history.mjs";

test("只修复已有错误回执的畸形参数并保留对应关系", () => {
  const args = ["{}", JSON.stringify("{}"), '{"box_px":1,2,3,4', "partial"];
  const calls = args.map((value, i) => ({id: String(i), function: {name: "inspect", arguments: value}}));
  const replies = calls.map(({id}) => ({role: "tool", tool_call_id: id, content: id === "3" ? "ok" : "Error: invalid"}));
  const history = [{role: "assistant", tool_calls: calls}, ...replies];
  assert.equal(repairToolHistory(history), 1);
  assert.deepEqual(calls.map(call => call.function.arguments), [args[0], args[1], "{}", args[3]]);
  assert.deepEqual(calls.map(call => call.id), replies.map(msg => msg.tool_call_id));
  assert.equal(repairToolHistory(history), 0);
});
