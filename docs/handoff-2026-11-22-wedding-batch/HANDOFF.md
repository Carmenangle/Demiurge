# 婚纱回「全新批量生成」交接包（2026-11-22）

> 交接对象：接手 Demiurge 插画链的人。
> 目标仓库：`<REPO>`（Demiurge 仓库根目录；Windows，Python 3.13，Node 22）。
> 本文所有路径均相对该仓库；不含 API Key / 真实用户名。
> 本包包含 4 张已生成图、17 个槽位的 promptId、12 条可追到的提交提示词、4 张已完成图的实际提示词、驱动/收口日志。

---

## 0. 一句话结论

本轮的目的是：**只对 SAVE04 的「婚纱回」做一次全新批量生成**（新正文 → 新分镜 → 17 张图）。
生成已中断，**4 张 ready / 13 张 pending**。中断原因不是技术失败，是用户叫停：
成图暴露出两个上游问题——**第一人称视角没有真正落地**、**动作（手的位置）不对**。

**2026-11-22 21:xx 已补代码层最小闭环**（未提交、未重跑图片）：

- POV：把该拍的 `camera_position`（叙事者眼位）下传进图片编译，MOSS/`_base` 增加
  「第一人称·机位锁定」；`ANCHOR_INTENT_CONTRACT` 要求 POV 机位由叙事者身体位置推导。
- 动作：新增 `presenting_pose_contract`（趴/跪/伏 + 臀呈现 ⇒ 双手放臀上，不撑地/枕臂），
  经 `with_frame_focus(pose_contract=...)` 同时写进 narrative/protected。
- 真机合成用例验证：成稿 `looking down over her back toward her raised hips` +
  `both hands set on her own raised buttocks`，无 `hands and knees` / `side view` / `camera`。

剩余：存量槽未回填、未重跑 17 张图、POV 的“第三人称底稿结构化账本”仍未做（见 §3.4）。
接手人优先看 §3（问题 A）和 §4（问题 B）；§2 是 146 已修的旧问题，不要重复修。

---

## 1. 现场状态（可直接核对的硬事实）

### 1.1 作品与消息

| 项 | 值 |
|---|---|
| 作品 chat.json | `userdata/pictures/<作品>/SAVE04/chat.json` |
| 婚纱回用户消息 | `02e780df-e777-4b7a-9268-f1ea59328b79`（原文：「办婚礼,进行婚纱甜蜜sex环节…」） |
| 新一轮 assistant | `36857427-c74f-474d-845d-585ecbf6237e` |
| 旧 assistant（已被 UI 重新生成删除） | `3c1966d7-41d9-4e42-a20d-c4a798c48da4` |
| 旧数据备份 | `_tmp/backup-save04-chat-before-146-batch.json` |
| 新正文 | `docs/handoff-2026-11-22-wedding-batch/new_round_text.md`（4357 字） |

> 旧 assistant `3c1966d7` 及其后的 2 条消息（一条 error、一条 `<content>` 描述）被「从此消息重新生成」按前端既有语义删除；已备份，可回滚。

### 1.2 17 个图槽

新 assistant 共 33 个 parts：17 个 media-slot + 16 个 text。槽位表：

| slot 尾号 | 状态 | promptId（前 8） | 备注 |
|---|---|---|---|
| `-13`（主图/establish） | image / ready | `f03a62ee` | 1360×768 空镜 |
| `-13-1` | image / ready | `582854d7` | 趴跪后入、手撑地（问题图） |
| `-13-2` | image / ready | `a32330de` | 长椅仰躺、第三人称侧视（问题图） |
| `-13-3` | image / ready | `dea081f1` | POV 口交、地面材质写错 |
| `-13-4` … `-13-16` | media-slot / pending | 见 chat.json | 13 张未生成；ComfyUI 队列已清空 |

已生成 4 张：

```
userdata/pictures/<作品>/SAVE04/pictures/20261122_146_00_16678ff-13.png
userdata/pictures/<作品>/SAVE04/pictures/20261122_146_01_678ff-13-1.png
userdata/pictures/<作品>/SAVE04/pictures/20261122_146_02_678ff-13-2.png
userdata/pictures/<作品>/SAVE04/pictures/20261122_146_03_678ff-13-3.png
```

本包 `images/contact_sheet.png` 是 2×2 联系表；`images/` 内是原图。

### 1.3 服务与配置（本轮实际用的）

| 项 | 值 |
|---|---|
| 后端 | `uvicorn app.main:app --host 127.0.0.1 --port 8010`（本轮手动启动，无 `--reload`） |
| 前端 | Vite `http://127.0.0.1:5173/`（本轮手动启动） |
| ComfyUI | `http://127.0.0.1:8188` |
| 对话模型 | `deepseek-flash`（activeChatModelId 对应配置；见 user_state，不在本包写 key） |
| 防拦截预设 | `GrayWill-0.46-demiurge`（**本轮逐镜 `preset_delivered: false`**，见 §5.2） |
| 媒体插入配置 | `settings.mediaInsert["38edb57f-ee82-445e-b016-35be516678ff"]` |
| 图片模板 | `984fb6a9bd574efc899807fd2d1fa372` = `MOSS-Image-生图流` |
| promptProfile | `moss_caption` |
| 视角设置 | `first_person` |
| 图片模式 | `text2img`，`enableVideo=false`，`enableImage=true` |
| 实际出图尺寸 | **1360×768（16:9）**，不是请求的 9:16；这是 MOSS 模板/ResolutionSelector 的既有问题，不是本轮引入 |

---

## 2. 已做的 146 修复（别重复修）

上一轮问题：-13-2 原文「跪回地上、膝盖磕在木板上、整个人伏下去」+「她把额头抵在木板上」，
成稿却写 `forehead pressed to the plank wall`。

**根因**：
1. 分镜 `narrative` 只摘锚点所在**自然段**，体位（跪伏/膝盖磕木板）在**上一拍**；
   判据本身判对了（`subject_motion = 额头抵地`、`video_beats[0].framing = 侧脸贴地`），
   但编译层拿不到这份体位 ⇒「木板」歧义（地板/门板/墙板）没被事实钉死。
2. 判据 `framing` 夹带「门板占画面右缘」，tag 档译成 `wooden plank door`。
3. `_profile_llm_fallback`（`head_only=False`）把整份 scene JSON 塞进预设
   `{{lastUserMessage}}`，上一稿 `draft_prompt` 会回灌；13:13 的 MOSS 直调
   （`head_only=True`）不含该槽，故它不是 13:13 的成因，但兜底路径有固化风险。
4. 坏图之后上一轮加的「接触面闸」把错误解读原文写进 system 当反例——
   **是事后补救，不是本图成因**；已按用户定案删除。

**已落代码（全部未提交）**：

| 文件 | 改动 |
|---|---|
| `backend/app/services/shot_plan.py:520` | `with_frame_focus(..., carry=...)`；`:586` 追加「【承接上一拍】」 |
| `backend/app/services/agency_scene_comfy.py:1696-1735` | `build_shot_requests` 取上一锚点 `subject_motion` 作 carry；narrative/protected 同源 |
| `backend/app/services/image_prompt_profiles/_render.py:150-162, 209` | `_preset_source_scene`：`{{lastUserMessage}}` 只留可读事实，剔 draft/composition/ledger/negative |
| `backend/app/services/actor_names.py` | `_same_actor_name` 下沉，修 import-linter 反向链 |
| `backend/app/services/image_prompt_profiles/moss.py` | 删单例闸；`except Exception` → `json.JSONDecodeError`（过静默捕获棘轮） |

**真机验收**（同一 -13-2 sceneSpec，DeepSeek flash + GrayWill，只编译不出图，2 次 LLM 调用因外貌修复重写）：

```
bare plank floor / both knees planted on the boards / upper body folded forward and low
forehead is pressed to the wood
```

`plank wall` / `wooden plank door` = False。证据：`prompts/moss_146_real.json`。

**门禁**：定向 3 套 783 passed；ruff / mypy 295 / import-linter 18 kept / hardcode ✓；
全量 `_tmp/junit-146-full-2.xml` = **6679 passed / 2F**（两项跨进程锁 PermissionError，
单独复跑 2 passed，环境类）。

**最终全量门禁（146b，含 POV/姿势修复后）**：`_tmp/junit-146b-full.xml` =
**6684 tests / 4F / 0E / 0S**；日志 `_tmp/pytest-146b-full.log` =
`4 failed, 6680 passed, 3 warnings in 1829.36s`。四项失败归因：

| 失败项 | 归因 | 处置 |
|---|---|---|
| `test_cross_process_state::test_mutate两进程并发追加不丢更新` | 跨进程并发锁 `PermissionError`；146 轮已出现过同类 | 本轮单独复跑 **2 passed / 8.04s**，环境/时序类，非代码回归 |
| `test_db_cross_process_init::test_两进程并发建库都成功且结构完整` | 同上，并发建库 rc=1 | 同上（同一条复跑覆盖） |
| `test_release_preflight::test_release_preflight_current_tree_is_safe` | **本交接文档自身引入**：HANDOFF.md 曾写入本机仓库路径与作品专名 | 已改为 `<REPO>` / `<作品>` 占位；`pytest tests/test_release_preflight.py` **10 passed / 13.63s** |
| `test_release_preflight::test_current_tree_has_no_private_name` | 同上 | 同上 |

> 结论：全量 4F 均为「环境时序」或「交接文档自身触发」，**没有一项是 POV/姿势代码回归**；
> 四项对应测试单独复跑已全部转绿。
> 教训：交接文档也在隐私闸扫描范围内。写路径一律用 `<REPO>` / `<作品>`，不要写本机绝对路径或作品专名。

---

## 3. 问题 A：第一人称视角没有真正落地（本次核心）

### 3.1 用户要求（原话）

> 「第一人称视角的又没有考虑进去，别忘了第三人称是尽可能的完美呈现信息的视角，
> 而第一人称在此基础上再筛分的，要考虑 pov 角色当前的视角还要剔除信息。」

翻成工程口径：
1. **先按第三人称**把这一帧的**完整信息**建出来：所有在场角色、位置、朝向、接触点、
   道具、光线、服装状态——这是“完美信息”底稿。
2. **再做第一人称筛分**：以 POV 角色（叙事者）的眼睛位置/朝向为相机，判断
   **哪些信息看得见**（视锥、遮挡、身体局部是否在画面下缘），**看不见的剔除**；
   不是把第三人称镜头往近处推，也不是“把镜头搬到他背后”。

### 3.2 当前实现（代码事实）

| 位置 | 现状 |
|---|---|
| `image_prompt_profiles/_base.py:3458` `_viewpoint_clause` | 已经有**三步条款**：① 内容优先 → ② 数据视野朝向 → ③ 取景筛分。文字上与本要求一致。 |
| `image_prompt_profiles/_base.py:2551` `_first_person_framing` | 第一人称取景上限/近身三态（接触/风景/无证据）。 |
| `image_prompt_profiles/_base.py:2514` `_VIEWPOINT_FORBIDDEN_CAMERA` | 禁用机位表（`from behind`/`rear view`/`three-quarter back view`/`from above` 等）。 |
| `image_prompt_profiles/_render.py:390-419` | **只有 `anima_tags` 分支**消费禁表：`_first_person_strip_camera_direction_tags`、`_strip_bystander_camera_tags`、`_ensure_first_person_view_tag` 等机械守卫。 |
| `image_prompt_profiles/_render.py:427-429` | **`moss_caption` 分支只做 `_anonymize_prompt_names`，没有 POV 机械筛分/禁词审计**。 |
| `agency_scene_comfy.py:786` `_wb_first_person_frame_filter` | 只过滤 scene_spec 的 subjects/appearance，不检查最终 prompt 的机位措辞。 |
| `scene_illustration.py:2400` `frame_viewpoint_detail` | 判 `first_person/third_person`，但只决定“谁不入画/局部入画”，不建第三人称完整底稿。 |
| **新增** `agency_scene_comfy.py`（`build_shot_requests` 内） | 从该拍 `beat["camera_position"]` 下传 `scene_spec["camera_position"]`；图片编译第一次拿到**叙事者眼位**。 |
| **新增** `image_prompt_profiles/moss.py` `_system` | `viewpoint=first_person` 且有 `camera_position` ⇒ 追加「【第一人称·机位锁定】」：先在内部列全第三人称事实，再按该眼位筛分；禁止另选侧面/背后/上方旁观机位。 |
| **新增** `image_prompt_profiles/moss.py` `_user` | 用户载荷新增 `camera_position`。 |
| **新增** `image_prompt_profiles/_base.py:3458` `_viewpoint_clause` | 第一人称条款读取 `camera_position`，追加「叙事者眼位」锁。 |
| **新增** `scene_illustration.py:1090` `ANCHOR_INTENT_CONTRACT` | POV 的 `camera_position` 必须由叙事者当前身体位置推导；正文写「从身后/后入」不得写「侧前方」。 |

### 3.3 失败证据（本轮 4 张里 2 张直接命中）

| 图 | 实际 prompt 摘录 | 实际问题 |
|---|---|---|
| `-13-1`（图 01） | `A first-person ... Friedrich rests on hands and knees, face buried in the crook of her arm ... tight upper-body bust shot taken from the viewer's own eye level, her bare back and arched spine facing away toward the lens` | 机位像是从她后上方看她整条背，手/前臂撑地；**不是“POV 角色眼睛所在位置”的严格视锥**，且动作是手撑地（见 §4） |
| `-13-2`（图 02） | `first person view: the camera sits at the height of her reclining upper body ... she fills the central mass ...` | **成图是第三人称侧视**（她侧躺在长椅上、手臂垂下）。prompt 自己写的是“camera sits at her upper body height”，这是**外部机位**，不是她的眼睛。MOSS 分支没有机械 POV 审计，`first person view` 只是前缀标签 |
| `-13-3`（图 03） | `First person view ... a kneeling bride ... kneeling on concrete` | POV 口交方向基本对，但 **地面写成 concrete**，正文是木地板（场景事实未落地） |

> 结论：**不是 `_viewpoint_clause` 没写**（它已有三步），而是 **MOSS 交付链没有机械筛分/验收**，
> 且没有“第三人称完整底稿 → POV 筛分”的两阶段产物；模型可以在前缀写 `first person view`
> 的同时画一个第三人称侧视。

### 3.4 已落修法（2026-11-22 21:xx）与仍缺

**已落（代码层最小闭环）**：
- 图片编译拿到该拍 `camera_position`（叙事者眼位），MOSS/`_base` 两处 prompt 都锁死
  「从这只眼睛看出去」，并要求先在内部列全第三人称事实、再筛掉看不见的。
- 判据合同补「POV 机位必须由叙事者当前身体位置推导」，禁止把旁观机位冠以「叙事者视线」。

**仍缺（下一刀）**：
1. **结构化的第三人称底稿**：目前“列全第三人称事实”仍发生在模型内部，没有可审计的
   `canonical_scene` / `pov_visible_facts` 数据产物；模型不听话时仍可能漏筛。
2. **MOSS 最终稿机械审计**：`moss_caption` 分支仍没有 `anima_tags` 那套禁词守卫；
   若模型写出 `side view` / `from the side`，目前只能靠 prompt 约束。
   ⚠ 不要用“段落级关键词扫描推机位”（用户 2026-11-22 已否决，会以偏概全）；
   但可以审**模型自己的成稿**，命中则修复重写。
3. **逐拍视角一致性**：同一镜的 `video_beats[].viewpoint` 与 scene_spec.viewpoint 仍可能
   不一致（-13-2 的 beat 写“叙事者视线·侧前方”，图像编译器只拿到 scene 级 first_person）；
   本轮把 camera_position 下传后至少两者可对账，但还没有“beat viewpoint 必须等于 scene
   viewpoint”的硬闸。

### 3.5 建议修法（给接手人）

1. **两阶段产物**（推荐）：
   - `canonical_scene`：每帧先由判据产出**第三人称完整事实**（actors/positions/facing/
     contacts/props/light/cloth），不含机位；
   - `pov_frame`：以 `narrator_eye = (position, facing, height)` 为相机，做可见性筛选
     （视锥 + 遮挡 + 身体局部），输出**只含看得见的事实**；
   - 图片/视频 prompt 只吃 `pov_frame`，不吃 `canonical_scene` 的不可见项。
2. **MOSS 机械审计**（最低成本止血）：
   - 在 `_render.py` 的 `moss_caption` 分支复用 `anima_tags` 的 POV 守卫
     （禁 `from behind`/`rear view`/`three-quarter back view`/`from above`/`full body`/
     `wide shot` 等；确保 `first person view`/`pov` 正向标签幂等）；
   - 对 `summary.caption` 与每个 item caption 做机位词扫描，命中即修复重写或落本地兜底；
   - 对“第三人称侧视”类措辞（`side view`/`profile view`/`from her side`）按 POV 规则处理。
3. **可见性账本**：每帧记录 `narrator_eye`、`visible_entities`、`occluders`、
   `visible_body_parts`；prompt 里出现的每个实体/部位必须能在账本里找到依据。
4. **验收**：第一人称帧不得出现“外部机位看她的全身/侧身”；叙事者面部/躯干不得入画；
   场景材质（木地板 vs 混凝土）必须来自正文。

---

## 4. 问题 B：动作不对——手撑地/枕地，而不是放在臀部上

### 4.1 用户要求（原话）

> 「动作我发现也不对，是趴在和跪在地上，双手不是枕着地上，而是放在臀部上，
> 这样后续动作才能延伸。」

工程口径：
- 体位：**趴/跪在地上**（膝盖/小腿着地，胸腹可贴地或悬空，臀抬起）；
- 手：**放在臀部上**（可掰开/扶着/拍打），**不能撑地/枕在脸下**；
- 目的：**下一拍的手部动作可以自然延伸**（掰开、插入、拉扯、拍打），不需要先“把手从地上收回来”；
- 这是一个 **pose affordance（姿势可用性）** 要求，不只是画面美观。

### 4.2 失败证据

**正文（上游 roleplay 生成）**：

```
她愣了一下，随即两只手撑到地上，膝盖挪动，把腰塌下去，臀肉翘起来，
那副近两米的身子在木地板上缩成一条长长的弧。
```

→ 正文自己就写了 **两只手撑到地上**；图 01 的 prompt 进一步写
`rests on hands and knees, face buried in the crook of her arm`，图 01 也确实是手/前臂撑地。
**这不是图片编译层单独能修的**——正文已经把“手占住”写死了。

**图 02**：prompt 是 `lying back on a long wooden bench`，动作是仰躺，不是趴/跪；
说明这一镜的锚点选在了“长椅仰躺”而不是用户要的“趴/跪在地、手放臀上”那一拍。

### 4.3 当前代码为什么没挡住

| 位置 | 现状 |
|---|---|
| `scene_illustration.py:1090` `ANCHOR_INTENT_CONTRACT` | 要求 `image_facts` 3–8 条英文可见事实（含姿势/动作/衣物/道具），但**存量判据实际输出 0/51 覆盖**（用户之前的试点稿；本轮新判据是否给全需逐槽核对）。 |
| `image_prompt_profiles/_base.py` | `image_facts` 是内容段事实主路径；缺席时回退 narrative 正则/映射表。 |
| `shot_plan.py:1540/1557` `carry_entities/can_carry` | 只判“后续拍实体集合 ⊆ 前拍”，**不判手/膝/支撑面/姿势可用性**。 |
| `shot_plan.with_frame_focus` | 只承接“体位”，没有“手在哪、下一拍手要做什么”的合同。 |
| **新增** `shot_plan.presenting_pose_contract` | 趴/跪/伏 + 臀呈现 ⇒ 返回「双手放在臀部上（可扶着/掰开），不得撑地/枕臂」；明确写双手被绑 ⇒ 不覆盖。 |
| **新增** `with_frame_focus(..., pose_contract=...)` | 把上述合同写进【姿势可用性】；`build_shot_requests` 同时写 narrative 与 protected_narrative。 |
| roleplay 正文生成 | 没有“为下一拍预留手”的 affordance 指令；模型自然写成“手撑地”。 |

### 4.4 已落修法（2026-11-22 21:xx）

- 图片/分镜层已加 `presenting_pose_contract`：文本出现「趴/跪/伏/膝 + 臀肉翘/翘臀/臀朝」
  且 rating=nsfw ⇒ 落点块写「双手放在臀部上（可扶着/掰开臀瓣），不得撑地、枕在臂弯或占用双手；
  膝/小腿着地，臀抬起，保持下一拍可直接进入/掰开的姿势」。
- 真机合成用例（同 MOSS + GrayWill）成稿：
  `She lies prone over a long bench ... buttocks lifted high, both hands set on her own raised buttocks`；
  `hands and knees` / `forearms on the floor` / `hands on the floor` 均 False。
- **仍缺（根因）**：正文层还是会写「两只手撑到地上」；本轮只保证**图片提示词**覆盖成手在臀上。
  若用户要求正文也改，需要在 roleplay 侧加“姿势可用性”约束（preset 用户改 `ROLEPLAY_BASE`
  不生效，必须走预设内的对应段或 user 指令，见 §5.2）。

### 4.5 建议修法（完整版）

1. **正文层**（根因）：在 roleplay/system 或本轮用户指令里加一条**姿势可用性**约束：
   - 当下一拍需要手部动作（掰开/插入/拉扯/拍打）时，当前拍必须写成
     “跪/趴在地，双手放在臀上（或扶着臀/掰着臀），不用手支撑身体”；
   - 禁止“双手撑地/枕在臂弯/撑在长椅上”这类把手占住的写法，除非下一拍不需要手。
2. **判据层**：`ANCHOR_INTENT_CONTRACT` 增加必填 `image_facts`：
   `knees on the floor`、`hips raised`、`both hands on the buttocks`、
   `hands not supporting the body`、`no hand/forearm on the floor`；
   并要求 `subject_motion` 的**终点姿势**保留手部自由。
3. **分镜层**：加 `pose_affordance` 检查——若当前拍 `subject_motion` 终点手被占用，
   而下一拍需要手，则报警/改选锚点（不要在这一拍切）。
4. **图片层**：把“手的位置”作为**硬事实**写入 summary/item caption；
   出现 `hands and knees`/`forearms on the floor` 与 `hands on buttocks` 冲突时，
   以判据 `image_facts` 为准并修复重写。
5. **验收**：图 01 这类帧必须是“膝着地、臀抬起、双手在臀上/掰臀”，
   下一拍可以直接手部动作，不需要先起身或收手。

### 4.6 本轮真机验证（合成用例，1 次 MOSS 编译）

场景：`她趴在长椅上，脸埋在臂弯里，臀肉翘起来`；`viewpoint=first_person`；
`camera_position=叙事者视线·俯视，位于她身后半步，朝她的背与臀`；
rating=nsfw。MOSS + GrayWill（DeepSeek flash），2 次调用（外貌修复重写一次）。

成稿关键句：

```
First-person view ... looking down over her back toward her raised hips ...
She lies prone over a long bench, face buried in the crook of her folded arm,
spine arched, buttocks lifted high, both hands set on her own raised buttocks.
```

探针：`hands and knees` / `forearms on the floor` / `side view` / `from the side` / `camera`
全部 False；`looking down over her back` True；`hands set on ... buttocks` True。
保存：`prompts/moss_146_pov_pose.json`（本包已含）。

> 这是**合成用例**，不是存量 17 槽重跑；存量槽仍需重建/回填后才会带新的
> `camera_position` 与 `pose_contract`。

---

## 5. 其他必须知道的坑

### 5.1 本轮 17 镜，不是 7 镜

新正文 4357 字、58 个自然段；判据 `illustration.coverage` = **58/58 covered, 0 gaps**，
`illustration.emit_ready` = **17 个请求**。旧婚纱回只有 7 镜，是因为旧正文/旧判据不同。
**17 张图 + 每镜 2 次左右 LLM 调用**是本轮的实际成本；接手人若只想 7 镜，需在分镜合并/覆盖策略上另做决定。

### 5.2 逐镜 Profile-LLM 的预设没送达

`illustration.shot_profile_llm` 每条都是 `preset_delivered: false`。
说明本轮 per-shot `image_prompt_profiles.generate` 的 `ctx.preset_dir/name` 为空
（或 profile_wrap 未生效）。这不是 146 的回归，但会让 MOSS 编译在无防拦截预设下跑，
NSFW 稳定性/内容完整度都更依赖模型自觉。接手人应先查：
`build_shot_requests` 的 `_shot_preset_dir/_shot_preset_name` 来源，以及前端 agent 请求是否带 preset。

### 5.3 图片尺寸/画幅

MOSS 模板实际出 **1360×768**；请求的 9:16 只在 prompt 的 `[元信息]` 里。
旧图也是 1360×768，所以不是本轮新问题；但用户若要竖图，需要修
`ResolutionSelector` / 模板宽度 binding（已知待办）。

### 5.4 数据/回滚

- 旧轮备份：`_tmp/backup-save04-chat-before-146-batch.json`
- 新轮 4 张图：`userdata/pictures/<作品>/SAVE04/pictures/20261122_146_*.png`
- 13 个 pending 槽的 `promptId` 在 chat.json 里；ComfyUI 队列已清空，
  **不能靠“等队列”恢复**，要么重新提交这些 promptId（若 ComfyUI history 还有），
  要么重新生成整回（会再花 LLM 调用）。
- 旧 assistant `3c1966d7` 已被删除；要恢复旧轮，用备份覆盖 chat.json（先确认没有新的用户改动）。

### 5.5 未提交

146 的代码修复、actor_names 下沉、moss 语法修复全部**未提交**。
工作区还有大量此前未提交的改动（scene_illustration / shot_plan / image_prompt_profiles 等）；
接手人不要整体 `git checkout` 或 `git reset`，先按文件核对。

---

## 6. 复现 / 继续生成

### 6.1 起服务

```bash
# 后端（本轮手动启动，无 --reload）
cd <REPO>/backend
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010

# 前端
cd <REPO>/frontend
npm run dev -- --host 127.0.0.1 --port 5173
```

ComfyUI 8188 需已启动（本轮由 start-dev 拉起，后手动重启后端）。

### 6.2 本轮用过的驱动（可直接复用/改）

| 脚本 | 作用 |
|---|---|
| `_tmp/drive_146_batch_regen.mjs` | Playwright 打开 5173，点用户消息 `02e780df` 的「从此消息重新生成」，等 `turn.completed` + 插画链静默；75 分钟上限 |
| `_tmp/reconcile_146_batch.py` | 驱动页关闭后，按 chat.json 每个槽的 `promptId` 轮询 ComfyUI history，下载图片并写回 ready（4 小时上限） |

### 6.3 只重生成某一槽

前端点该图槽的「重新生成」会走 `/api/ai/prompt/profile`（`moss_caption`），
但**存量槽的 sceneSpec 是旧构建产物**；146 的 carry 只在 `build_shot_requests` 新构建时写入，
存量槽 retry 不会自动带 carry。要让存量槽也带，需要数据回填（未做）。

---

## 7. 需要用户/接手人拍板的点

1. **第一人称**：走“两阶段（第三人称底稿 → POV 筛分）”还是先做“MOSS 机械禁词审计”止血？
   两阶段更正确，但要改判据产物结构与 scene_spec 合同。
2. **动作**：姿势可用性约束放在 **roleplay 正文生成**、**判据 `image_facts`**、还是 **分镜
   `pose_affordance`**？三处都相关；最小可用是先改正文层 + 判据必填手部事实。
3. **镜数**：婚纱回要 17 镜还是收敛到 7–10 镜？17 镜的成本/时长是本次中断的直接原因之一。
4. **画幅**：要不要本轮一并修 9:16（ResolutionSelector binding）？不修则继续 1360×768。
5. **旧轮**：保留新正文，还是回滚到旧 `3c1966d7`？备份已就绪。

---

## 8. 包内文件

```
HANDOFF.md                       ← 本文
new_round_text.md                ← 新 assistant 正文（4357 字）
images/contact_sheet.png         ← 4 张已生成图 2×2 联系表
images/20261122_146_*.png        ← 4 张原图
prompts/completed_prompts.json   ← 4 张已完成图的实际 MOSS 提示词（从 ComfyUI history 取）
prompts/submitted_prompts.json   ← 12 条 trace 可追到的提交提示词（-13-5..-13-16）
prompts/evidence_events.json     ← 新回合 24 条 illustration/turn 事件
prompts/moss_146_real.json       ← 146 修复的真机编译验收稿（木板→地面）
prompts/moss_146_pov_pose.json   ← POV 眼位 + 姿势合同真机合成验收稿
logs/driver.log                  ← UI 驱动日志（点击/等待/中断）
logs/reconcile.log               ← 收口日志（4 ready / 13 pending）
```

> 备注：`-13`..`-13-4` 的图片 prompt 由前端直接提交，未进 `illustration.submitted` trace；
> 其中已完成的 4 张可从 ComfyUI `/history/<promptId>` 取到（已放入 `completed_prompts.json`），
> 未完成的 13 张需要重新提交/重新生成才能拿到 prompt。
