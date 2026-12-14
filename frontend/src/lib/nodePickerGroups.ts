// 第 139 刀：画布批量选节点的纯逻辑（从 NodePickerModal 拆出，便于单测）。
// 用户口径：替换输入/输出与主输出一次只能选一个、每选一个都要重新载入画布太浪费时间
// ⇒ 弹窗不关闭、按组累加，最后「完成」一次性提交。

export interface PickerNode {
  id: string;
  title: string;
}

export type PickerSelections = Record<string, PickerNode[]>;

/** 把一次长按选择并入某组：multi 组按 id 去重累加；单选组整组替换。 */
export function applyNodePick(
  sel: PickerSelections,
  key: string,
  node: PickerNode,
  multi: boolean,
): PickerSelections {
  const list = sel[key] ?? [];
  if (!multi) return { ...sel, [key]: [node] };
  if (list.some((item) => item.id === node.id)) return sel;
  return { ...sel, [key]: [...list, node] };
}

/** 从某组移除一个已选节点（chip ✕）。 */
export function removeNodePick(
  sel: PickerSelections,
  key: string,
  id: string,
): PickerSelections {
  const list = sel[key];
  if (!list) return sel;
  return { ...sel, [key]: list.filter((item) => item.id !== id) };
}
