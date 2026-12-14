import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { MediaInsertModal, suggestedWeightForLora } from "./MediaInsertModal";

describe("MediaInsertModal prompt profiles", () => {
  it("uses the same full-width select layout for the appearance source", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", appearanceSource: "character_card" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("角色外貌来源");
    expect(html).toContain("条目模式");
    expect(html).toContain("角色卡模式");
    expect(html).toContain('value="character_card" selected=""');
    expect(html).not.toContain("media-source-switch");
    expect(html).not.toContain("按角色配置（LoRA + 底图）");
    expect(html).not.toContain("风格底图（可选）");
    expect(html).toContain("全局风格 LoRA（可选）");
  });

  it("keeps role LoRA and fallback image controls in worldbook mode", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", appearanceSource: "worldbook" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("按角色配置（LoRA + 底图）");
    expect(html).toContain("风格底图（可选）");
  });

  it("shows all prompt modes and restores the selected mode", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal
        templates={[]}
        modelsDir=""
        preset={{ templateId: "", promptProfile: "niji_sections" }}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );

    expect(html).not.toContain("Krea2（剧情高潮英文描述）");  // krea2 模版已下线（不如 Anima）
    expect(html).toContain("Anima（质量行 + 内容 tags / 英文描述）");
    expect(html).toContain("自然语言（GPT Image / Banana）");
    expect(html).toContain("Niji（主体 / 风格 / 附加 / 后缀）");
    expect(html).toContain('value="niji_sections" selected=""');
  });

  it("把旧 krea2 预设降级为 Anima", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal
        templates={[]}
        modelsDir=""
        preset={{ templateId: "", promptProfile: "krea2" }}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );

    expect(html).toContain('value="anima_tags" selected=""');
  });

  it("shows saved fixed quality and negative prompts for Anima", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal
        templates={[]}
        modelsDir=""
        preset={{
          templateId: "", promptProfile: "anima_tags",
          qualityPrompt: "masterpiece, best quality",
          negativePrompt: "worst quality, low quality",
        }}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );

    expect(html).toContain("固定质量提示词");
    expect(html).toContain("固定负面提示词");
    expect(html).toContain("masterpiece, best quality");
    expect(html).toContain("worst quality, low quality");
    expect(html).not.toContain("二次采样总步数");
    expect(html).not.toContain("二采起点偏移");
  });

  it("shows and restores the latent longest-edge tier", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal
        templates={[]}
        modelsDir=""
        preset={{ templateId: "", latentLongEdge: 4096 }}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );

    expect(html).toContain("Latent 最长边");
    expect(html).toContain("1K（1024）");
    expect(html).toContain("2K（2048）");
    expect(html).toContain("4K（4096）");
    expect(html).toContain('value="4096" selected=""');
  });
});

describe("MediaInsertModal LoRA suggested weights", () => {
  it("uses the exact selected LoRA suggested weight and defaults unknown models", () => {
    const loras = [{
      lora_name: "character.safetensors", has_triggers: true,
      trigger_status: "configured" as const, suggested_weight: 1.15,
    }];
    expect(suggestedWeightForLora(loras, "character.safetensors")).toBe(1.15);
    expect(suggestedWeightForLora(loras, "unknown.safetensors")).toBe(0.8);
  });

  it("keeps saved LoRA bindings visible before the disk list finishes loading", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal
        templates={[]}
        modelsDir="D:/ComfyUI/models"
        preset={{
          templateId: "", loraMode: "single", appearanceSource: "worldbook",
          characterLoras: {
            顾凝霜: { loraName: "krea2_沈明澜.safetensors", loraWeight: 1 },
          },
          styleLora: "Krea2-Ogipote style-手绘风.safetensors",
        }}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );

    expect(html).toContain("krea2_沈明澜.safetensors（当前绑定，目录列表未包含）");
    expect(html).toContain("Krea2-Ogipote style-手绘风.safetensors（当前绑定，目录列表未包含）");
  });
});

describe("MediaInsertModal LoRA modes", () => {
  it("renders the three modes on one segmented row and restores multi mode", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", loraMode: "multi" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain('class="lora-mode-switch"');
    expect(html).toContain("无 LoRA");
    expect(html).toContain("单 LoRA");
    expect(html).toContain('aria-pressed="true">多 LoRA');
    expect(html).toContain("固定加载默认风格 LoRA，并叠加全部在场角色 LoRA");
    expect(html).toContain("兜底风格 LoRA");
  });

  it("none mode keeps character base-image rows but hides every LoRA selector", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{
          templateId: "", loraMode: "none",
          characterLoras: { 露娜: { baseImage: "role.png" } },
        }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain('aria-pressed="true">无 LoRA');
    expect(html).toContain('value="露娜"');
    expect(html).toContain("更换底图");
    expect(html).not.toContain("无角色 LoRA（用风格 LoRA + 底图）");
    expect(html).not.toContain("兜底风格 LoRA");
  });
});

describe("MediaInsertModal 风格 LoRA 组", () => {
  it("回填风格栈：启用行同步成标签串，停用行只留在列表", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal
        templates={[]}
        modelsDir=""
        preset={{
          templateId: "", loraMode: "multi",
          styleLoras: [
            { name: "Krea2/wlop_c1-st4000", weight: 0.4 },
            { name: "Krea2/light_c1-st7000", weight: 0.4, enabled: false },
          ],
        }}
        styleLoraGroups={[{ id: "g1", name: "手绘组", loras: [{ name: "a", weight: 1 }] }]}
        onStyleLoraGroupsChange={() => {}}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );

    expect(html).toContain("1/2 启用");
    expect(html).toContain("&lt;lora:Krea2/wlop_c1-st4000:0.40&gt;");
    expect(html).not.toContain("light_c1-st7000:0.40");
    expect(html).toContain("手绘组（1）");
    expect(html).toContain("另存为组");
    expect(html).toContain("复制标签");
  });
});

describe("MediaInsertModal prompt settings entry", () => {
  it("offers a gear entry for the LLM-facing prompts, closed by default", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", appearanceSource: "worldbook" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain('aria-label="提示词设置"');
    expect(html).toContain("提示词设置：控制给 LLM 看的提示词");
    // 子层按需挂载：未点击齿轮时不得预先出现对话框内容
    expect(html).not.toContain("输出格式与校验");
  });
});

describe("MediaInsertModal 画面人称", () => {
  it("三档人称按钮组同排渲染，并回填手选档", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", viewpoint: "third_person" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("画面人称");
    expect(html).toContain("自动");
    expect(html).toContain("第一人称");
    expect(html).toContain('aria-pressed="true">第三人称');
    expect(html).toContain("主人公算一个主体");
  });

  it("旧预设未设人称时落地在自动档（零回归）", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain('aria-pressed="true">自动');
    expect(html).toContain("判不出时按第一人称处理");
  });
});

describe("MediaInsertModal 批量生图数目（第 57 刀）", () => {
  it("高潮点模式（非首尾帧）下渲染数目输入框，最小 1、缺省回填 1", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("批量生图数目");
    expect(html).toContain('min="1"');
    expect(html).toContain('value="1"');
    // 说明文案必须点明**两种模式都生效**与两条取值口径
    expect(html).toContain("高潮点／首尾帧两种模式都生效");
    expect(html).toContain("全部出图");
  });

  it("回填已存数目（>1）", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", batchImageCount: 4 }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain('value="4"');
  });

  it("首尾帧模式下同样出现（2026-10-31 用户定案：首尾帧也走多批次=段桥）", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", firstlast: true, batchImageCount: 4 }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("批量生图数目");
    expect(html).toContain('value="4"');
    expect(html).toContain("前图为首帧");
  });

  it("非法/0 存量一律收敛到 1（脏数据不透传）", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", batchImageCount: 0 }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain('value="1"');
  });
});

describe("MediaInsertModal 生图方式（文生图 / 图生图，2026-11-08）", () => {
  it("有条目底图的旧预设回填为图生图，并说明云端与 ComfyUI 两条链路", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{
          templateId: "", appearanceSource: "worldbook",
          characterLoras: { 露娜: { loraName: "role.safetensors", baseImage: "role.png" } },
        }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("生图方式");
    expect(html).toMatch(/<button[^>]*aria-pressed="true"[^>]*>图生图<\/button>/);
    expect(html).toContain("ComfyUI 注入模板「角色底图」槽位");
    expect(html).toContain("云端模型走图生图接口");
  });

  it("显式文生图：底图明确不参与，即使预设里仍有底图绑定", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{
          templateId: "", appearanceSource: "worldbook", imageMode: "text2img",
          characterLoras: { 露娜: { loraName: "role.safetensors", baseImage: "role.png" } },
        }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toMatch(/<button[^>]*aria-pressed="true"[^>]*>文生图<\/button>/);
    expect(html).toContain("已绑定的角色/风格底图不参与");
  });

  it("角色卡模式没有底图行 ⇒ 图生图按钮禁用并说明原因", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", appearanceSource: "character_card", imageMode: "img2img" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toMatch(/<button[^>]*aria-pressed="true"[^>]*>文生图<\/button>/);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>图生图<\/button>/);
    expect(html).toContain("角色卡模式不读取底图绑定，图生图不可用");
  });

  it("选了图生图却没有任何底图 ⇒ 提前说明会退化成文生图", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", appearanceSource: "worldbook", imageMode: "img2img" }}
        onSave={() => {}} onClose={() => {}} />,
    );

    expect(html).toContain("还没有任何角色底图或风格底图");
    expect(html).toContain("出图仍会退化成文生图");
  });
});

// ===== 2026-10-25 提示词模版：生图/视频提示词模式 =====
describe("MediaInsertModal prompt templates", () => {
  const customImage = {
    id: "a".repeat(32), builtin: false, kind: "anima_tags" as const, name: "我的Anima",
    base_id: "builtin:anima_tags", base_hash: "x", redline_lock: true, redline_lock_off_at: 0,
    system_text: "SYS", extra_instructions: "追加", quality_tags: "Q", negative_tags: "N",
    section_titles: {}, section_order: [], camera_band_overrides: {},
    beat_labels: [], default_duration: 0, meta_note: "",
  };
  const customVideo = {
    ...customImage, id: "b".repeat(32), kind: "video_climax" as const, name: "我的高潮",
    base_id: "builtin:video_climax",
  };

  it("「提示词模式」改名「生图提示词模式」，自定义模版进「我的模版」组", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", promptProfile: `custom:${"a".repeat(32)}` }}
        promptTemplateBuiltins={[]}
        promptTemplateItems={[customImage, customVideo]}
        onSave={() => {}} onClose={() => {}} />,
    );
    expect(html).toContain("生图提示词模式");
    expect(html).not.toContain(">提示词模式<");
    // 说明文案覆盖四档（2026-10-30 新增 MOSS）
    expect(html).toContain("内置四种输出结构（Anima 两行 / 自然语言 / Niji 四段 / MOSS caption）");
    expect(html).toContain("我的模版（提示词模版工作台）");
    expect(html).toContain("★ 我的Anima");
    // custom anima 模版也显示固定质量/负面词（anima 家族）
    expect(html).toContain("固定质量提示词");
  });

  it("视频分区新增「视频提示词模式」，高潮点只列 climax 模版", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", enableVideo: true, videoTemplateId: "" }}
        promptTemplateBuiltins={[]}
        promptTemplateItems={[customImage, customVideo]}
        onSave={() => {}} onClose={() => {}} />,
    );
    expect(html).toContain("视频提示词模式");
    expect(html).toContain("内置默认（五段式骨架）");
    expect(html).toContain("★ 我的高潮");
    // 生图自定义模版不混进视频选择器
    const videoBlock = html.slice(html.indexOf("视频提示词模式"));
    expect(videoBlock).not.toContain("★ 我的Anima");
  });

  it("首尾帧模式下视频选择器含段桥说明", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", enableVideo: true, firstlast: true }}
        promptTemplateBuiltins={[]}
        promptTemplateItems={[customVideo]}
        onSave={() => {}} onClose={() => {}} />,
    );
    expect(html).toContain("转场短桥段");
  });
});

describe("MediaInsertModal 生图时点标签（2026-11-08：首尾帧 → 全局）", () => {
  it("选全局时按钮/提示写「全局模式」，组内不再出现「首尾帧模式」", () => {
    const html = renderToStaticMarkup(
      <MediaInsertModal templates={[]} modelsDir=""
        preset={{ templateId: "", firstlast: true }}
        onSave={() => {}} onClose={() => {}} />,
    );

    const start = html.indexOf("生图时点");
    const group = html.slice(start, html.indexOf("生图提示词模式", start));
    expect(group).toContain("全局模式");
    expect(group).toContain("按剧情分镜拆成多支视频");
    expect(group).toContain("分镜序列");
    expect(group).not.toContain("首尾帧模式");
  });
});

// 第 134 刀：槽级开关必须是**真开关**。后端唯一消费者在全局分镜编译出口
// （`agency_scene_comfy.build_shot_requests` → `shot_channels`），音频另有整轮闸。
// 没有消费者的档位一律禁用并写明原因——否则用户关了开关却仍走 ComfyUI，是被骗。
describe("MediaInsertModal 槽级通道开关的可达性（第 134 刀）", () => {
  const render = (preset: Record<string, unknown>) => renderToStaticMarkup(
    <MediaInsertModal templates={[]} modelsDir=""
      preset={{
        templateId: "t-img", enableImage: true,
        enableVideo: true, videoTemplateId: "t-vid",
        enableAudio: true, audioTemplateId: "t-audio",
        ...preset,
      }}
      onSave={() => {}} onClose={() => {}} />,
  );
  const slotInput = (html: string, slot: string) => {
    const matched = html.match(new RegExp(`<input[^>]*data-slot="${slot}"[^>]*>`));
    expect(matched, `缺少 data-slot="${slot}" 的开关`).not.toBeNull();
    return matched![0];
  };
  const shots = { firstlast: true, shotSequence: true };

  it("全局分镜：图片/视频开关可用（这两个槽后端真的会分流）", () => {
    const html = render(shots);
    expect(slotInput(html, "text2img")).not.toContain("disabled");
    expect(slotInput(html, "video")).not.toContain("disabled");
    expect(html).toContain("关闭＝用设置里的云端生图模型");
    expect(html).toContain("关闭＝用设置里的云端视频模型");
  });

  it("云端分镜视频写明图片1=本镜分镜图、图片2+=角色身份底图", () => {
    const html = render({ ...shots, slotTemplates: { video: false } });
    expect(html).toContain("云端视频图片1=本镜分镜图，图片2+=出场角色身份底图");
    expect(html).toContain("不生成独立尾帧");
    expect(html).not.toContain("需要严格首尾帧请用 ComfyUI 本地工作流");
  });

  it("全局分镜：img2img/reference 槽可用，inpaint 仍禁用", () => {
    const html = render(shots);
    expect(slotInput(html, "img2img")).not.toContain("disabled");
    expect(slotInput(html, "reference")).not.toContain("disabled");
    expect(slotInput(html, "inpaint")).toContain("disabled");
    expect(html).toContain("场景图进入 base_image");
    expect(html).toContain("场景图在前、角色状态图在后");
    expect(html).not.toContain("全局分镜恒文生图");
  });

  it("高潮点模式：图片/视频开关也禁用（后端那条出口不写通道标记）", () => {
    const html = render({ firstlast: false });
    expect(slotInput(html, "text2img")).toContain("disabled");
    expect(slotInput(html, "video")).toContain("disabled");
    expect(html).toContain("只在「全局模式 + 分镜序列」下生效");
  });

  it("整楼首尾帧长片（分镜序列关闭）：同样禁用，不能假装成分镜通道", () => {
    const html = render({ firstlast: true, shotSequence: false });
    expect(slotInput(html, "text2img")).toContain("disabled");
    expect(slotInput(html, "video")).toContain("disabled");
  });

  it("音频开关任何模式都可用（整轮闸），且明说本轮不出音频", () => {
    for (const preset of [shots, { firstlast: false }, { firstlast: true, shotSequence: false }]) {
      const html = render(preset);
      expect(slotInput(html, "audio")).not.toContain("disabled");
      expect(html).toContain("关闭＝无云端音频通道，本轮不出音频");
    }
  });

  // 第 135 刀：auto 的真源换成**槽级通道**（全开＝纯 ComfyUI）。旧文案「按对话模型有没有
  // 云端 key 判」已废——用云端 LLM 写剧情是常态，按 key 判等于恒云端，用户照旧说明配置会得到相反结果。
  it("参考形态自动档按槽级开关判，不再提「云端 key」", () => {
    const html = render(shots);
    const start = html.indexOf("参考形态");
    const block = html.slice(start, html.indexOf("生图提示词模式", start));
    expect(block).toContain("开关全开判为「纯 ComfyUI」");
    expect(block).toContain("关了任一个（该槽改走云端模型）判为「云端」");
    expect(block).not.toContain("配了云端 key");
    expect(block).not.toContain("有没有云端 key");
  });

  it("分镜序列 + 云端档：图片阶段与视频阶段分别声明实际参考合同", () => {
    const html = render({ ...shots, referenceForm: "cloud" });
    const start = html.indexOf("参考形态");
    const block = html.slice(start, html.indexOf("生图提示词模式", start));
    expect(block).toContain("场景图+角色状态图进入 img2img/reference");
    expect(block).toContain("图片1=本镜分镜图、图片2+=出场角色身份底图");
    expect(block).toContain("物料失败时图片阶段如实回落文生图");
    expect(block).not.toContain("尚未接线");
    expect(block).not.toContain("图片2=场景");
  });

  it("分镜序列：写明首尾帧已搁置且旧实现只兼容老作品", () => {
    const html = render(shots);
    expect(html).toContain("首尾帧已搁置");
    expect(html).toContain("旧实现仅用于兼容老作品");
  });

  it("整楼首尾帧长片：保留旧图片1/2与图片3+合同", () => {
    const html = render({ firstlast: true, shotSequence: false, referenceForm: "cloud" });
    const start = html.indexOf("参考形态");
    const block = html.slice(start, html.indexOf("生图提示词模式", start));
    expect(block).toContain("图片1/2=首尾帧、图片3+=出场角色对应状态底图");
    expect(block).not.toContain("尚未接线");
  });
});
