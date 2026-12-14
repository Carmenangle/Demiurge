/**
 * 模型类别识别（2026-12-01 用户要求）。
 *
 * ## 用户原话
 *
 * > 这些模型包括设置里面配置的模型，要把定位标注好，
 * > 比如说 conversations、video、drawing、music、ppt 这些类别，
 * > 你要在对应模型的旁边…
 * > 然后还有能识别模型的类别是用来对话的还是生图的，还是生成视频的，
 * > 正好的是又新加了个 music 的选项
 *
 * ## 为什么要"识别"而不是"配置"
 *
 * 用户不该为了用一个模型先去填它的类别。现有数据的现实：
 * - 设置里老数据只有 `baseUrl` + `modelName`，没有类别字段；
 * - 号池下发的模型只有 id/显示名，类别要现推；
 * - 同一家的模型混着对话/生图/视频（`gpt-5.6-terra` 对话、
 *   `dall-e` 生图、`sora` 视频）。
 *
 * 所以先按**名字推断**，再允许**用户覆盖**（覆盖优先）。
 * 推断错的成本是"标错一个标签"，用户点一下就能改；
 * 而要求用户必须手填类别，等于不填就用不了。
 *
 * ## 类别的含义
 *
 * | kind | 含义 | 对话框位置 |
 * |---|---|---|
 * | `chat` | 对话 | 对话模型 |
 * | `vision` | 视觉理解（读图说话） | 视觉模型 |
 * | `image` | 生图 | 生图模型 |
 * | `video` | 生成视频 | 视频模型 |
 * | `audio` | 生成音频/音乐（用户新加的类别） | 音频模型 |
 * | `ppt` | 生成演示文稿 | 不单独占位，归到对话 |
 * | `embedding` | 向量化 | 嵌入 |
 *
 * `ppt` 不单独做成一个对话框按钮：它本质是"让对话模型产出一份文件"，
 * 走对话链路即可（用户要的是**标出来**，不是再造一个按钮）。
 */

/** 模型类别。 */
export type ModelKind =
  | "chat"
  | "vision"
  | "image"
  | "video"
  | "audio"
  | "ppt"
  | "embedding";

/** 类别的显示名（面板/选择器旁边那个标签）。 */
export const KIND_LABELS: Record<ModelKind, string> = {
  chat: "对话",
  vision: "视觉",
  image: "生图",
  video: "视频",
  audio: "音频",
  ppt: "PPT",
  embedding: "嵌入",
};

/** 用户要求里的英文名（设置面板与技术输出用）。 */
export const KIND_ALIASES: Record<ModelKind, string> = {
  chat: "conversations",
  vision: "vision",
  image: "drawing",
  video: "video",
  audio: "music",
  ppt: "ppt",
  embedding: "embedding",
};

/**
 * 推断用的关键词表。**顺序有意义**：先匹配到的赢。
 *
 * 🔴 为什么按顺序而不是打分：`gpt-4o-audio-preview` 同时含
 * `gpt-4o`（对话）和 `audio`（音频），但它**是音频模型** ——
 * 越具体的类别要越先判。反过来 `deepseek-v4-pro` 只命中 `deepseek`
 * （对话），不会被后面的规则误伤。
 */
const KIND_RULES: { kind: ModelKind; patterns: RegExp }[] = [
  // ── 最具体的先来 ──
  { kind: "embedding", patterns: /(?:^|[-_/])(?:text-)?embed(?:ding)?(?:[-_/]|$)|bge[-_]|m3e[-_]|gte[-_]|jina[-_]embed/i },
  { kind: "audio", patterns: /(?:^|[-_/])(?:audio|music|tts|speech|voice|song|whisper|suno|elevenlabs|minimax[-_]music|musicgen|stable[-_]audio)(?:[-_/]|$)|audio[-_]preview|tts[-_]1|\.?audio$|音乐|语音|音频/i },
  // video 必须早于 image：`sora-2-image-to-video` 含 image 却是视频
  { kind: "video", patterns: /(?:^|[-_/])(?:sora|veo|kling|pika|runway|gen-?3|hunyuan-?video|wan|x-?video|cogvideo|seedance|vidu|hailuo|moviegen)(?:[-_/]|$)|[-_]video(?:[-_/]|$)|(?:image[-_]to[-_]|i2v|t2v|text[-_]to[-_]video)/i },
  // 🔴 vision 必须早于 image：`qwen-vl-max` 含 `qwen`，而下面的
  // image 规则里有 `qwen[-_]?image`。虽然严格说 `qwen-vl-max` 不匹配
  // `qwen-image`，但 `vl` 这类通用后缀很容易和别的规则重叠 ——
  // 把"能读图但不出图"的判断放在"出图"之前更稳。
  { kind: "vision", patterns: /(?:^|[-_/])(?:vl|vision|llava|internvl|cogvlm|minicpm[-_]v|pixtral|molmo|qwen[-_]?vl)(?:[-_/]|$|\d)|[-_]vl[-_]|[-_]vl$|gpt-4o(?!-audio)|gpt-4\.1(?!-audio)|视觉/i },
  { kind: "image", patterns: /(?:^|[-_/])(?:dall-?e|sd|sdxl|stable[-_]diffusion|flux|midjourney|mj|imagen|grok[-_]?image|qwen[-_]?image|seedream|kandinsky|ideogram|recraft|kolors|playground)(?:[-_/]|$|\d)|[-_]image(?:[-_/]|$)|(?:text[-_]to[-_]image|t2i)|nano[-_]?banana|[-_]banana(?:[-_/]|$)|绘画|生图|绘图/i },
  { kind: "ppt", patterns: /(?:^|[-_/])(?:ppt|pptx|slide|slides|presentation|gamma|beautiful[-_]?ai)(?:[-_/]|$)|演示文稿|幻灯片/i },
  // 对话兜底（最后）
  { kind: "chat", patterns: /.*/ },
];

/**
 * 按模型名推断类别。
 *
 * `hint` 可以让调用方传入已知更准确的信息（如设置里 `kind` 字段、
 * 号池下发的类别），有 hint 且合法时**直接用**，不再推断。
 */
export function detectModelKind(
  modelName: string,
  hint?: ModelKind | string | null,
): ModelKind {
  const explicit = normalizeKind(hint);
  if (explicit) return explicit;
  const name = (modelName || "").trim();
  if (!name) return "chat";
  for (const rule of KIND_RULES) {
    if (rule.patterns.test(name)) return rule.kind;
  }
  return "chat";
}

/** 把外部给的类别串归一化；不认识返回 undefined（交给推断）。 */
export function normalizeKind(value: ModelKind | string | null | undefined): ModelKind | undefined {
  if (!value) return undefined;
  const raw = String(value).trim().toLowerCase();
  if (!raw) return undefined;
  // 直接是 kind
  if ((KIND_LABELS as Record<string, string>)[raw]) return raw as ModelKind;
  // 🔴 中文标签（`生图`/`音频`…）也要认：下游可能直接拿到标签串。
  for (const [kind, label] of Object.entries(KIND_LABELS)) {
    if (label === raw) return kind as ModelKind;
  }
  // 用户嘴里的英文名
  for (const [kind, alias] of Object.entries(KIND_ALIASES)) {
    if (alias === raw) return kind as ModelKind;
  }
  // 常见别名
  const aliases: Record<string, ModelKind> = {
    conversation: "chat", conversations: "chat", text: "chat", llm: "chat",
    drawing: "image", img: "image", images: "image", image_generation: "image",
    videos: "video", video_generation: "video",
    music: "audio", audio_generation: "audio", speech: "audio", tts: "audio",
    slides: "ppt", presentation: "ppt",
    embed: "embedding", embeddings: "embedding",
    vlm: "vision", multimodal: "vision",
  };
  return aliases[raw];
}

/**
 * 类别 → 在对话框里用哪个模型选择器。
 *
 * `vision` 归到视觉、`ppt` 归到对话（见模块文档），
 * 其余一一对应。返回 `null` 表示该类别在对话框没有专用位置。
 */
export function switcherForKind(kind: ModelKind): "chat" | "vision" | "image" | "video" | "audio" | null {
  if (kind === "ppt") return "chat";
  if (kind === "embedding") return null;
  return kind;
}

/**
 * 视觉特征的名字模式（2026-12-01）。
 *
 * 只放**明确表示视觉输入**的标记。刻意**不含** `image`：
 * `gpt-image-2` 是出图模型，它在对话选择器里出现本身就是配置问题，
 * 不该因此被标成"能读图"。
 */
const VISION_NAME = new RegExp(
  [
    "(?:^|[-_/])(?:vl|llava|internvl|cogvlm|pixtral|molmo|vision)(?:[-_/]|$|\\d)",
    "[-_]vl[-_]",
    // OpenAI / Anthropic 的原生多模态对话模型
    "gpt-4o(?!-audio)",
    "gpt-4\\.1(?!-audio)",
    "gpt-5",
    "claude-(?:3|4|opus|sonnet|haiku)",
    "gemini",
  ].join("|"),
  "i",
);

/**
 * 这个模型**能读图吗**（用户要求「标记当前的对话模型是否具备视觉能力」）。
 *
 * ## 为什么要单独一个函数
 *
 * 对话框的「对话模型」选择器里每条都标「对话」是纯噪声 ——
 * 用户已经知道自己在选对话模型。真正需要一眼看出的是
 * **"这条能不能看图"**。
 *
 * ## 判定顺序
 *
 * 1. 调用方明确给了 `supportsImage` → 用它；
 * 2. 显式类别是 `vision` → 能；
 * 3. 名字里有视觉特征（`vl` / `llava` / `gpt-4o` …）→ 能；
 * 4. 其余 → **不能**（不猜成能）。
 *
 * 🔴 「不知道」按不能处理：宁可少标一个绿标签，
 * 也不要让用户以为能传图、发出去被上游拒。
 */
export function canReadImages(
  modelName: string,
  hint?: { kind?: string; supportsImage?: boolean } | null,
): boolean {
  if (hint?.supportsImage === true) return true;
  if (normalizeKind(hint?.kind) === "vision") return true;
  return VISION_NAME.test(modelName || "");
}
