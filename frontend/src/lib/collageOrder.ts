// 拼图顺序的纯逻辑：拖拽与左右移都只是「把某一项挪到另一位」。
// 抽出来是为了脱离 DOM 单测——顺序错了成品就错了，不能只靠看着像。

/** 把 from 处的元素挪到 to 处（其余元素顺延）。越界或原地返回浅拷贝，不抛。 */
export function moveItem<T>(items: readonly T[], from: number, to: number): T[] {
  const next = [...items];
  if (from === to || from < 0 || to < 0 || from >= next.length || to >= next.length) return next;
  const [picked] = next.splice(from, 1);
  next.splice(to, 0, picked);
  return next;
}

/** 左右移一格；已在端点时保持原序（调用方据此禁用按钮）。 */
export function shiftItem<T>(items: readonly T[], index: number, delta: -1 | 1): T[] {
  return moveItem(items, index, index + delta);
}
