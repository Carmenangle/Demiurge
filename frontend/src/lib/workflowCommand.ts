const ACTION = "(?:运行|运转|执行|启动|提交)";
const WORKFLOW = "(?:这个|该|当前)?工作流";
const PREFIX = "(?:请|帮我|帮忙|麻烦|给我|现在|立刻|马上|直接|就|把|将)*";
const BLOCKED = /(?:如何|怎么|怎样|为什么|是否|能否|能不能|可以不可以|不要|别|无需|不需要|停止|取消|暂停|how\s+to|why|can\s+you|could\s+you)/;

export function isWorkflowRunRequest(text: string): boolean {
  const normalized = text.trim().toLowerCase().replace(/[\s，,。.!！?？;；、]/g, "");
  if (!normalized || BLOCKED.test(normalized)) return false;
  if (/^(?:please)?(?:run|execute|start|submit)(?:the|this|current)?workflow$/.test(normalized)) return true;
  return new RegExp(
    `^${PREFIX}(?:`
    + `(?:提交|发送|推送)(?:到|至|进)?${WORKFLOW}(?:并|然后|再|且|和)?${ACTION}?${WORKFLOW}?`
    + `|${ACTION}${WORKFLOW}`
    + `|${WORKFLOW}(?:提交|发送|推送)(?:并|然后|再|且|和)?${ACTION}?${WORKFLOW}?`
    + `)$`,
  ).test(normalized);
}
