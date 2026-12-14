import { describe, expect, it } from "vitest";

import { noteCloudMoveShot, type CloudMoveRound } from "./cloudVideoNotice";

const base = {
  channel: "cloud",
  videoMode: "shots",
  hasTransitionPrompt: true,
  videoTemplateConfigured: true,
} as const;

describe("cloudVideoNotice（T13：云端 move 镜提示本轮聚合）", () => {
  it("同一分镜序列的 3 个 move 镜只出一条提示（乱序/非 move 镜不干扰）", () => {
    const rounds = new Map<string, CloudMoveRound>();
    const notices = [
      noteCloudMoveShot(rounds, { ...base, roundKey: "bot:seq", shotIndex: 4, shotTotal: 5, incomingShotType: "move" }),
      noteCloudMoveShot(rounds, { ...base, roundKey: "bot:seq", shotIndex: 1, shotTotal: 5 }),
      noteCloudMoveShot(rounds, { ...base, roundKey: "bot:seq", shotIndex: 2, shotTotal: 5, incomingShotType: "move" }),
      noteCloudMoveShot(rounds, { ...base, roundKey: "bot:seq", shotIndex: 0, shotTotal: 5, incomingShotType: "move" }),
      noteCloudMoveShot(rounds, { ...base, roundKey: "bot:seq", shotIndex: 3, shotTotal: 5 }),
    ];

    expect(notices.filter(Boolean)).toEqual([
      "本轮 3 个 move 镜走云端，双帧语义不支持（已按首帧单图提交）",
    ]);
    expect(rounds.size).toBe(0);
  });

  it("videoChannel 不是 cloud（ComfyUI 双帧可用）→ 不提示", () => {
    const rounds = new Map<string, CloudMoveRound>();
    const notices = [0, 1].map((shotIndex) => noteCloudMoveShot(rounds, {
      ...base, channel: undefined, roundKey: "bot:seq", shotIndex, shotTotal: 2,
      incomingShotType: "move",
    }));
    expect(notices).toEqual([null, null]);
  });

  it("没配视频模板 → 不提示（视频不会提交，提示会撒谎）", () => {
    const rounds = new Map<string, CloudMoveRound>();
    expect(noteCloudMoveShot(rounds, {
      ...base, videoTemplateConfigured: false, roundKey: "bot:seq", shotIndex: 0, shotTotal: 1,
      incomingShotType: "move",
    })).toBeNull();
  });

  it("未收齐整轮（seen < total）→ 不提前提示", () => {
    const rounds = new Map<string, CloudMoveRound>();
    expect(noteCloudMoveShot(rounds, {
      ...base, roundKey: "bot:seq", shotIndex: 0, shotTotal: 3, incomingShotType: "move",
    })).toBeNull();
    expect(rounds.get("bot:seq")?.moves).toBe(1);
  });

  it("两个分镜序列互不串：各自收齐各自结算", () => {
    const rounds = new Map<string, CloudMoveRound>();
    expect(noteCloudMoveShot(rounds, {
      ...base, roundKey: "bot:a", shotIndex: 0, shotTotal: 2, incomingShotType: "move",
    })).toBeNull();
    expect(noteCloudMoveShot(rounds, {
      ...base, roundKey: "bot:b", shotIndex: 0, shotTotal: 2,
    })).toBeNull();
    expect(noteCloudMoveShot(rounds, {
      ...base, roundKey: "bot:b", shotIndex: 1, shotTotal: 2, incomingShotType: "move",
    })).toBe("本轮 1 个 move 镜走云端，双帧语义不支持（已按首帧单图提交）");
    expect(noteCloudMoveShot(rounds, {
      ...base, roundKey: "bot:a", shotIndex: 1, shotTotal: 2,
    })).toBe("本轮 1 个 move 镜走云端，双帧语义不支持（已按首帧单图提交）");
  });

  it("非分镜序列（无 shotSequenceId / 非 shots）→ 不累计", () => {
    const rounds = new Map<string, CloudMoveRound>();
    expect(noteCloudMoveShot(rounds, {
      ...base, roundKey: "", shotIndex: 0, shotTotal: 1, incomingShotType: "move",
    })).toBeNull();
    expect(noteCloudMoveShot(rounds, {
      ...base, videoMode: "firstlast", roundKey: "bot:seq", shotIndex: 0, shotTotal: 1,
      incomingShotType: "move",
    })).toBeNull();
    expect(rounds.size).toBe(0);
  });
});
