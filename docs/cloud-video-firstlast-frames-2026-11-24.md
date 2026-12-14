# 云端视频通道能否表达「首帧/尾帧」——T13 协议调研（2026-11-24）

> **范围（2026-11-24 收窄）**：T13 **只管视频侧双帧**（云端 `image[]` 能否表达首尾帧）。
> 图片侧物料接线（场景图 / 角色状态图 / 分镜图 img2img / 前端参考图上传）见
> `docs/handoff-2026-11-23-nsfw-illustration-followup/HANDOFF.md` §13（T15–T19），不要两处各做一遍。

**结论（一句话）**：**不能。** 我们现在这条通道是「通用 multipart `image[]` 多图上传」，
它只是**参考图列表**；首尾帧在各家 API 里都不是靠"顺序"表达的，而是靠
**结构化标注**（role / type / 专用字段 / 专用端点）。支持最广的 Runway 甚至**不支持尾帧**。
⇒ 「move 双帧语义只在 ComfyUI 路径成立」不是实现偷懒，是**能力声称与实现不一致**，
必须在 UI / 协议层显式化，不能靠调用方猜。

## 一、我们的现状（代码事实）

`backend/app/services/video_gen.py:135 generate_with_images()`
→ `multipart_image_files(images)` → 同名 `image[]` 重复上传（与图生图完全一致，代码不猜字段名）。
`video_prompt` 里 `move` 会带 `first_frame_desc` / `last_frame_desc`（**文本描述**），
但提交时只把「图片」塞进 `image[]`，**没有任何 role 标注**。

## 二、各 Provider 参数对照（核实时间 2026-11-24）

| Provider / 模型 | 首帧表达 | 尾帧表达 | 形态 | 关键限制 |
|---|---|---|---|---|
| **Seedance 2.0 / 2.5（火山方舟 Ark）** | `content[].role = "first_frame"` | `content[].role = "last_frame"` | 结构化 `role` 枚举 | 尾帧**必须**同时给首帧；帧模式要求 `ratio=adaptive`；帧模式与 `reference_image` 参考模式**互斥** |
| **Kling 3.0 / 3.0 Omni / 4.0** | `contents[].type = "first_frame"`（旧版 `first_frame_url`） | `contents[].type = "last_frame"`（旧版 `image_tail` / `last_frame_url`） | 结构化 `type` 枚举 / 独立字段 | 首帧必填；**仅尾帧不支持**；关键帧路线与参考素材路线**互斥**；图需 JPG/PNG ≤50MB、宽高比 1:2.5–2.5:1 |
| **Vidu Q3（`start-end2video` 专用端点）** | `images[0]` | `images[1]` | **位置约定**，但只在**专用端点**成立 | 该端点只接受 2 张；首尾帧分辨率比需 0.8–1.25；`images` 在别的端点是"参考图"语义 |
| **Runway Gen-4.5 / Gen-4 Turbo** | `position: "first"` | **不支持** | 单图 | 同一 `/v1/image_to_video` 端点按模型分支能力不同；Veo 3.1 经 Runway 才有尾帧 |
| **Runway 转售 Veo 3.1** | 单图 | 数组形式（首帧＋可选尾帧） | 数组位置 | 明确「不支持仅尾帧」 |
| **我们现有通道（OpenAI 兼容 `/video/generations`）** | 无 role，`image[]` 顺序不保证语义 | 无 | 通用多图 | 语义完全由上游 provider 决定，我们无法从 `base_url` 推断它是谁 |

## 三、为什么不能"自动适配"

1. `video_gen._norm_url()` 的道就是「URL 由用户决定，代码不猜版本/单复数」——
   同一个 `base_url` 背后可能是 Ark、Kling 代理、自建网关；
2. 三家支持首尾帧的 provider，**参数名与嵌套结构完全不同**（role / type / 专用端点），
   没有共同子集可猜；
3. 猜错不会报错——providers 往往把不认识的图当"参考图"处理，结果是**静默降级**
   （生成出来了，但尾帧没被约束）。这与 T6 那类「观测字段撒谎」是同一类危险。

## 四、建议（二选一，推荐先 B 后 A）

**B（先做，零协议风险，半小时）**：显式标注能力边界
- 云端视频模型选择器旁标注：「本通道仅支持单图（首帧或参考图）；首尾帧请用 ComfyUI 本地工作流」；
- `move` 镜在云端通道提交时写一条 **warning（不阻断）**：
  「尾帧语义在当前云端通道不可表达，已按首帧提交」；
- 与 T14-a 同口径：**不静默丢能力**，只是显式说出边界。

**A（后续卡，成本中等）**：补结构化参数
- 前提：新增**provider 选择器**（enum：`ark` / `kling` / `vidu` / `generic`），
  因为无法从 URL 推断；
- 按 provider 派生 payload：Ark `role`、Kling `contents[].type`、Vidu 切换专用端点；
- 风险：三套参数各一份属主，需要各自的回归锁（可参照 T15 的三层一致性锁写法）。

## 五、边界（本调研不做的事）

- 不改 `video_gen.py`、不改 `video_prompt`、不改前端提交；
- 不对 provider 做任何联网探测（结论来自各家公开文档，非本机实测）；
- 不引入 provider preset 表（那是 A 卡的内容）。

## 六、来源

- 火山方舟《视频生成增强版/基础版》参数表（`content[].role` = first_frame / last_frame、last_frame 需首帧、ratio=adaptive）：volcengine 文档，2026-11-24 读取
- 火山方舟《Seedance 2.5 系列教程》（首帧/首尾帧任务类型与限制）：ark.volcengine.com，同日
- Kling 3.0/3.0 Omni 接口文档（`contents[].type` 四值、仅尾帧不支持、图规格）：docs.jiekou.ai 转述官方参数表，同日
- Kling 4.0 API（`first_frame_url` / `keyframe_urls` / `last_frame_url`；关键帧与参考素材互斥）：apimodels.app，同日
- Vidu Q3《首尾帧生视频》`/ent/v2/start-end2video`（`images` 两张＝首/尾、分辨率比 0.8–1.25）：platform.vidu.cn，同日
- Runway `/v1/image_to_video` 分支差异（gen4.5 仅首帧；veo3.1 支持可选尾帧、不支持仅尾帧）：docs.dev.runwayml.com 的 openapi 描述（经 prompt-architects 2026-09 汇总引用），同日
