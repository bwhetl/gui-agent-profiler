// 只处理已有工具结果的历史调用，原始模型事件仍由 DSH 留档。
export function repairToolHistory(messages) {
  if (!Array.isArray(messages)) return 0;
  const failed = new Set(messages.filter(m => m.role === "tool" && typeof m.content === "string"
    && /^Error:/i.test(m.content)).map(m => m.tool_call_id));
  let count = 0;
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    for (const call of message.tool_calls ?? []) {
      if (!failed.has(call.id) || typeof call.function?.arguments !== "string") continue;
      try {
        JSON.parse(call.function.arguments);
      } catch {
        call.function.arguments = "{}";
        count++;
      }
    }
  }
  return count;
}
