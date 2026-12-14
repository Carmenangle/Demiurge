import { describe, expect, it } from "vitest";

import { decodeChatStreamEvent } from "./chatStreamProtocol";
import { resolveVideoMode } from "../lib/illustrationMedia";
import { illustrationTemplateValues } from "../lib/imagePromptProfiles";
import rawFixture from "./__fixtures__/b1_illustrate_request.json";
import rawB2Fixture from "./__fixtures__/b2_climax_video_prompt.json";

// B1 跨语言端到端契约：真实后端 `agent_graph._streamed_illustration_events`
// + `chat_stream_protocol.encode_event` 产出的 wire JSON，经前端真实解码链路
// 走到模板 values。fixture 由 backend/scripts/b1_emit_wire.py 生成。
// T15-c：`_input_keys` 是**送进 SSE 白名单的那份 illustrate_request 的键集**，
// 由生成脚本写入 ⇒ 后端加字段而 fixture 没重生成/前端没登记解码，这里立刻红。
const fixture = rawFixture as {
  _input_keys: string[];
  events: Array<{
    protocol: string; version: number; type: string; data: Record<string, unknown>;
  }>;
};
const b2Fixture = rawB2Fixture as Array<{
  protocol: string; version: number; type: string; data: Record<string, unknown>;
}>;

// wire 的 snake_case → 解码后事件对象的键。**新增 illustrate_request 字段必须在这里登记**
// （否则 T15-c 会以「未登记字段」直接失败）；表本身就是这条链的字段真源清单。
const WIRE_EVENT_KEY: Record<string, string> = {
  prompt: "prompt",
  motion: "motion",
  actors: "actors",
  offset: "offset",
  scene_spec: "sceneSpec",
  video_mode: "videoMode",
  first_frame_desc: "firstFrameDesc",
  last_frame_desc: "lastFrameDesc",
  prev_tail_desc: "prevTailDesc",
  last_frame_url: "lastFrameUrl",
  // 分镜序列（T15）：12 个
  shot_sequence_id: "shotSequenceId",
  shot_index: "shotIndex",
  shot_total: "shotTotal",
  shot_type: "shotType",
  shot_duration_s: "shotDurationS",
  image_key: "imageKey",
  incoming_shot_index: "incomingShotIndex",
  incoming_shot_type: "incomingShotType",
  image_channel: "imageChannel",
  video_channel: "videoChannel",
  bridge_prev_slot: "bridgePrevSlotId",
  batch_index: "batchIndex",
};

describe("B1 协议透传 · 跨语言端到端契约", () => {
  it("后端 wire 事件能被前端解码为带视频字段的 illustrate_request", () => {
    const wire = fixture.events[0];
    expect(wire.protocol).toBe("laf-chat-stream");
    expect(wire.type).toBe("illustrate_request");

    const event = decodeChatStreamEvent(wire);
    expect(event.type).toBe("illustrate_request");
    if (event.type !== "illustrate_request") throw new Error("unreachable");

    // snake_case wire → camelCase TS 全链路无丢失
    expect(event.videoMode).toBe("firstlast");
    expect(event.firstFrameDesc).toBe("雨夜门口，纪含章收伞，暖黄灯笼倒影");
    expect(event.lastFrameDesc).toBe("三人举杯同框，温情对视");
    expect(event.prevTailDesc).toBe("上一楼层：林屿在门口抽烟回望");
    expect(event.lastFrameUrl).toBe("data:image/png;base64,ZmFrZS10YWlsLWZyYW1l");
    expect(event.motion).toBe(3);
    expect(event.actors).toEqual(["纪含章", "林屿", "苏绾"]);
    expect(event.sceneSpec?.locale).toBe("温暖小面馆内景");
  });

  // T15：分镜序列字段必须与视频字段一样「snake → camel 全链路无丢失」。
  // ⚠ 这条 + `_input_keys` 覆盖锁，就是当初漏字段的后端侧镜像：前端有契约、后端没有，
  //   所以后端加字段时没人被拦。
  it("T15：12 个分镜序列字段解码后在場（含 establish / 通道标记）", () => {
    const event = decodeChatStreamEvent(fixture.events[0]);
    if (event.type !== "illustrate_request") throw new Error("unreachable");

    expect(event.shotSequenceId).toBe("shotseq-repo-b1-7");
    expect(event.shotIndex).toBe(0);
    expect(event.shotTotal).toBe(5);
    // establish 是「非 cut/move」的那一档 —— 最容易在解码/派发里被漏掉
    expect(event.shotType).toBe("establish");
    expect(event.shotDurationS).toBe(6);
    expect(event.imageKey).toBe("shot-00-establish");
    expect(event.incomingShotIndex).toBe(1);
    expect(event.incomingShotType).toBe("move");
    // 槽级模板开关：提交通道（缺省＝ComfyUI）
    expect(event.imageChannel).toBe("cloud");
    expect(event.videoChannel).toBe("cloud");
    expect(event.bridgePrevSlotId).toBe("slot-0");
    expect(event.batchIndex).toBe(2);
  });

  it("T15-c：fixture 的 _input_keys 必须被解码对象全覆盖（后端加字段即红）", () => {
    const event = decodeChatStreamEvent(fixture.events[0]);
    if (event.type !== "illustrate_request") throw new Error("unreachable");
    const decoded = event as unknown as Record<string, unknown>;

    expect(fixture._input_keys.length).toBeGreaterThan(0);
    const unknown = fixture._input_keys.filter((key) => !(key in WIRE_EVENT_KEY));
    expect(
      unknown,
      `后端新增了未登记的 illustrate_request 字段：${unknown.join("、")}；` +
      "请在本文件的 WIRE_EVENT_KEY 登记，并在 chatStreamProtocol 里解码",
    ).toEqual([]);

    const missing = fixture._input_keys
      .map((key) => WIRE_EVENT_KEY[key])
      .filter((key) => !(key in decoded));
    expect(missing, `这些字段进了 SSE 但前端没解码：${missing.join("、")}`).toEqual([]);
  });

  it("视频模式决策：事件 firstlast 覆盖 preset climax", () => {
    expect(resolveVideoMode({ videoMode: "climax" }, "firstlast")).toBe("firstlast");
  });

  it("视频模式决策（用户定稿 2026-08-28）：firstlast 首尾帧生成选项推导视频模式", () => {
    // 首尾帧生成开 → firstlast；关闭且无旧字段 → climax
    expect(resolveVideoMode({ firstlast: true })).toBe("firstlast");
    expect(resolveVideoMode({ firstlast: false, videoMode: "climax" })).toBe("climax");
    // firstlast 选项优先于旧 videoMode 字段（迁移后不再独立设置）
    expect(resolveVideoMode({ firstlast: true, videoMode: "climax" })).toBe("firstlast");
    // 旧预设无 firstlast 字段 → 退 videoMode 兼容
    expect(resolveVideoMode({ videoMode: "firstlast" })).toBe("firstlast");
    expect(resolveVideoMode(undefined)).toBe("climax");
  });

  it("视频字段经 illustrationTemplateValues 注入模板 exposed binding", () => {
    const wire = fixture.events[0];
    const event = decodeChatStreamEvent(wire);
    if (event.type !== "illustrate_request") throw new Error("unreachable");

    const exposed = [
      { node_id: "1", field: "mode", semantic: "mode", binding: "video_mode" },
      { node_id: "2", field: "first", semantic: "first", binding: "first_frame_desc" },
      { node_id: "3", field: "last", semantic: "last", binding: "last_frame_desc" },
      { node_id: "4", field: "prev", semantic: "prev", binding: "prev_tail_desc" },
      { node_id: "5", field: "url", semantic: "url", binding: "last_frame_url" },
    ];
    const values = illustrationTemplateValues(exposed, {
      prompt: event.prompt,
      videoMode: event.videoMode,
      firstFrameDesc: event.firstFrameDesc,
      lastFrameDesc: event.lastFrameDesc,
      prevTailDesc: event.prevTailDesc,
      lastFrameUrl: event.lastFrameUrl,
    });

    expect(values["1.mode"]).toBe("firstlast");
    expect(values["2.first"]).toBe("雨夜门口，纪含章收伞，暖黄灯笼倒影");
    expect(values["3.last"]).toBe("三人举杯同框，温情对视");
    expect(values["4.prev"]).toBe("上一楼层：林屿在门口抽烟回望");
    expect(values["5.url"]).toBe("data:image/png;base64,ZmFrZS10YWlsLWZyYW1l");
  });

  it("W3 转场视频：transition_video_prompt / params 随事件解码（snake→camel 无丢失）", () => {
    const wire = {
      protocol: "laf-chat-stream", version: 1, type: "illustrate_request",
      data: {
        prompt: "p", motion: 3, actors: ["甲"],
        video_mode: "firstlast",
        transition: "regenerate",
        transition_video_prompt: "转场分镜提示词",
        transition_video_params: { mode: "transition", size: "1280x720" },
        bridge_prev_slot: "illo-req-work-3:last",
        batch_index: 1,
      },
    };
    const event = decodeChatStreamEvent(wire);
    if (event.type !== "illustrate_request") throw new Error("unreachable");

    expect(event.transition).toBe("regenerate");
    expect(event.transitionVideoPrompt).toBe("转场分镜提示词");
    expect(event.transitionVideoParams).toEqual({ mode: "transition", size: "1280x720" });
    // 第 74 刀：段桥的「前一张画面」槽 id（图片1 的来源；主图在前时指主楼层尾帧图槽）
    expect(event.bridgePrevSlotId).toBe("illo-req-work-3:last");
    // 第 74 刀：批次序号（>0 ⇒ 这张图落自己的锚点，不吃首尾帧固定落点）
    expect(event.batchIndex).toBe(1);
  });

  it("旧后端不带 bridge_prev_slot / batch_index ⇒ 字段缺席而不是空串（前端据此不建桥链）", () => {
    const wire = {
      protocol: "laf-chat-stream", version: 1, type: "illustrate_request",
      data: { prompt: "p", motion: 3, actors: [], bridge_prev_slot: "" },
    };
    const event = decodeChatStreamEvent(wire);
    if (event.type !== "illustrate_request") throw new Error("unreachable");
    expect("bridgePrevSlotId" in event).toBe(false);
    expect("batchIndex" in event).toBe(false);
  });
});

describe("B2 默认开放 climax 视频提示词 · 端到端契约（无视频模板/模型也生成）", () => {
  it("后端 wire 事件默认带 video_prompt，前端解码为完整提示词", () => {
    const wire = b2Fixture[0];
    const event = decodeChatStreamEvent(wire);
    if (event.type !== "illustrate_request") throw new Error("unreachable");

    expect(event.videoPrompt).toBeTruthy();
    // 内容要求机械检查：区块完整 + 无破甲残留 + 运镜随 motion 强度
    expect(event.videoPrompt).toContain("[元信息]");
    expect(event.videoPrompt).toContain("[参考绑定]");
    expect(event.videoPrompt).toContain("图片1中心的角色为");
    expect(event.videoPrompt).toContain("[主体/场景]");
    expect(event.videoPrompt).toContain("[时间分镜]");
    expect(event.videoPrompt).toContain("[音频]");
    expect(event.videoPrompt).not.toContain("[动作]");
    expect(event.videoPrompt).not.toContain("@(");
    // fixture 是 motion=3 → 强动态运镜
    expect(event.videoPrompt).toContain("低机位快速丝滑运镜");
    // 视频参数随事件下发（dry-run 参数上传核对）
    expect(event.videoParams?.mode).toBe("climax");
    expect(event.videoParams?.size).toBe("1280x720");
    expect(event.videoParams?.warnings?.some((w) => w.includes("缺高潮参考图"))).toBe(true);
  });

  it("video_prompt 经 illustrationTemplateValues 注入模板 exposed binding", () => {
    const wire = b2Fixture[0];
    const event = decodeChatStreamEvent(wire);
    if (event.type !== "illustrate_request") throw new Error("unreachable");

    const exposed = [
      { node_id: "9", field: "prompt", semantic: "prompt", binding: "video_prompt" },
    ];
    const values = illustrationTemplateValues(exposed, {
      prompt: event.prompt,
      videoPrompt: event.videoPrompt,
    });
    expect(values["9.prompt"]).toContain("[参考绑定]");
    expect(values["9.prompt"]).toContain("[时间分镜]");
  });
});
