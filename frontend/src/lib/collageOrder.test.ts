import { describe, expect, it } from "vitest";
import { moveItem, shiftItem } from "./collageOrder";

describe("collage order", () => {
  it("moves an item forward and backward without losing anyone", () => {
    expect(moveItem(["a", "b", "c"], 0, 2)).toEqual(["b", "c", "a"]);
    expect(moveItem(["a", "b", "c"], 2, 0)).toEqual(["c", "a", "b"]);
    expect(moveItem(["a", "b", "c", "d"], 1, 2)).toEqual(["a", "c", "b", "d"]);
  });

  it("returns the same order for no-op or out-of-range moves", () => {
    expect(moveItem(["a", "b"], 1, 1)).toEqual(["a", "b"]);
    expect(moveItem(["a", "b"], -1, 0)).toEqual(["a", "b"]);
    expect(moveItem(["a", "b"], 0, 5)).toEqual(["a", "b"]);
    expect(moveItem([], 0, 0)).toEqual([]);
  });

  it("never mutates the input array", () => {
    const src = ["a", "b", "c"];
    const out = moveItem(src, 0, 2);
    expect(src).toEqual(["a", "b", "c"]);
    expect(out).not.toBe(src);
  });

  it("shiftItem is bounded: the first/last item stays put", () => {
    expect(shiftItem(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
    expect(shiftItem(["a", "b", "c"], 2, 1)).toEqual(["a", "b", "c"]);
    expect(shiftItem(["a", "b", "c"], 1, 1)).toEqual(["a", "c", "b"]);
  });
});
