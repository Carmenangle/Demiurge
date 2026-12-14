# T175 · 链 2 接线 + 收口补完 + 一次真机验收

> 交给实施会话。**本任务的核心约束：一次改完整，一次真机验收。**
> 每次真机都在烧显卡和花用户的钱 ⇒ 前面的验证全部离线，只有在「离线门禁全绿」之后
> 才允许跑那一次真机。⛔ 不许「改一点 → 跑一次看效果」。
> 本文不含任何露骨描写，现象一律用镜号与结构特征指代。

---

## 0. 为什么要打包成一刀

现在是这个状态：

```
图片侧  ✅ 结构稳定（合法 JSON、指称唯一、空镜 0 人物、CJK/外貌/节拍均有观测）
视频侧  ⚠️ 节拍跨镜仍在（判据侧问题）
链 2    ❌ 完全没接线（场景图 + 角色状态图 → 分镜图）
```

**链 2 一旦接线，就会同时改变「分镜图怎么来」和「视频参考怎么挂」。**
如果先接链 2 再单独修收口/节拍，等于同一段正文要跑两次真机。所以三块必须一起做完，
只跑一次真机。

另外有一个**先决决定 A0：首尾帧一律搁置**（用户 2026-11-25 定案）——
全局模式一律单图出视频，`move` 不再产出起始/结束两张。这条不先定，A2/A3 的槽位设计
会走错方向（下面 §1 A0 有完整理由与处置）。

---

## 1. 三块工作

### A0 · 先决：首尾帧一律搁置，全局模式只出单图（用户 2026-11-25 定案）

**定案**：全局模式**一律用单张分镜图**生成视频，**不使用首尾帧**。

- 每镜只生成**一张**分镜图（`cut` / `establish` / `move` / `move_single` 都一样）。
- 视频参考统一为：**图片1 = 该镜分镜图**，图片2+ = 出场角色底图。
- `move` 镜**仍保留"运镜"语义**（提示词里照常写机位运动），但**参考图只有一张**，
  渲染路径等同 `move_single`，**不再产出起始帧/结束帧两张**。

**为什么搁置**（用户原话要点，两条都要写进文档）：

1. 不用云端图生图时，首尾帧那两张图**场景随机、对不上**，成片会跳；
2. 若坚持用首尾帧，**每支视频都要额外准备对应的首尾帧分镜** ⇒ 成本过高，
   而且还要另备一整套提示词。

**处置**：
- 首尾帧的实现（`compile_firstlast_video_prompt` 的 firstlast 分支、
  `_reference_binding_firstlast`、`_firstlast_beat_plan`、`transition` 段桥等）
  **保留不删**（老作品/老数据可能仍在用），但**全局模式的 `move` 不再走它**。
- 在代码入口与手册里显式标注「**首尾帧已搁置，勿按它做新功能**」。
- 将来若恢复：必须先解决"两张图的场景一致性"（这正是不用图生图时的根因）。

⛔ 不要"顺手删掉"首尾帧代码：那是另一件事，删了会让老作品渲染不出来。

---

### A · 链 2 接线（三处断点）

#### A1 · 物料生产接入主线（后端）

**现状**：`scene_reference.generate_scene_reference()`（按 `scene_key` 缓存 + prompt 指纹校验）
与 `character_reference.generate_character_reference()` / `generate_wardrobe_image()`
**实现完整、各有测试**，但调用方只有 `backend/scripts/` 的离线探针 ⇒ `app/` 内零调用。

**做法**：
1. 在 `build_shot_requests` 拿到 `pre_plan.scene_cards` 后，**按 `scene_key`** 调
   `scene_reference.generate_scene_reference`（默认 `force=False`，命中缓存即 `skipped`）。
2. 按该场景的 `actors_present` 调 `character_reference`（服装态用 `generate_wardrobe_image`）。
3. 结果挂进逐镜 request（新增槽字段，命名沿用既有风格），失败**照实报**，不阻塞出图。
4. trace 新增 `scene_refs` / `character_refs`（`{key: generated|skipped|failed}`）。

**⛔ 不要另写缓存层**：`scene_reference` 已有 `_cached_prompt` 指纹校验（规则变了要重出），
另写一份就会出现「同一 scene_key 两份图」。

**必须的降级**：素材生成失败 ⇒ `image_mode` 回落 `text2img`、提示词降级为「仅图片1」，
并**告警**（⛔ 不许假装素材存在）。

#### A2 · `image_mode` 支持图生图（后端）

**现状**：`agency_scene_comfy.py` 里 `scene_spec["image_mode"] = str(... or "text2img")`
且上游从不设值 ⇒ 全局模式**恒 text2img**，`img2img` 槽零流量。

**语义（结合 A0）**：场景图与角色状态图是**图片生成阶段的输入**，⛔ **不是视频参考图**：

```
场景图 + 角色状态图 + 本镜提示词  --img2img-->  分镜图（**每镜一张**，含 move）
分镜图（+ 其余角色图）             --video-->  该镜视频（单图参考）
```

**做法**：
- `local` ⇒ 恒 `text2img`（零回归）
- `cloud` + 场景图/角色图就绪 ⇒ `img2img`
- `cloud` 但素材失败 ⇒ `text2img` + 告警（⛔ 不许假装切了）

**必须**：模板没有 `img2img` / `reference` 槽时回落 `text2img` 并告警。

#### A3 · 前端参考图上传解耦（前端）

**现状**：`useIllustrationChain.ts:614`
```ts
const referenceGeneration = mainIsVideo && videoMode === "firstlast";
```
`firstlast` 已废弃 ⇒ 恒 `false` ⇒ 参考图上传通路是死代码。

**语义（结合 A0）**：既然一律单图，视频槽位**全镜型统一**：

| 镜型 | 视频槽位 |
|---|---|
| `cut` / `establish` / `move` / `move_single` | **图片1 = 本镜分镜图**，图片2+ = 登场角色底图 |

⇒ 不需要按镜型分支，也不存在"起始帧/结束帧"槽位。

**做法**：
1. **图片阶段**：把场景图 + 角色状态图交给 img2img 提交（每镜一次）。
2. **视频阶段**：按上表上传单张分镜图 + 角色图，复用既有 `referenceImages` 上传逻辑
   与**截断保护**（⛔ 上传失败必须整组截断，不许前移顶位——编号与真人错位比少一张更坏）。
3. 闸门改按 `shot_reference_form === "cloud"` + 本镜素材存在决定，不再看 `videoMode`。

**⚠ 动手前先读代码验证既有编号**（`_shot_role_ref_notes` / `_reference_binding_firstlast`），
⛔ 不要照抄任何注释——见 A4 的文档修正项。

#### A4 · 提示词与物料一致性（后端，防「提示词说谎」）

**现状**：T15 已有 `reference_wiring` 闸（`refs_wired` / `refs_wired_reason`）。

**做法**：
- `reference_wiring` 的 `shots` 分支按**实际接线**判，不再恒 `False`。
- `move` 镜的提示词改走**单图**绑定（与 `move_single` 同口径），
  ⛔ 不再声明「图片2=尾帧」——那个槽这次根本不会上传。

**⚠ 必须同刀修正的过时文档**：`scene_illustration.reference_form` 的 docstring 写着
「视频参考为『图片1=分镜锚点、图片2=场景、图片3+=出场角色状态底图』」——
这与用户定案**不符**（场景图只在图片阶段）。照它实现会让视频模型去看一张它拿不到的图。
一并改正，并在 docstring 里写明「场景图 = 图片阶段输入」。

---

### B · `the camera` 收口（观测已有，缺处置）

**现状**：`pov_violations` 能检出 `the camera…` 类第三方镜头元语言，T174-2 已让它
**无条件落 trace**（生产可见）。但处置策略是「只判不改，交 repair 重写」，
而生产 `allow_repair=False` ⇒ 实际无人处理。真机 3/13 镜仍出现该措辞。

**做法**（择一并写进同一处真源，⛔ 不要两边都做）：
- **本地确定性改写**：`back toward the camera` → `back toward me` / `her back to the narrator`；
  改写后必须过 `replacement_readability_errors`（T173 已有），不通过则回退原串并留痕。
- 或纳入带错重写（仅在 `allow_repair=True` 时有效，生产用不上）。

**⛔ 不要误杀方向词**：`from behind` 在第一人称下可能是**正确**的（叙事者确实站她身后）。
只处理「把镜头当第三方观察者」的元语言。

**验收**：第一人称样本含 `the camera` ⇒ 处置后不再出现；含合法方向词的样本**不被改**。

---

### C · 节拍出处（治 D1 的根，只在判据侧）

**现状**：`video_beats` 随锚点列表**一次性生成**，判据看到的是整段正文；而
`frame_scope`（T171）只约束了图片侧叙事。结果：图片按窗口裁过、视频按判据原样播，
跨镜铺垫被塞进各镜第 0 拍（实测某镜第 0 拍的动作落在锚点偏移之前 40+ 字）。

代码侧已确认**不可根治**：beats 是改写文本、正文定位命中率约 50%，
`beat_scope_report()` 只能观测（真机 13 镜零检出）。

**做法**：给每拍加**出处字段**，让归属可断言：
1. 判据合同里 `video_beats` 每段新增 `source`（正文原句片段，**逐字引用**、≤40 字）。
2. 代码校验：`source` 必须能在**本镜正文窗口**（锚点 → 下一锚点）里找到。
   找不到 ⇒ 该拍标记 `out_of_scope` 并进 `plan.warnings`。
3. `source` 缺失（老数据/模型没给）⇒ 退回现有 `beat_scope_report` 的 `unknown`，
   ⛔ 不判死。

**⚠ 这是给判据加**字段**，不是加质量约束**：后者历史上净亏（v7/v9/v10/v11 实测），
前者只是要求「你说的话出自哪一句」。

**用户定案（2026-11-25）：先试后降级。**
1. 先实现 `source` 字段 + 校验；
2. 真机一轮后看判据的 `source` **给出率**与**正确率**；
3. 若给出率低、或出现大量 `out_of_scope` 误报 ⇒ **就地降级为「只有观测」**
   （保留 `beat_scope_report`，不据此裁改），文档如实记录，不硬推。
⛔ 不要为了「让 C 有效」反复调判据措辞——那正是净亏的老路。

**验收**：给定"环境句紧邻动作句"的正文 ⇒ 环境镜的 beats 里不出现后一句的动作；
相邻两镜的 beats 不互相包含对方动作。

---

## 2. 离线验证（必须全绿才允许真机）

| # | 门禁 | 通过标准 |
|---|---|---|
| 1 | `pytest` 全量 | 0 failed / 0 errors（1 skipped 是环境项，允许） |
| 2 | `ruff check app tests` | All checks passed |
| 3 | `mypy @mypy_files.txt` | 合同域 0 error |
| 4 | `lint-imports` | 18 kept / 0 broken |
| 5 | `scripts/check_hardcode.py` | 通过 |
| 6 | `test_release_preflight` | 全绿 |
| 7 | **离线编译冒烟** | 婚礼回正文跑一遍（不生图）：JSON 全合法、CJK 0、指称唯一、establish 0 人物 |
| 8 | **链 2 离线验证** | 同一 `scene_key` 第二轮为 `skipped`（复用而非重生） |

⚠ 第 7 项用 `probe_shot_plan.py --judge --llm live --profile moss_caption --profile-llm`，
**关掉生图**；它只烧 LLM 不烧显卡。

---

## 3. 真机验收（只跑这一次）

### 3.1 跑前确认（缺一不可）

| # | 项 | 不做的后果 |
|---|---|---|
| 1 | ComfyUI 在线且队列为空 | 中断后分不清是链问题还是队列问题 |
| 2 | 视频模板已配、`shots` 模式 | 无模板 ⇒ 不出视频 |
| 3 | 「分镜序列」开关已保存（旧预设不落 `shotSequence` 会走废弃路径） | 跑的不是你以为的那条链 |
| 4 | 参考形态选 `cloud`（验链 2） | 验不到 A1–A3 |
| 5 | 新会话窗口 / 新作品目录 | 重试链会烤旧 `sceneSpec` |
| 6 | 防拦截预设已送达 | 内容被净化 ⇒ 数据全废 |

### 3.2 必须产出（用户要看的就是这些）

| 产物 | 怎么确认 |
|---|---|
| **逐镜分镜图** | 每镜一张，落盘可打开；张数 = `shot_total` |
| **逐镜视频** | 每镜一支；槽位 `<slotId>:video` |
| **合并成片** | `<messageId>:merged` 存在 |
| **成片有音轨** | `ffprobe` 或 `ffmpeg -i` 必须出现 `Audio:` 流（⛔ 不许只听） |
| **成片时长** | = 各镜时长之和 ±0.1s |
| **trace 全量** | 见 3.3 观测键 |

### 3.3 观测键（缺任何一个都要在报告里明说"缺失"，不许编造）

```
preset_status / preset_delivered         期望 assembled / true
reference_form / reference_form_source   期望 cloud / manual|auto
refs_wired / refs_wired_reason           期望 true / ""（A4 完成后）
image_mode                              期望 img2img（A2 完成后）
scene_refs / character_refs              每个 key 的 generated|skipped|failed
shot_total / 每镜 shot_index/shot_type/framing/duration_s
每镜 image_diagnostics：strategy / pov_found / cjk_chars / appearance_framing_conflict
每镜 beat_scope（若 C 落地则含 source 校验结果）
```

### 3.4 内容层验收（实施会话**不做**，交审核方）

⚠ 实施会话只报技术事实：跑了没、字段齐不齐、数值多少、有没有报错。
**不要**评判视角对不对、动作对不对、露骨程度是否合适；**不要**删减或跳过任何一镜。
审核方会按镜逐条看：POV 是否真落地、动作是否与正文一致、场景是否跨镜串、空镜是否出人。

---

## 4. 成本纪律（硬约束）

1. **离线门禁全绿之前，禁止任何生图/生视频调用。**
2. 真机**只跑一次**。若失败，先看 trace 定位到具体环节，再决定是否重跑；
   ⛔ 不许「换个参数再试一次」式盲跑。
3. 若某镜失败而其余成功，**保留已产出的分镜**（既有红线：不产出残缺成片），
   并把失败原因写进报告，不要为了「跑通」而降低标准或跳过该镜。
4. 中途发现实现错误 ⇒ **停下来修代码**，不要在真机上边跑边改。

---

## 5. 交付

- 代码：A/B/C 三块 + 测试
- 报告：离线门禁结果、真机产出清单、3.3 全部观测键、失败项与原因
- 文档：手册 03（新节 + 红线）、`docs/memory/MEMORY.md`、根 `MEMORY.md`、
  `docs/memory/topic-illustration-multimodal-register.md` 四处同步

⚠ 任何「针对某一镜/某一题材特殊处理」的实现视为未完成。
