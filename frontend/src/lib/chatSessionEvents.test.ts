import { describe, expect, it } from "vitest";

import { decodeChatStreamEvent, type ChatStreamEvent } from "../api/chatStreamProtocol";
import type { ChatMessage } from "../types/chat";
import {
  appendAudioSlot, appendImageSlot, appendTransitionSlot, appendUnknownMessages, appendVideoSlotAfter, applyInterruptedStop, bindMediaSlotPrompt, dedupeSlotParts, dropMediaSlot, markMediaSlotFailed, markMediaSlotKind, overrideRetryPrompt, pickFreshAssistantMedia, pruneUnsubmittedMediaSlots, reduceChatStreamEvent, resetMediaSlotForRetry, resolveMediaSlot, retryPromptText,
  restoreSubmittedMediaSlots, upsertMessages,
} from "./chatSessionEvents";

const base = (): ChatMessage[] => [
  { id: "bot", role: "assistant", text: "" },
  { id: "user", role: "user", text: "需求" },
];

describe("reduceChatStreamEvent", () => {
  it("trace 与 delta 分别落「执行过程」面板与正文（trace 不污染最终正文）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "trace", text: "主管选择 image" });
    messages = reduceChatStreamEvent(messages, "bot", { type: "delta", text: "完成" });

    expect(messages[0].agentTrace).toEqual([{ text: "主管选择 image" }]);
    expect(messages[0].text).toBe("完成");
  });
  it("trace 过程行在 replace 后保留，供完成后回看（2026-09-03 可视化改进）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "trace", text: "🤔 模型正在思考…" });
    messages = reduceChatStreamEvent(messages, "bot", { type: "trace", text: "🧩 回填 14 个套装提示词" });
    expect(messages[0].text).toBe(""); // 过程行不进入正文
    messages = reduceChatStreamEvent(messages, "bot", { type: "replace", text: "📋 已编译计划…" });

    expect(messages[0].text).toBe("📋 已编译计划…");
    expect(messages[0].agentTrace).toEqual([
      { text: "🤔 模型正在思考…" },
      { text: "🧩 回填 14 个套装提示词" },
    ]);
    expect(messages[0].thinking).toBeUndefined();
  });
  it("thinking 增量进思考面板字段，正文不受影响", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "delta", text: "正文开头" });
    messages = reduceChatStreamEvent(messages, "bot", { type: "thinking", text: "先推演" });
    messages = reduceChatStreamEvent(messages, "bot", { type: "thinking", text: "再落笔" });

    expect(messages[0].thinking).toBe("先推演再落笔");
    expect(messages[0].text).toBe("正文开头");
  });
  it("用最终清洗正文替换流式预览", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "delta", text: "原始流" });
    messages = reduceChatStreamEvent(messages, "bot", { type: "replace", text: "最终正文" });

    expect(messages[0].text).toBe("最终正文");
    expect(messages[0].parts).toBeUndefined();
  });
  it("artifacts 挂到当前 assistant 消息，replace 后仍叠加且快照可恢复（2026-09-08）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "replace", text: "合集卡已完成" });
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "artifacts",
      items: [
        { kind: "card", name: "角色主卡 · 青梧与晚风", path: "D:/w/青梧与晚风/card.json", size: 85764 },
        { kind: "worldbook", name: "世界书 · 青梧与晚风", path: "D:/w/青梧与晚风/worldbook.json", size: 82474 },
      ],
    });
    // 再叠加一批：不覆盖而是累积（多轮落盘的产物都展示）
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "artifacts",
      items: [{ kind: "worldbook", name: "世界书 · 续写", path: "D:/w/青梧与晚风/worldbook.json", size: 10 }],
    });

    expect(messages[0].text).toBe("合集卡已完成");
    expect(messages[0].artifacts).toHaveLength(3);
    expect(messages[0].artifacts![0].kind).toBe("card");
    // 只影响 bot 消息：user 消息不带 artifacts
    expect(messages[1].artifacts).toBeUndefined();
  });

  it("upserts media by the protocol event id", () => {
    let messages = reduceChatStreamEvent(base(), "bot", {
      type: "image", url: "local://first", id: "image-1",
    });
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "image", url: "local://updated", id: "image-1",
    });

    expect(messages.filter((message) => message.id === "image-1")).toHaveLength(1);
    expect(messages.find((message) => message.id === "image-1")?.image).toBe("local://updated");
  });

  it("applies approval updates through one reducer", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "", promptApproval: {
        id: "approval-1", messageId: "bot", kind: "image", status: "pending",
        prompt: "old", originalPrompt: "old",
      },
    }];

    const messages = reduceChatStreamEvent(current, "bot", {
      type: "approval",
      approval: {
        id: "approval-1", messageId: "bot", kind: "image", status: "cancelled",
        prompt: "old", originalPrompt: "old",
      },
    });

    expect(messages[0].promptApproval?.status).toBe("cancelled");
  });

  it("按事件顺序形成文本—插槽—文本 parts", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "delta", text: "高潮段落。" });
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "illustrate_request", prompt: "1girl", motion: 0, actors: [], id: "slot-1",
    });
    messages = reduceChatStreamEvent(messages, "bot", { type: "delta", text: "\n后续段落。" });

    expect(messages[0].text).toBe("高潮段落。\n后续段落。");
    expect(messages[0].parts).toEqual([
      { type: "text", text: "高潮段落。" },
      { type: "media-slot", slotId: "slot-1", status: "pending" },
      { type: "text", text: "\n后续段落。" },
    ]);
  });

  it("场景联动事件将房间参考与镜头序号解码到原位视频槽", () => {
    const event = decodeChatStreamEvent({
      protocol: "laf-chat-stream", version: 1, type: "illustrate_request",
      data: {
        id: "clip-1", prompt: "图片1=厨房", motion: 0, actors: [],
        scene_spec: { scene_linked: true }, video_mode: "shots",
        shot_sequence_id: "story-sequence", shot_index: 1, shot_total: 3,
        shot_scene_reference: { kind: "scene", name: "kitchen", status: "skipped", image_path: "rooms/kitchen.png" },
      },
    });
    expect(event).toMatchObject({ shotSceneReference: { image_path: "rooms/kitchen.png" } });
    const messages = reduceChatStreamEvent(base(), "bot", event);
    expect(messages[0].parts).toMatchObject([{
      type: "media-slot", kind: "video", slotId: "clip-1", shotSequenceId: "story-sequence", shotIndex: 1, shotTotal: 3,
    }]);
  });

  it("illustrate_request 携带 lastFrameDesc → 槽位存储并随视频完成保留（V1.5/B2 尾帧反查数据源）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", {
      type: "illustrate_request", prompt: "p", motion: 3, actors: [], id: "slot-1",
      videoMode: "firstlast", lastFrameDesc: "三人举杯同框，温情对视",
    });
    const slot = messages[0].parts?.[0];
    expect(slot).toMatchObject({
      type: "media-slot", slotId: "slot-1", status: "pending",
      lastFrameDesc: "三人举杯同框，温情对视",
    });

    // 视频完成后槽位升级为 video，lastFrameDesc 保留（供下一楼层 resolvePrevTailDesc 反查）
    const ready = resolveMediaSlot(messages, "bot", "slot-1", "local://v.mp4", "video");
    expect(ready[0].parts?.[0]).toEqual({
      type: "video", url: "local://v.mp4", slotId: "slot-1", status: "ready",
      lastFrameDesc: "三人举杯同框，温情对视",
    });
  });

  it("illustrate_request 携带 lastFrameUrl → 槽位存储并随完成保留（V1.5/F3 尾帧图地址反查数据源）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", {
      type: "illustrate_request", prompt: "p", motion: 3, actors: [], id: "slot-1",
      videoMode: "firstlast", lastFrameDesc: "三人举杯同框", lastFrameUrl: "local://last-frame.png",
    });
    const slot = messages[0].parts?.[0];
    expect(slot).toMatchObject({
      type: "media-slot", slotId: "slot-1", status: "pending",
      lastFrameDesc: "三人举杯同框",
      lastFrameUrl: "local://last-frame.png",
    });

    // 视频完成后 lastFrameUrl 保留（供下一楼层转场视频 image 输入反查）
    const ready = resolveMediaSlot(messages, "bot", "slot-1", "local://v.mp4", "video");
    expect(ready[0].parts?.[0]).toEqual({
      type: "video", url: "local://v.mp4", slotId: "slot-1", status: "ready",
      lastFrameDesc: "三人举杯同框",
      lastFrameUrl: "local://last-frame.png",
    });
  });

  it("illustrate_request 携带 videoPrompt → 槽位存储并随完成保留（V1.5 默认开放测试点）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", {
      type: "illustrate_request", prompt: "p", motion: 3, actors: [], id: "slot-1",
      videoPrompt: "使用视频模型生成，15 seconds。\n\n[动作]：挥拳；丝滑运镜。",
    });
    expect(messages[0].parts?.[0]).toMatchObject({
      type: "media-slot", slotId: "slot-1", status: "pending",
      videoPrompt: "使用视频模型生成，15 seconds。\n\n[动作]：挥拳；丝滑运镜。",
    });
    // 完成后保留（无视频模板/模型也能在槽上看到提示词，供测试核对）
    const ready = resolveMediaSlot(messages, "bot", "slot-1", "local://v.mp4", "video");
    expect(ready[0].parts?.[0]).toEqual({
      type: "video", url: "local://v.mp4", slotId: "slot-1", status: "ready",
      videoPrompt: "使用视频模型生成，15 seconds。\n\n[动作]：挥拳；丝滑运镜。",
    });
  });

  it("illustrate_request 携带 videoParams → 槽位存储并随完成保留（V1.5 参数上传核对）", () => {
    let messages = reduceChatStreamEvent(base(), "bot", {
      type: "illustrate_request", prompt: "p", motion: 3, actors: [], id: "slot-1",
      videoParams: {
        mode: "climax", model: "", size: "1280x720", endpoint: "",
        images: [], reference_binding: {}, warnings: ["缺高潮参考图"],
      },
    });
    expect(messages[0].parts?.[0]).toMatchObject({
      type: "media-slot", slotId: "slot-1", status: "pending",
      videoParams: { mode: "climax", size: "1280x720", warnings: ["缺高潮参考图"] },
    });
    const ready = resolveMediaSlot(messages, "bot", "slot-1", "local://v.mp4", "video");
    expect(ready[0].parts?.[0]).toEqual({
      type: "video", url: "local://v.mp4", slotId: "slot-1", status: "ready",
      videoParams: {
        mode: "climax", model: "", size: "1280x720", endpoint: "",
        images: [], reference_binding: {}, warnings: ["缺高潮参考图"],
      },
    });
  });

  it("按最终正文偏移插入流式插画槽", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "replace", text: "高潮段落。后续段落。" });
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "illustrate_request", prompt: "p", motion: 0, actors: [], id: "slot-1", offset: 5,
    });

    expect(messages[0].parts).toEqual([
      { type: "text", text: "高潮段落。" },
      { type: "media-slot", slotId: "slot-1", status: "pending" },
      { type: "text", text: "后续段落。" },
    ]);
  });

  it("插画槽位总在高潮画面文段的下一行", () => {
    let messages = reduceChatStreamEvent(base(), "bot", {
      type: "replace", text: "高潮画面。\n\n后续段落。",
    });
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "illustrate_request", prompt: "p", motion: 0, actors: [], id: "slot-1", offset: 5,
    });

    expect(messages[0].parts).toEqual([
      { type: "text", text: "高潮画面。" },
      { type: "media-slot", slotId: "slot-1", status: "pending" },
      { type: "text", text: "\n\n后续段落。" },
    ]);
  });

  it("已有 parts 时插画槽仍按 offset 定位插入而非 append 末尾（多插画）", () => {
    // 2026-09-01：旧逻辑 `!message.parts` 时才对 text 切分，parts 已存在（第一个槽
    // 已插入）时第二个槽恒 append 末尾 → 多插画时后续图全落到消息尾。改为按 text
    // 对应 offset 位置插入，保留已有槽与顺序。
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "开篇。高潮画面句。收束。", parts: [
        { type: "text", text: "开篇。" },
        { type: "media-slot", slotId: "slot-1", status: "pending" },
        { type: "text", text: "高潮画面句。收束。" },
      ],
    }];
    const next = reduceChatStreamEvent(current, "bot", {
      type: "illustrate_request", prompt: "p", motion: 0, actors: [], id: "slot-2", offset: 9,
    });

    // offset 9 = 「开篇。」(3) + 「高潮画面句。」(6) → 槽2 插在高潮句后、收束句前
    expect(next[0].parts).toEqual([
      { type: "text", text: "开篇。" },
      { type: "media-slot", slotId: "slot-1", status: "pending" },
      { type: "text", text: "高潮画面句。" },
      { type: "media-slot", slotId: "slot-2", status: "pending" },
      { type: "text", text: "收束。" },
    ]);
  });

  it("重复插画事件遇到同slot已完成图片时不得追加第二个pending槽", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "正文", parts: [
        { type: "text", text: "正文" },
        { type: "image", url: "local://done", slotId: "slot-1", status: "ready" },
      ],
    }];
    const next = reduceChatStreamEvent(current, "bot", {
      type: "illustrate_request", prompt: "p", motion: 0, actors: [], id: "slot-1",
    });
    expect(next).toEqual(current);
  });

  it("图片完成后原位替换，失败时删除slot并保留正文", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "前文后文", parts: [
        { type: "text", text: "前文" },
        { type: "media-slot", slotId: "slot-1", status: "pending" },
        { type: "text", text: "后文" },
      ],
    }];
    const ready = resolveMediaSlot(current, "bot", "slot-1", "local://image", "image");
    expect(ready[0].parts?.[1]).toEqual({
      type: "image", url: "local://image", slotId: "slot-1", status: "ready",
    });
    const failed = dropMediaSlot(current, "bot", "slot-1");
    expect(failed[0].parts).toEqual([{ type: "text", text: "前文后文" }]);
  });

  it("音频槽完成后保留角色名/序号/总数（分条气泡标签不丢）", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "正文", parts: [
        { type: "media-slot", slotId: "audio-1", status: "pending", kind: "audio", speaker: "阿尼玛", seq: 2, total: 3 },
      ],
    }];
    const ready = resolveMediaSlot(current, "bot", "audio-1", "local://a.wav", "audio");
    expect(ready[0].parts?.[0]).toEqual({
      type: "audio", url: "local://a.wav", slotId: "audio-1", status: "ready",
      kind: "audio", speaker: "阿尼玛", seq: 2, total: 3,
    });
    // 普通图片/视频槽不受影响：不注入音频元数据
    const img = resolveMediaSlot([{
      id: "bot", role: "assistant", text: "正文", parts: [
        { type: "media-slot", slotId: "slot-1", status: "pending" },
      ],
    }], "bot", "slot-1", "local://a.png", "image");
    expect(img[0].parts?.[0]).toEqual({
      type: "image", url: "local://a.png", slotId: "slot-1", status: "ready",
    });
  });

  it("音频槽追加时保留正文（纯文本消息先转 text part）", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "她低声道：「我认输。」",
    }];
    const next = appendAudioSlot(current, "bot", "audio-0", "苏映晚", 1, 2);
    expect(next[0].parts).toEqual([
      { type: "text", text: "她低声道：「我认输。」" },
      { type: "media-slot", slotId: "audio-0", status: "pending",
        kind: "audio", speaker: "苏映晚", seq: 1, total: 2 },
    ]);
    // 幂等：同 slot 不重复追加
    const again = appendAudioSlot(next, "bot", "audio-0", "苏映晚", 1, 2);
    expect(again[0].parts).toHaveLength(2);
    // 已有 parts 的消息（如同轮已插画）在末尾追加，不动已有内容
    const withParts = appendAudioSlot([{
      id: "bot", role: "assistant", text: "正文",
      parts: [{ type: "image", url: "local://img", slotId: "img-1", status: "ready" }],
    }], "bot", "audio-0", "苏映晚", 1, 2);
    expect(withParts[0].parts).toHaveLength(2);
    expect(withParts[0].parts?.[0]).toEqual({
      type: "image", url: "local://img", slotId: "img-1", status: "ready",
    });
  });

  it("重新生图按相同slot替换已有图片且不追加消息", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "前文后文", parts: [
        { type: "text", text: "前文" },
        { type: "image", url: "local://old", slotId: "slot-1", status: "ready" },
        { type: "text", text: "后文" },
      ],
    }];

    const ready = resolveMediaSlot(current, "bot", "slot-1", "local://new", "image");

    expect(ready).toHaveLength(1);
    expect(ready[0].parts?.[1]).toEqual({
      type: "image", url: "local://new", slotId: "slot-1", status: "ready",
    });
  });

  it("仅有失败slot时移除parts", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "正文", parts: [
        { type: "media-slot", slotId: "slot-1", status: "pending" },
      ],
    }];

    expect(dropMediaSlot(current, "bot", "slot-1")[0].parts).toBeUndefined();
  });

  it("刷新恢复时先用本地任务补回prompt_id，再删除真正的预提交孤儿槽", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "前文后文", parts: [
        { type: "text", text: "前文" },
        { type: "media-slot", slotId: "orphan", status: "pending" },
        { type: "text", text: "后文" },
        { type: "media-slot", slotId: "submitted", status: "pending", promptId: "prompt-1" },
      ],
    }];

    const restored = restoreSubmittedMediaSlots(current, [{
      prompt_id: "prompt-local", createdAt: 1,
      target: { messageId: "bot", slotId: "orphan", background: true },
    }]);
    const result = pruneUnsubmittedMediaSlots(restored);

    expect(result.removed).toEqual([]);
    expect(result.messages[0].parts).toEqual([
      { type: "text", text: "前文" },
      { type: "media-slot", slotId: "orphan", status: "pending", promptId: "prompt-local" },
      { type: "text", text: "后文" },
      { type: "media-slot", slotId: "submitted", status: "pending", promptId: "prompt-1" },
    ]);
  });
});

describe("appendTransitionSlot（W3 转场视频槽）", () => {
  it("在同消息末尾追加 kind=video 的 pending 槽，保留正片槽独立 slotId", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "", parts: [
        { type: "media-slot", slotId: "main", status: "pending" },
      ],
    }];

    const transitionParams = {
      mode: "transition" as const, model: "", size: "1280x720", endpoint: "",
      images: [], reference_binding: {}, warnings: [],
    };
    const withTransition = appendTransitionSlot(
      current, "bot", "main:transition", "转场分镜提示词", transitionParams,
    );

    expect(withTransition[0].parts).toHaveLength(2);
    expect(withTransition[0].parts?.[1]).toEqual({
      type: "media-slot", slotId: "main:transition", status: "pending",
      kind: "video", videoPrompt: "转场分镜提示词", videoParams: transitionParams,
    });
  });

  it("同 slotId 重复追加幂等（不去重外不重复插入）", () => {
    const current: ChatMessage[] = [{ id: "bot", role: "assistant", text: "" }];
    const once = appendTransitionSlot(current, "bot", "main:transition", "转场");
    const twice = appendTransitionSlot(once, "bot", "main:transition", "转场");
    expect(twice[0].parts).toHaveLength(1);
  });
});

describe("appendImageSlot（首尾帧副槽）", () => {
  it("在同消息末尾追加 kind=image 的 pending 槽，提示词随槽保留", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "", parts: [
        { type: "media-slot", slotId: "main", status: "pending" },
      ],
    }];
    const withLast = appendImageSlot(current, "bot", "main:last", "尾帧画面描述");
    expect(withLast[0].parts).toHaveLength(2);
    expect(withLast[0].parts?.[1]).toEqual({
      type: "media-slot", slotId: "main:last", status: "pending",
      kind: "image", videoPrompt: "尾帧画面描述",
    });
  });

  it("同 slotId 重复追加幂等", () => {
    const current: ChatMessage[] = [{ id: "bot", role: "assistant", text: "" }];
    const once = appendImageSlot(current, "bot", "main:last", "尾帧");
    const twice = appendImageSlot(once, "bot", "main:last", "尾帧");
    expect(twice[0].parts).toHaveLength(1);
  });

  it('at="start" 按「首段末」切进正文（第 34 刀：首帧图在第一段下方）', () => {
    const text = "第一段正文。\n\n第二段正文。";
    const current: ChatMessage[] = [{ id: "bot", role: "assistant", text }];
    const withFirst = appendImageSlot(current, "bot", "main:first", "首帧画面", "start");
    expect(withFirst[0].parts).toEqual([
      { type: "text", text: "第一段正文。" },
      { type: "media-slot", slotId: "main:first", status: "pending",
        kind: "image", videoPrompt: "首帧画面" },
      { type: "text", text: "\n\n第二段正文。" },
    ]);
  });

  it("纯文本消息先转 text part 保留正文再追加槽", () => {
    const current: ChatMessage[] = [{ id: "bot", role: "assistant", text: "正文" }];
    const withSlot = appendImageSlot(current, "bot", "main:last");
    expect(withSlot[0].parts).toEqual([
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "main:last", status: "pending", kind: "image" },
    ]);
  });
});

// 2026-10-31 用户定案：高潮点「一张图 + 一个视频」，两个提示词都要能各自重新生成，
// 原话「对应视频的槽位就在图片下方就行」⇒ 视频槽插在主图槽**紧后方**（锚点段后面
// 可能还有正文尾段，落末尾就看不到「图下即视频」）。
describe("appendVideoSlotAfter（高潮点视频副槽）", () => {
  it("紧邻主图槽插入：不落到消息末尾，正文尾段仍在视频之后", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "", parts: [
        { type: "text", text: "高潮段正文。" },
        { type: "media-slot", slotId: "main", status: "pending", kind: "image" },
        { type: "text", text: "\n\n尾声正文。" },
      ],
    }];
    const withVideo = appendVideoSlotAfter(current, "bot", "main:video", "main", "视频提示词");
    expect(withVideo[0].parts?.map((part) => part.slotId ?? part.type)).toEqual([
      "text", "main", "main:video", "text",
    ]);
    expect(withVideo[0].parts?.[2]).toEqual({
      type: "media-slot", slotId: "main:video", status: "pending",
      kind: "video", videoPrompt: "视频提示词",
    });
  });

  it("带 videoParams 时随槽保留（时长等口径重试可逐字复用）", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "", parts: [
        { type: "media-slot", slotId: "main", status: "pending", kind: "image" },
      ],
    }];
    const params = {
      mode: "climax" as const, model: "", size: "864x1536", endpoint: "",
      images: [], reference_binding: {}, warnings: [], duration: 6,
    };
    const withVideo = appendVideoSlotAfter(current, "bot", "main:video", "main", "视频提示词", params);
    expect(withVideo[0].parts?.[1]).toMatchObject({ kind: "video", videoParams: params });
  });

  it("找不到锚点槽（异常态）退回末尾，绝不丢槽", () => {
    const current: ChatMessage[] = [{
      id: "bot", role: "assistant", text: "", parts: [
        { type: "media-slot", slotId: "other", status: "pending", kind: "image" },
      ],
    }];
    const withVideo = appendVideoSlotAfter(current, "bot", "main:video", "main", "视频提示词");
    expect(withVideo[0].parts).toHaveLength(2);
    expect(withVideo[0].parts?.[1]).toMatchObject({ slotId: "main:video", kind: "video" });
  });

  it("同 slotId 重复插入幂等（链上重入不产生第二个视频槽）", () => {
    const current: ChatMessage[] = [{ id: "bot", role: "assistant", text: "" }];
    const once = appendVideoSlotAfter(current, "bot", "main:video", "main", "视频");
    const twice = appendVideoSlotAfter(once, "bot", "main:video", "main", "视频");
    expect(twice[0].parts).toHaveLength(1);
  });

  it("只改目标消息，别的楼层不动", () => {
    const current: ChatMessage[] = [
      { id: "bot", role: "assistant", text: "", parts: [
        { type: "media-slot", slotId: "main", status: "pending", kind: "image" },
      ] },
      { id: "bot2", role: "assistant", text: "", parts: [
        { type: "media-slot", slotId: "main", status: "pending", kind: "image" },
      ] },
    ];
    const withVideo = appendVideoSlotAfter(current, "bot", "main:video", "main", "视频");
    expect(withVideo[0].parts).toHaveLength(2);
    expect(withVideo[1].parts).toHaveLength(1);
  });
});

// 建槽时还不知本次出图还是出视频（由插画链按 smartVideo+后端视频成稿+模板判），
// 楼层文案此前恒写「插画」⇒ 视频槽失败显示「插画生成失败」（2026-10-31 实锤）。
describe("markMediaSlotKind（主槽媒体类型标注）", () => {
  const messages: ChatMessage[] = [{
    id: "bot", role: "assistant", text: "", parts: [
      { type: "media-slot", slotId: "s1", status: "pending", kind: "image" },
      { type: "text", text: "正文" },
    ],
  }];

  it("把主槽标成 video，其余 part 原样", () => {
    const next = markMediaSlotKind(messages, "bot", "s1", "video");
    expect(next[0].parts?.[0]).toMatchObject({ slotId: "s1", kind: "video" });
    expect(next[0].parts?.[1]).toEqual({ type: "text", text: "正文" });
  });

  it("槽不存在时整条消息引用不变（不新建槽、不抛）", () => {
    const next = markMediaSlotKind(messages, "bot", "ghost", "video");
    expect(next[0].parts).toEqual(messages[0].parts);
  });
});

// 第 34 刀：首尾帧＝**固定落点**（用户规格「第一张图在第一段下方、最后一张图在最后一段下方」）。
// 落点由调用方（useChatSession，能拿到 preset）用与插画链同一套纯函数解析后经 placement 传入；
// 高潮点（无 placement）逐字沿用后端 anchor_offset，不受本刀影响。
describe("第 34 刀 首尾帧固定落点（reducer 接线）", () => {
  const text = "第一段正文。\n\n第二段正文。";
  const current = (): ChatMessage[] => [{ id: "bot", role: "assistant", text }];
  const firstFrameEvent = (
    extra: Partial<Extract<ChatStreamEvent, { type: "illustrate_request" }>> = {},
  ): ChatStreamEvent => ({
    type: "illustrate_request", prompt: "p", motion: 0, actors: [], id: "slot-1",
    offset: 3, transition: "regenerate", firstFrameDesc: "首帧", lastFrameDesc: "尾帧",
    ...extra,
  });

  it("高潮点无 placement：落点逐字沿用 event.offset（本刀零影响）", () => {
    const out = reduceChatStreamEvent(current(), "bot", firstFrameEvent());
    expect(out[0].parts).toEqual([
      { type: "text", text: "第一段" },
      { type: "media-slot", slotId: "slot-1", status: "pending", lastFrameDesc: "尾帧" },
      { type: "text", text: "正文。\n\n第二段正文。" },
    ]);
  });

  it("placement 显式 false：同样沿用 event.offset（不得顺手改判）", () => {
    const out = reduceChatStreamEvent(current(), "bot", firstFrameEvent(), { firstlast: false });
    expect(out[0].parts?.[0]).toEqual({ type: "text", text: "第一段" });
    expect(out[0].parts?.[1]).toEqual({
      type: "media-slot", slotId: "slot-1", status: "pending", lastFrameDesc: "尾帧",
    });
  });

  it("视频模式（event.videoMode=firstlast）：主槽＝正片 ⇒ 末段末", () => {
    const out = reduceChatStreamEvent(current(), "bot", firstFrameEvent({
      videoMode: "firstlast", videoPrompt: "视频提示词",
    }));
    expect(out[0].parts).toEqual([
      { type: "text", text: "第一段正文。\n\n第二段正文。" },
      { type: "media-slot", slotId: "slot-1", status: "pending",
        lastFrameDesc: "尾帧", videoPrompt: "视频提示词" },
    ]);
  });

  it("独立图片模式（事件不带 video_mode，靠 placement）：首帧新图 ⇒ 首段末", () => {
    const out = reduceChatStreamEvent(current(), "bot", firstFrameEvent(), { firstlast: true });
    expect(out[0].parts).toEqual([
      { type: "text", text: "第一段正文。" },
      { type: "media-slot", slotId: "slot-1", status: "pending", lastFrameDesc: "尾帧" },
      { type: "text", text: "\n\n第二段正文。" },
    ]);
  });

  it("独立图片模式 + reuse（主槽＝尾帧新图）⇒ 末段末", () => {
    // reuse 生效前提：能反查到「上尾帧图」（resolvePrevTailDesc 扫最近一条 ready 视频槽）。
    const withPrev: ChatMessage[] = [
      { id: "prev", role: "assistant", text: "", parts: [
        { type: "video", url: "local://prev.mp4", slotId: "prev", status: "ready",
          lastFrameDesc: "上尾帧", lastFrameUrl: "local://prev-tail.png" },
      ] },
      ...current(),
    ];
    const out = reduceChatStreamEvent(
      withPrev, "bot", firstFrameEvent({ transition: "reuse" }), { firstlast: true },
    );
    expect(out[1].parts).toEqual([
      { type: "text", text: "第一段正文。\n\n第二段正文。" },
      { type: "media-slot", slotId: "slot-1", status: "pending", lastFrameDesc: "尾帧" },
    ]);
  });

  // 第 74 刀（2026-10-31 首尾帧多批次）：固定落点是为「一个楼层两帧画面」设计的，
  // N 张批次图套上去会全叠在同一处 ⇒ 批次图（batch_index>0）一律落自己的 anchor_offset。
  it("批次图（batchIndex>0）落自己的锚点，不吃首尾帧固定落点", () => {
    const out = reduceChatStreamEvent(current(), "bot", firstFrameEvent({
      videoMode: "firstlast", batchIndex: 1, offset: 8, id: "slot-2",
    }), { firstlast: true });
    // offset 8 = 第二段开头（\n\n 之后）；固定落点会是末段末（14）⇒ 两者可分辨
    expect(out[0].parts).toEqual([
      { type: "text", text: "第一段正文。\n\n" },
      { type: "media-slot", slotId: "slot-2", status: "pending", lastFrameDesc: "尾帧" },
      { type: "text", text: "第二段正文。" },
    ]);
  });

  it("batchIndex 缺省/0 仍走固定落点（主槽零回归）", () => {
    for (const batchIndex of [undefined, 0]) {
      const out = reduceChatStreamEvent(current(), "bot", firstFrameEvent({
        videoMode: "firstlast", batchIndex,
      }), { firstlast: true });
      expect(out[0].parts?.[0]).toEqual({ type: "text", text: "第一段正文。\n\n第二段正文。" });
      expect(out[0].parts?.[1]).toMatchObject({ type: "media-slot", slotId: "slot-1" });
    }
  });

  it("两张批次图各按自己的偏移 ⇒ 两个槽不叠放", () => {
    let out = reduceChatStreamEvent(current(), "bot", firstFrameEvent({
      videoMode: "firstlast", batchIndex: 1, offset: 8, id: "slot-b1",
    }), { firstlast: true });
    out = reduceChatStreamEvent(out, "bot", firstFrameEvent({
      videoMode: "firstlast", batchIndex: 2, offset: 6, id: "slot-b2",
    }), { firstlast: true });
    const slots = (out[0].parts || []).filter((p) => p.type === "media-slot");
    expect(slots.map((p) => p.slotId)).toEqual(["slot-b2", "slot-b1"]);
    expect(out[0].parts).toEqual([
      { type: "text", text: "第一段正文。" },
      { type: "media-slot", slotId: "slot-b2", status: "pending", lastFrameDesc: "尾帧" },
      { type: "text", text: "\n\n" },
      { type: "media-slot", slotId: "slot-b1", status: "pending", lastFrameDesc: "尾帧" },
      { type: "text", text: "第二段正文。" },
    ]);
  });
});

describe("markMediaSlotFailed（2026-08-29 失败槽保留+重新生成）", () => {
  it("标记失败并保留重试快照与正文", () => {
    const messages: ChatMessage[] = [{ id: "bot", role: "assistant", text: "", parts: [
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "s1", status: "pending", kind: "image" },
    ] }];
    const next = markMediaSlotFailed(messages, "bot", "s1", "frame_gen", "首帧生图失败：队列未运转", ["p", 0]);
    const parts = next[0].parts!;
    expect(parts[0].type).toBe("text");           // 正文保留
    const slot = parts[1];
    expect(slot.status).toBe("failed");
    expect(slot.error).toBe("[frame_gen] 首帧生图失败：队列未运转");
    expect((slot as { retryArgs?: unknown[] }).retryArgs).toEqual(["p", 0]);
  });

  it("槽不存在时补一条 failed 槽（第 137 刀：失败绝不静默消失）", () => {
    // 真机实锤：插画链与流事件并发，标记落地时槽可能还没进布局 ⇒ 旧实现 index===-1
    // 直接 return message，失败被静默吞掉，楼层永久停在「插画生成中…」或什么都没有。
    const messages: ChatMessage[] = [{ id: "bot", role: "assistant", text: "正文" }];
    const next = markMediaSlotFailed(messages, "bot", "ghost", "prompt_only", "试跑", ["p", 0]);
    const parts = next[0].parts!;
    expect(parts[0]).toEqual({ type: "text", text: "正文" });
    expect(parts[1]).toMatchObject({
      type: "media-slot", slotId: "ghost", status: "failed", kind: "image",
      error: "[prompt_only] 试跑", retryArgs: ["p", 0],
    });
  });

  it("同一 slotId 已有成品：失败不得覆盖成品，也不追加重复槽（2026-11-23）", () => {
    const messages: ChatMessage[] = [{ id: "bot", role: "assistant", text: "", parts: [
      { type: "text", text: "正文" },
      { type: "image", slotId: "s1", status: "ready", url: "/img.png" },
    ] }];
    const next = markMediaSlotFailed(messages, "bot", "s1", "prompt_only", "试跑", { prompt: "P" });
    const parts = next[0].parts!;
    expect(parts).toHaveLength(2);
    expect(parts[1]).toMatchObject({ type: "image", status: "ready", url: "/img.png" });
    expect((parts[1] as { error?: string }).error).toBeUndefined();
  });

  it("已有成品且历史遗留同槽失败槽：失败标记顺手清掉重复（2026-11-23）", () => {
    const messages: ChatMessage[] = [{ id: "bot", role: "assistant", text: "", parts: [
      { type: "image", slotId: "s1", status: "ready", url: "/img.png" },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[旧] 失败" },
    ] }];
    const next = markMediaSlotFailed(messages, "bot", "s1", "prompt_only", "试跑", { prompt: "P" });
    expect(next[0].parts).toEqual([
      { type: "image", slotId: "s1", status: "ready", url: "/img.png" },
    ]);
  });

  it("已产生的同 slotId 重复槽只保留一条，且保留已有快照（2026-11-23）", () => {
    const messages: ChatMessage[] = [{ id: "bot", role: "assistant", text: "", parts: [
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[x] 旧", retryArgs: { prompt: "P" } },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[x] 重复" },
    ] }];
    const next = markMediaSlotFailed(messages, "bot", "s1", "prompt_only", "试跑");
    const parts = next[0].parts!;
    expect(parts.filter((part) => part.slotId === "s1")).toHaveLength(1);
    expect(parts[1]).toMatchObject({ status: "failed", retryArgs: { prompt: "P" } });
    expect(String((parts[1] as { error?: string }).error)).toContain("试跑");
  });

  it("别的楼层不受影响（补槽只落在目标楼层）", () => {
    const messages: ChatMessage[] = [
      { id: "bot", role: "assistant", text: "正文" },
      { id: "user", role: "user", text: "需求" },
    ];
    const next = markMediaSlotFailed(messages, "bot", "ghost", "stage", "err");
    expect(next[1]).toBe(messages[1]);
  });
});

describe("dedupeSlotParts（2026-11-23 用户实锤：同槽成品与失败槽并存）", () => {
  const floor = (parts: NonNullable<ChatMessage["parts"]>): ChatMessage[] => (
    [{ id: "bot", role: "assistant", text: "", parts }]
  );

  it("ready 成图与同 slotId 的失败槽并存 → 只留成图", () => {
    const messages = floor([
      { type: "image", slotId: "s1", status: "ready", url: "/a.png" },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[prompt_only] 试跑" },
    ]);
    const next = dedupeSlotParts(messages);
    expect(next[0].parts).toEqual([
      { type: "image", slotId: "s1", status: "ready", url: "/a.png" },
    ]);
  });

  it("重复失败槽合并成一条并保留 retryArgs（编辑提示词/重新生成不再失效）", () => {
    const messages = floor([
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image",
        error: "[x] 旧", retryArgs: { prompt: "P" } },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[x] 重复" },
    ]);
    const next = dedupeSlotParts(messages);
    expect(next[0].parts).toHaveLength(1);
    expect(next[0].parts![0]).toMatchObject({ retryArgs: { prompt: "P" }, error: "[x] 旧" });
  });

  it("没有重复槽时返回原数组（加载路径不制造无谓快照保存）", () => {
    const messages = floor([{ type: "media-slot", slotId: "s1", status: "failed", kind: "image" }]);
    expect(dedupeSlotParts(messages)).toBe(messages);
  });

  it("pruneUnsubmittedMediaSlots 顺带清掉已有重复槽", () => {
    const messages = floor([
      { type: "image", slotId: "s1", status: "ready", url: "/a.png" },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[x]" },
    ]);
    const result = pruneUnsubmittedMediaSlots(messages);
    expect(result.messages[0].parts).toHaveLength(1);
  });
});

describe("resetMediaSlotForRetry（2026-08-30 重试即时反馈）", () => {
  it("失败槽重试时回 pending 并清错误、保留快照", () => {
    const failed = markMediaSlotFailed(
      [{ id: "bot", role: "assistant", text: "", parts: [
        { type: "text", text: "正文" },
        { type: "media-slot", slotId: "s1", status: "pending", kind: "image" },
      ] }] as ChatMessage[],
      "bot", "s1", "frame_gen", "首帧生图失败：ComfyUI 未运行，请先启动", ["p", 0],
    );
    const next = resetMediaSlotForRetry(failed, "bot", "s1");
    const slot = next[0].parts![1];
    expect(slot.status).toBe("pending");
    expect(slot.error).toBeUndefined();
    expect((slot as { retryArgs?: unknown[] }).retryArgs).toEqual(["p", 0]);  // 快照保留供再次失败
  });

  it("非 failed 槽与不存在槽不受影响", () => {
    const messages: ChatMessage[] = [{ id: "bot", role: "assistant", text: "", parts: [
      { type: "media-slot", slotId: "s1", status: "ready", kind: "image" },
      { type: "media-slot", slotId: "s2", status: "pending", kind: "image" },
    ] }];
    expect(resetMediaSlotForRetry(messages, "bot", "s1")).toEqual(messages);
    expect(resetMediaSlotForRetry(messages, "bot", "ghost")).toEqual(messages);
  });
});

describe("失败槽编辑提示词（2026-11-10 用户需求）", () => {
  it("图片槽展示编译成稿；没有成稿时回退原始请求", () => {
    expect(retryPromptText({
      type: "media-slot", slotId: "s1", status: "failed", kind: "image",
      retryArgs: { prompt: "原始P", finalPrompt: "编译后P" },
    })).toBe("编译后P");
    expect(retryPromptText({
      type: "media-slot", slotId: "s2", status: "failed", kind: "image",
      retryArgs: { prompt: "原始P" },
    })).toBe("原始P");
  });

  it("视频槽优先展示视频成稿，不回退成图片成稿", () => {
    expect(retryPromptText({
      type: "media-slot", slotId: "s1:video", status: "failed", kind: "video",
      videoPrompt: "视频成稿",
      retryArgs: { finalPrompt: "图片成稿", videoPrompt: "视频成稿" },
    })).toBe("视频成稿");
    expect(retryPromptText({
      type: "media-slot", slotId: "s1:move", status: "failed", kind: "video",
      retryArgs: { finalPrompt: "图片成稿", transitionVideoPrompt: "转场成稿" },
    })).toBe("转场成稿");
  });

  it("图片槽只覆盖成稿字段：有 finalPrompt 改 finalPrompt，没有则改原始 prompt", () => {
    expect(overrideRetryPrompt(
      { prompt: "原始P", finalPrompt: "编译后P" }, "编译后P", "新P", "image",
    )).toEqual({ prompt: "原始P", finalPrompt: "新P" });
    expect(overrideRetryPrompt(
      { prompt: "原始P" }, "原始P", "新P", "image",
    )).toEqual({ prompt: "新P" });
  });

  it("视频槽按当前展示认领字段：转场槽只改 transitionVideoPrompt，正片槽只改 videoPrompt", () => {
    const snapshot = {
      finalPrompt: "图片成稿",
      videoPrompt: "正片成稿",
      transitionVideoPrompt: "转场成稿",
    };
    expect(overrideRetryPrompt(snapshot, "转场成稿", "新转场", "video"))
      .toEqual({ ...snapshot, transitionVideoPrompt: "新转场" });
    expect(overrideRetryPrompt(snapshot, "正片成稿", "新正片", "video"))
      .toEqual({ ...snapshot, videoPrompt: "新正片" });
  });

  it("空编辑/坏快照不改写", () => {
    expect(overrideRetryPrompt({ prompt: "P" }, "P", "  ", "image")).toEqual({ prompt: "P" });
    expect(overrideRetryPrompt(null, "P", "新P", "image")).toBeNull();
  });
});


describe("媒体槽自愈兜底（2026-08-31 深夜实锤：槽丢失导致生成图不插入）", () => {
  it("bindMediaSlotPrompt 在槽丢失时补建 pending 占位槽", () => {
    const messages = reduceChatStreamEvent(base(), "bot", { type: "replace", text: "正文" });
    const bound = bindMediaSlotPrompt(messages, "bot", "slot-1", "prompt-1");
    const parts = bound[0].parts || [];
    expect(parts.some((p) => p.type === "media-slot" && p.slotId === "slot-1" && p.promptId === "prompt-1")).toBe(true);
  });
  it("resolveMediaSlot 在槽丢失时直接补插生成结果", () => {
    const messages = reduceChatStreamEvent(base(), "bot", { type: "replace", text: "正文" });
    const resolved = resolveMediaSlot(messages, "bot", "slot-1", "file:///x.png", "image");
    const parts = resolved[0].parts || [];
    expect(parts.some((p) => p.type === "image" && p.slotId === "slot-1" && p.url === "file:///x.png")).toBe(true);
  });
});


describe("计划采集产物逐张上屏增量追加（2026-09-04 阮秋白 14 套画像）", () => {
  it("只追加服务端新增 id 的消息，保持服务端顺序", () => {
    const current: ChatMessage[] = [
      { id: "plan-card", role: "assistant", text: "📋 已编译计划…" },
    ];
    const incoming: ChatMessage[] = [
      { id: "plan-card", role: "assistant", text: "📋 已编译计划…" },
      { id: "img-1", role: "assistant", text: "套装一\n\n1girl masterpiece", image: "local://1.png" },
      { id: "img-2", role: "assistant", text: "套装二\n\n1girl best quality", image: "local://2.png" },
    ];
    const next = appendUnknownMessages(current, incoming);
    expect(next.map((m) => m.id)).toEqual(["plan-card", "img-1", "img-2"]);
    expect(next[0]).toBe(current[0]);          // 本地已有消息不被服务端覆盖
    expect(next).not.toBe(current);
  });
  it("无新增时返回原数组引用（调用方跳过重渲染）", () => {
    const current: ChatMessage[] = [{ id: "bot", role: "assistant", text: "" }];
    expect(appendUnknownMessages(current, current)).toBe(current);
    expect(appendUnknownMessages(current, [])).toBe(current);
  });
  it("本地多出（流式中/未落盘）的消息不受影响，只补尾部新图", () => {
    const current: ChatMessage[] = [
      { id: "plan-card", role: "assistant", text: "计划卡" },
      { id: "local-streaming", role: "assistant", text: "流式半截" },
    ];
    const incoming: ChatMessage[] = [
      { id: "plan-card", role: "assistant", text: "计划卡" },
      { id: "img-1", role: "assistant", text: "套装一\n\nprompt", image: "local://1.png" },
    ];
    const next = appendUnknownMessages(current, incoming);
    expect(next.map((m) => m.id)).toEqual(["plan-card", "local-streaming", "img-1"]);
    expect(next.find((m) => m.id === "local-streaming")?.text).toBe("流式半截");
  });
});

describe("pickFreshAssistantMedia（2026-09-09 画布/资产桥：逐张上屏时挑出新产物触发刷新）", () => {
  const media = (id: string, over: Partial<ChatMessage> = {}): ChatMessage => ({
    id, role: "assistant", text: `套装 ${id}\n\nprompt`, image: `local://${id}.png`, ...over,
  });
  it("只返回本轮首次上屏的 assistant 图片/视频消息", () => {
    const seen = new Set<string>();
    const items: ChatMessage[] = [
      media("img-1"),
      { id: "plan-card", role: "assistant", text: "📋 已编译计划…" },
      media("img-2", { video: "local://2.mp4" }),
    ];
    const fresh = pickFreshAssistantMedia(items, seen);
    expect(fresh.map((m) => m.id)).toEqual(["img-1", "img-2"]);
    // 全部 id 都已登记 → 同批再轮询不重复派发
    expect(pickFreshAssistantMedia(items, seen)).toEqual([]);
  });
  it("纯文本 / user 角色 / 无媒体消息不触发刷新", () => {
    const seen = new Set<string>();
    const items: ChatMessage[] = [
      { id: "assistant-text", role: "assistant", text: "计划已编译" },
      { id: "user-img", role: "user", text: "", image: "local://u.png" },
      { id: "audio-only", role: "assistant", text: "", audio: "local://a.wav" },
    ];
    expect(pickFreshAssistantMedia(items, seen)).toEqual([]);
    expect(seen.size).toBe(3); // 即便不触发刷新，也登记避免未来误派
  });
  it("上一轮已上屏的图在后续快照中重复出现 → 不再重复报告（防刷新风暴）", () => {
    const seen = new Set<string>();
    pickFreshAssistantMedia([media("img-1"), media("img-2")], seen);
    // 后续快照 = 旧图 img-1 + 新图 img-3
    const fresh = pickFreshAssistantMedia([
      media("img-1"), media("img-3"),
    ], seen);
    expect(fresh.map((m) => m.id)).toEqual(["img-3"]);
  });
});

describe("applyInterruptedStop（2026-09-04 收口：跨轮续写识别信号）", () => {
  const msg = (over: Partial<ChatMessage>): ChatMessage => ({
    id: "bot1", role: "assistant", text: "", ...over,
  });
  it("有半成品正文 → 文本尾部补「（已打断）」", () => {
    const out = applyInterruptedStop([msg({ text: "她转身，衣袂翻飞。" })], "bot1");
    expect(out[0].text).toBe("她转身，衣袂翻飞。（已打断）");
  });
  it("空文本（无可续正文）→ 标「（已停止生成）」", () => {
    const out = applyInterruptedStop([msg({})], "bot1");
    expect(out[0].text).toBe("（已停止生成）");
  });
  it("已带「（已打断）」→ 不重复补（stopGenerating 与 reducer 竞态幂等）", () => {
    const out = applyInterruptedStop([msg({ text: "正文（已打断）" })], "bot1");
    expect(out[0].text).toBe("正文（已打断）");
  });
  it("已带「（已停止生成）」→ 不重复补", () => {
    const out = applyInterruptedStop([msg({ text: "（已停止生成）" })], "bot1");
    expect(out[0].text).toBe("（已停止生成）");
  });
  it("顶层媒体卡（工作流出图）→ 不改（不补正文标记）", () => {
    const media = msg({ image: "http://x/a.png" });
    const out = applyInterruptedStop([media], "bot1");
    expect(out[0]).toBe(media);
    expect(out[0].text).toBe("");
  });
  it("非目标消息不受影响", () => {
    const other = msg({ id: "other", text: "别的正文" });
    const out = applyInterruptedStop([other], "bot1");
    expect(out[0]).toBe(other);
  });
  it("interrupted 流事件经 reducer → 半成品补「（已打断）」", () => {
    const out = reduceChatStreamEvent([msg({ text: "半截正文" })], "bot1", { type: "interrupted" });
    expect(out[0].text).toBe("半截正文（已打断）");
  });
  it("interrupted 流事件空文本 → 标「（已停止生成）」", () => {
    const out = reduceChatStreamEvent([msg({})], "bot1", { type: "interrupted" });
    expect(out[0].text).toBe("（已停止生成）");
  });
});

// 第 57 刀 · 多批派发：同一条楼层内多个插画槽各插到**自己的**正文位置。
// 前端本就能做（`insertSlotAtOffset` 的注释写明「多插画/图文混排时同样按 offset 定位插入」），
// 本组测试把这条能力钉死：后端只要给每个事件**唯一的 id** 与**自己的 offset**，即得 N 槽。
describe("第 57 刀 多事件派发（N 个事件 → N 个槽，各插自己的位置）", () => {
  const text = "甲乙丙丁戊己庚辛壬癸".repeat(6); // 60 字，无换行
  const message = (): ChatMessage[] => [{ id: "bot", role: "assistant", text }];
  const event = (id: string, offset: number): ChatStreamEvent => ({
    type: "illustrate_request", prompt: `p-${id}`, motion: 0, actors: [], id, offset,
  });
  const slotIds = (parts: ChatMessage["parts"]): string[] =>
    (parts || []).flatMap((part) =>
      part.type === "media-slot" && part.slotId ? [part.slotId] : []);
  const bodyText = (parts: ChatMessage["parts"]): string =>
    (parts || [])
      .flatMap((part) => (part.type === "text" ? [part.text || ""] : []))
      .join("")
      .replace(/\n/g, "");

  it("两个事件（2 张）→ 两个槽，正文不重不漏", () => {
    let out = reduceChatStreamEvent(message(), "bot", event("illo-1", 5));
    out = reduceChatStreamEvent(out, "bot", event("illo-2", 17));

    expect(slotIds(out[0].parts)).toEqual(["illo-1", "illo-2"]);
    expect(bodyText(out[0].parts)).toBe(text);
  });

  it("五个事件（全部高潮点）→ 五个槽，按正文先后排列", () => {
    let out = message();
    for (const [index, offset] of [5, 17, 29, 41, 53].entries()) {
      out = reduceChatStreamEvent(out, "bot", event(`illo-${index + 1}`, offset));
    }

    expect(slotIds(out[0].parts)).toEqual([
      "illo-1", "illo-2", "illo-3", "illo-4", "illo-5",
    ]);
    expect(bodyText(out[0].parts)).toBe(text);
  });

  it("同一 id 重复到达 → 不重复建槽（幂等）", () => {
    let out = reduceChatStreamEvent(message(), "bot", event("illo-1", 5));
    out = reduceChatStreamEvent(out, "bot", event("illo-1", 5));

    expect(slotIds(out[0].parts)).toEqual(["illo-1"]);
  });
});

describe("reduceChatStreamEvent · error 事件（2026-10-23 断流留痕）", () => {
  it("无正文时照旧整条替换为「对话失败」", () => {
    const messages = reduceChatStreamEvent(base(), "bot", { type: "error", message: " boom " } as ChatStreamEvent);
    expect(messages[0].text).toBe("对话失败： boom ");
  });

  it("已有部分正文时追加警示块，不吞掉半途断流", () => {
    let messages = reduceChatStreamEvent(base(), "bot", { type: "delta", text: "正文前半" });
    messages = reduceChatStreamEvent(messages, "bot", {
      type: "error",
      message: "连接中断：与后端的流式连接已断开",
    } as ChatStreamEvent);
    expect(messages[0].text).toBe("正文前半\n\n⚠ 连接中断：与后端的流式连接已断开");
  });
});

describe("upsertMessages 快照合并不得回退槽位终态（第 137 刀 (E)：恢复快照晚到）", () => {
  // 真机 2026-11-21 12:01 实锤（堕胎魔戒 SAVE04 试跑全链，17 槽）：
  //   12:01:02.033 客户端 failSlot(-13) → 本地 failed；12:01:02.079 快照保存 client=13:failed；
  //   12:01:02.201 failSlot(-14)；12:01:02.293/02.412 failSlot(-15/-16)。
  //   turn.completed(12:01:01.961) 后 onDone → startAgentRecovery 的 GET 快照在标记落地前取、
  //   响应在标记之后到（浏览器 6 连接上限下排队数百 ms）⇒ upsertMessages 用旧 parts 整条替换，
  //   把 -13/-14 打回 pending；-15/-16 的标记在合并之后才到故幸存。
  //   12:01:03.065 最终保存 client=13:pending 14:pending，而同一时刻 server=17 槽全 failed。
  // 纪律：槽位状态单调不退——本地已落定的终态（failed/ready）不能被旧快照的 pending 覆盖。
  const floor = (parts: NonNullable<ChatMessage["parts"]>): ChatMessage[] => (
    [{ id: "bot", role: "assistant", text: "正文", parts }]
  );

  it("旧快照把本地已 failed 的槽写成 pending → 保持 failed 并保留重试快照", () => {
    const local = floor([
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "s13", status: "failed", kind: "image",
        error: "[prompt_only] 试跑", retryArgs: { prompt: "P13" } },
      { type: "media-slot", slotId: "s14", status: "failed", kind: "video",
        error: "[prompt_only] 试跑", retryArgs: { prompt: "P14" } },
    ]);
    const staleSnapshot = floor([
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "s13", status: "pending", kind: "image" },
      { type: "media-slot", slotId: "s14", status: "pending", kind: "video" },
    ]);
    const next = upsertMessages(local, staleSnapshot);
    const parts = next[0].parts!;
    expect(parts[1].status).toBe("failed");
    expect(parts[1].error).toBe("[prompt_only] 试跑");
    expect((parts[1] as { retryArgs?: unknown }).retryArgs).toEqual({ prompt: "P13" });
    expect(parts[2].status).toBe("failed");
    expect((parts[2] as { retryArgs?: unknown }).retryArgs).toEqual({ prompt: "P14" });
  });

  it("旧快照缺的客户端槽不得被并掉（15 槽只剩 13 的同族：只增不删）", () => {
    const local = floor([
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image" },
      { type: "media-slot", slotId: "s2", status: "failed", kind: "image" },
      { type: "media-slot", slotId: "s3", status: "pending", kind: "video" },
    ]);
    const staleSnapshot = floor([
      { type: "text", text: "正文" },
      { type: "media-slot", slotId: "s1", status: "pending", kind: "image" },
    ]);
    const next = upsertMessages(local, staleSnapshot);
    expect(next[0].parts!.map((part) => part.slotId).filter(Boolean)).toEqual(["s1", "s2", "s3"]);
  });

  it("快照的终态仍可推进本地：pending→failed、failed→ready 都生效", () => {
    const local = floor([
      { type: "media-slot", slotId: "s1", status: "pending", kind: "image" },
      { type: "media-slot", slotId: "s2", status: "failed", kind: "image",
        error: "[upload] 旧错误", retryArgs: { prompt: "P2" } },
    ]);
    const snapshot = floor([
      { type: "media-slot", slotId: "s1", status: "failed", kind: "image", error: "[prompt_only] 试跑" },
      { type: "image", slotId: "s2", status: "ready", url: "/api/x.png" },
    ]);
    const next = upsertMessages(local, snapshot);
    const parts = next[0].parts!;
    expect(parts[0]).toMatchObject({ slotId: "s1", status: "failed", error: "[prompt_only] 试跑" });
    expect(parts[1]).toMatchObject({ slotId: "s2", status: "ready", url: "/api/x.png" });
  });

  it("快照没有 parts（图片/视频事件式消息）时本地 parts 原样保留", () => {
    const local = floor([{ type: "media-slot", slotId: "s1", status: "failed", kind: "image" }]);
    const next = upsertMessages(local, [{ id: "bot", role: "assistant", text: "收尾正文" }]);
    expect(next[0].parts).toBe(local[0].parts);
    expect(next[0].text).toBe("收尾正文");
  });
});
