import { describe, expect, it } from "vitest";
import { applyNodePick, removeNodePick } from "./nodePickerGroups";

describe("第 139 刀：画布批量选节点累加逻辑", () => {
  it("multi 组按 id 去重累加", () => {
    let sel = applyNodePick({}, "input", { id: "5", title: "#5 输入" }, true);
    sel = applyNodePick(sel, "input", { id: "7", title: "#7 输入" }, true);
    sel = applyNodePick(sel, "input", { id: "5", title: "#5 输入" }, true);
    expect(sel.input.map((n) => n.id)).toEqual(["5", "7"]);
  });

  it("单选组整组替换（主输出）", () => {
    let sel = applyNodePick({}, "primary", { id: "23", title: "#23" }, false);
    sel = applyNodePick(sel, "primary", { id: "139", title: "#139" }, false);
    expect(sel.primary.map((n) => n.id)).toEqual(["139"]);
  });

  it("组互不干扰", () => {
    let sel = applyNodePick({}, "input", { id: "5", title: "#5" }, true);
    sel = applyNodePick(sel, "output", { id: "9", title: "#9" }, true);
    expect(sel.input.map((n) => n.id)).toEqual(["5"]);
    expect(sel.output.map((n) => n.id)).toEqual(["9"]);
  });

  it("移除已选节点", () => {
    let sel = applyNodePick({}, "input", { id: "5", title: "#5" }, true);
    sel = applyNodePick(sel, "input", { id: "7", title: "#7" }, true);
    sel = removeNodePick(sel, "input", "5");
    expect(sel.input.map((n) => n.id)).toEqual(["7"]);
    expect(removeNodePick(sel, "output", "5")).toBe(sel);
  });
});
