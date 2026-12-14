# NSFW 插画链交接：现象解析与后续改进方案（2026-11-23）

> **这份文档给谁**：交给**另一个会话**实施。
> 写它的人只负责「把现象拆干净、把方案定到位」，不再改代码。
> 目标仓库：`<REPO>`（Windows / Python 3.13 / Node 22）。不含 API Key、不含本机绝对路径、不含作品专名。

---

## 交接基线（2026-11-24 · 最终代码逐字节）

| 项 | 值 |
|---|---|
| 后端全量 | **6874 passed / 1 skipped / 0 failed**（22:04） |
| 预检 | Demiurge 后端 uvicorn 已停；无并行 pytest；工作区快照跑前跑后一致 |
| 工作区快照 | `9D70BDA5F4DE37BB23EEBFC85FE933750EA24D2C9790174814F3FB0A41FBA474`（跑前=跑后） |
| 工作区状态 | 未提交；`git status` 274 条；`git diff` 哈希 `2c5b399c991f5fe176ef6421f29aad169a1cfb60` |
| T8 离线冒烟 | `critical_ok=true`；shots 10 / scenes 2 / `wire_channels_consistent=true` / state 6/6 |
| 定向回归 | video_merge 15 passed（含 4 条真机）；scene_illustration 212 passed；shot_sequence 37 passed |
| 前端 | T13 已落地（云端单图能力标注 + move 提示本轮聚合）；定向 vitest 87 passed（cloudVideoNotice 6 / MediaInsertModal 35 / useChatSession.contract 46），`tsc --noEmit` 通过 |

> **待办状态**：5 条全部完成（预检 / 全量 / 回填自验 / shot2 自验 / T13 前端）；
> 其余 3 项（成片端到端 / T9 多包 / T5-b）为「卡外部条件」，**不是未做**。
> 不要看到 todo 列表就以为还有一堆活。

⚠ 唯一 skipped 是环境依赖项（本机缺对应工具链），不是代码红。
⚠ T13 是纯前端改动（不碰 `video_gen` / provider payload / 后端事件）：22:04 的后端全量基线仍然有效，
但**工作区快照已随本轮变更**，不再等于上表旧值。

---

## 0. 一页结论

这条链（角色扮演正文 → 判据出锚点/姿势事实 → 全局模式分镜 → 逐镜图片提示词 → 视频提示词）**结构已经完整，但「事实」这一层还有三个洞**：

1. **判据会凭空补事实**（原文没写手，判据输出「手在身前撑着」）；
2. **事实进图片层没有出处闸**（于是英文硬事实写错方向，成图手在前）；
3. **体检发现了问题但没接进生产构建**（只在审阅页可见）。

已修的部分（POV 覆盖、场景切分、审阅页、体检判据纠偏）不再重复做——见 §3。
待办按优先级排成任务卡——见 §4。**第一条任务就是修 1、2 这两个洞。**

---

## 1. 判断标准（先看这条，否则会走回头路）

这条链上「一个事实」有三个属主，各自说不同语言：

| 属主 | 语言 | 例子 |
|---|---|---|
| 正文（roleplay） | 中文叙事、**角色自身坐标系** | 「她把双手贴到自己臀肉上」 |
| 判据（LLM） | 中文分句 → 英文枚举 | `pose_facts.hands = [{relation: behind_body}]` |
| 图片编译 | 英文名词短语、**画面坐标系** | 「her back toward the viewer, hands behind her」 |

**所有「位置/朝向/动作错」的现象，都是这三者没对齐。** 修的时候必须问：改的是哪个属主？
只改词表＝只影响一个属主，另两个照旧 ⇒ 同类问题换个动作就复发（已经复发过三次）。

第 149 刀引入的 `pose_facts` 就是为这件事：**它是唯一翻译层**（`backend/app/services/pose_facts.py`）。
新代码不许绕过它自己判「手在哪/朝哪」。

---

## 2. 现象台账（NSFW 特有 + 通用）

> 「状态」列：**已修**＝代码已落并有测试；**部分**＝只修了一层；**未修**＝待办。

| # | 现象（用户视角） | 根因（工程口径） | 状态 |
|---|---|---|---|
| **P1** | **手的位置总错**：该在臀上/身后，成图在身前或撑地 | ① 判据**凭空给 hands**（原文无手部线索）② `relation` 判错（跪趴翘臀判成 `in_front`）③ 正文与姿势合同冲突时**没有仲裁者**（第 149 刀补了 `arbitrate_text`，但幻觉事实会先污染它） | **部分**（体检层有出处闸，判据层没有） |
| **P2** | 第一人称不落地：稿子写 `first person view`，成图是第三人称侧视 | 第 66 刀起 `moss_caption` / `natural_language` 只有**指令层**、无**成稿机械层** | **已修**（第 147/148 刀） |
| **P3** | 动作承接断裂：下一拍要用手，上一拍手被占死了 | 图片错误被视频契约「首帧逐字复现图片1」**固化**成时间起点 | **部分**（体检可预警，未接生产） |
| **P4** | 审阅稿场景锚全一样、镜号全 0 | 换场只认**显式转场词**，主体「走出空间」判不出；场景锚里混进 `roleplay` 的 `<content>` 标记 | **已修**（第 151 刀） |
| **P5** | 模型模仿提示词里的露骨示例 | 落点块的 `()` 举例用了真实 NSFW 桥段 | **已修**（改中性示例） |
| **P6** | 防拦截预设没送达逐镜编译（`preset_delivered=false`） | per-shot `image_prompt_profiles.generate` 的 `ctx.preset_dir/name` 为空 | **已定性（第 160/161 刀）：不是预设没送达，是 moss 分支没写报告字段** ⇒ 已补 `preset_status`/`preset_error`/`preset_name`，真机待确认 |
| **P7** | 请求 9:16 出 1360×768 | MOSS 模板 `ResolutionSelector` 绑定 | **未修**（既有问题，非本轮引入） |
| **P8** | NSFW 内容被淡化/删减 | NSFW 完整性只靠 prompt 条款，成稿无机械核对 | **未修** |
| **P9** | 露骨程度与预设不匹配（同一正文换个模型就变味） | 预设只影响 system 包装，不影响事实层判定 | 设计如此，记录在案 |

### 2.1 NSFW 专属的额外风险（接手必须知道）

> ⚠ **2026-11-23 更正（第 160/161 刀）**：`preset_delivered=false` **不是**「预设没送达」。
> `moss_caption` 在 `_render.generate` 里有早返回分支，该分支从不写这个字段 ⇒
> **整条 moss 路径上它恒为 False**（报告字段缺口，不是预设问题）。离线取证：真目录 + 真名
> ⇒ `assembled`。因此下面这条「先查 `preset_delivered`」的指示**作废**，改为查三字段
> `preset_status`/`preset_error`/`preset_name`（见手册 03 §49.14–§49.16）。
> 凡以旧 `preset_delivered` 为证据的结论（本节原第 1 条、§4 T6 的现象描述）一并作废。

- **防拦截预设**：没有预设 ⇒ 云端模型静默净化内容，成稿看起来「正常」但少了关键动作。`P6` 未修前，任何「内容不完整」的结论都要先查 `preset_delivered`。
- **隐私闸会扫文档**：`tests/test_release_preflight.py` 会把仓库里的 `.md` 一起扫，**写本机绝对路径或作品专名会让全量测试变红**。本文件用 `<REPO>`/`<作品>`/`<角色>` 占位，请保持。
- **NSFW 判据不能靠词表收敛**：用户 2026-11-22 明确否决「用段落关键词反推机位/姿势」（会以偏概全）。只允许：**封闭枚举 + 出处校验 + 冲突仲裁**。

---

## 3. 已完成的刀（不要重复做）

| 刀 | 落点 | 锁 |
|---|---|---|
| 147 | POV 成稿审计覆盖全部模板：`pov_local_repair` / `pov_ensure_declaration` / `pov_violations`（`image_prompt_profiles/_base.py`）；视频侧 `frame_limb_facts` 支持 tag / 布局 JSON / 散文三形态（`video_prompt.py`） | `tests/test_pov_audit_all_profiles.py` |
| 148 | `pov_finalize` 按**输出形态**分派（不看 profile 名单），接在 `complete_field_coverage` 入口 ⇒ 任何模板（含用户自建 `system_text`）自动覆盖 | 同上 |
| 151 | `shot_plan._space_exit_cue`（隐含换场）+ `_strip_markup`（剥 `<content>`）；新模块 `shot_audit.py`（L2 体检：purpose / info / free_dof ⊇ next_need / 六个体检码） | `tests/test_shot_audit.py` |
| 152 | POV 审计按 `allow_repair` 分流：全局模式（`allow_repair=False`）进 errors 走本地兜底；高潮点（`True`）只记 `report["pov_warnings"]` ⇒ 不浪费 token | 同上 |
| 153 | `backend/scripts/build_review_audit.py`：从 trace 或判据产物生成审阅页，含体检列与**盲区提示** | 手工验证 |
| 154 | 用「最好那版正文」重跑判据（11 镜，全部带 `pose_facts`），产出 `_tmp/shot_plan_v5_154.json` | — |
| 155 | 用户纠偏：**抓床单不是「手被占用」**；`next_need` 只认 `tearing`/`reaching`；新增 `hands_sourced` 出处闸（仅体检层） | `test_shot_audit.py` 22 条 |

**别做的事**：
- ⛔ 不要给 `natural_language`/`moss_caption` 再单独加守卫（第 148 刀已按形态统一）
- ⛔ 不要用段落关键词反推机位（用户已否决）
- ⛔ 不要把「抓握」算成「手被占用」（第 155 刀的教训）
- ⛔ 不要在文档里写本机路径/作品专名（隐私闸）

---

## 4. 待办任务卡（按优先级）

### T1 · 判据出处闸下沉（最高优先，直接治 P1 根因）

| 项 | 内容 |
|---|---|
| **现象** | 原文一个字没提手，判据仍输出 `hands=[{relation: in_front, action: supporting}]` ⇒ 英文硬事实写成「手在身前」，成图手在前 |
| **证据** | 第 155 刀真机回放：11 镜里 2 镜触发 `POSE_FACT_UNSOURCED`，其中一镜原文是「双膝跪地、上身趴下、脸贴床单、屁股翘高」——**完全没提手** |
| **落点** | `backend/app/services/scene_illustration.py` 约 :1589（判据归一化唯一入口：`"pose_facts": _pose_facts.normalize(value.get("pose_facts"))`） |
| **做法** | 给 `pose_facts` 加一个**出处校验**（可复用 `shot_audit.hands_sourced` 的词表，但词表应下沉到 `pose_facts.py` 作单一属主）：<br>· 本帧文本无 `手/指/掌/腕/臂/撑/扶/抓/握/按/抱/搂/掰/撕/拿/提/扣/推/拉…` 任一线索 ⇒ **丢弃全部 `hands`**（`support`/`facing` 保留，它们常有画面依据）<br>· 丢弃时写 `report["pose_facts_dropped"] = [...]` 供 trace 观测 |
| **验收** | ① 第 154 刀那批 11 镜重跑（或离线回放 `_tmp/shot_plan_v5_154.json`）后，「手在身前」不再出现在图片 narrative/protected；② 新增测试：无出处 hands 被丢弃 + 有出处保留；③ `tests/test_pose_facts.py` 全绿 |
| **风险** | 词表漏字会误丢真实手部事实（如「环住」「箍住」）⇒ 宁可**多收词**、少丢；丢弃只影响 hands，不动 support/facing |
| **依赖** | 无 |

### T2 · `relation` 校准（治 P1 第二因）

| 项 | 内容 |
|---|---|
| **现象** | 跪趴 + 臀朝上（`support=knees`, `facing=away_from_viewer`）时，手不可能 `in_front`；判据却常给 `in_front` |
| **做法** | ① **合同层**：`ANCHOR_INTENT_CONTRACT`（`scene_illustration.py` 约 :1105）补一句硬约束：「`support∈{knees}` 且 `facing=away_from_viewer` ⇒ `hands.relation` 只能是 `behind_body`/`on_floor`/`at_side`，禁止 `in_front`」<br>② **代码层**：归一化时做**冲突检测**（不是猜）——命中上述组合且 `relation=in_front` ⇒ 该条 hand 降级为「只保留 action、丢 relation」，并记 `report["pose_conflicts"]` |
| **验收** | 冲突组合不再产出 `in_front`；`test_pose_facts.py` + `test_scene_illustration.py` 全绿；真机回放 11 镜无冲突残留 |
| **风险** | 「跪着但手在身前（抓着对方）」这种**真的存在**——所以只做冲突**降级**（丢 relation 保 action），不做改写 |
| **依赖** | T1（先有出处闸，冲突检测才不会被幻觉喂数据） |

### T3 · 体检接进生产构建（治 P3「看不见」）

| 项 | 内容 |
|---|---|
| **现象** | `shot_audit` 只在审阅页跑；真实构建时 `HAND_OCCUPIED` 这类阻断没人知道 |
| **做法** | 在 `agency_scene_comfy.build_shot_requests` 建完 `pre_plan` 之后跑一次 `shot_audit.audit_plan(plan.items)`，把 `blocker` 合并进既有 `plan.warnings`（**不要新增 trace 事件**——新增事件要双端同步，架构合同不允许随手加） |
| **验收** | 真机构建一次，trace 里能看到 `HAND_OCCUPIED` 文案；既有 `illustration.*` 事件字段不变；全量 pytest 不新增红 |
| **风险** | 建议先只写 warning 不阻断；确认误报率后再决定是否升级成硬闸 |
| **依赖** | T1/T2（否则会把幻觉判成阻断，第 155 刀已踩过） |

### T4 · L1 场景层补全（接场景图/3D 的前置）

| 项 | 内容 |
|---|---|
| **现状** | L1 只做了「隐含换场 + 标记清洗」；缺**地标坐标 / 光 / 在场角色集** |
| **做法** | 扩 `shot_plan.assign_scene_anchors` 的产物：每场景输出 `{anchors: [地标], light, actors_present}`；`<作品>` 侧的在场角色从 `[在场]` 括注解析（已有 `parse_wardrobe_anchors` 同源） |
| **验收** | 场景卡里能看到地标/光/角色集；切换判据不退化（第 151 刀的反例锁仍绿） |
| **风险** | 与 `scene_card` 有职责重叠 ⇒ 先查 `scene_card.py`，不要造第二份 |

### T5 · 场景图 → 简易场景（cloud 形态）

| 项 | 内容 |
|---|---|
| **背景** | 全局模式有两态：`reference_form = local | cloud`（`scene_illustration.py` 约 :1285）。**cloud 才出场景图**，这是我们唯一有"空间真源"的一支 |
| **做法** | ① 云端场景图 → 抽空间事实（地标/尺度/朝向）<br>② 落成最小结构（可对齐 `<外部项目>/references/minimal-scene-spec.json` 的形状：`scene.units/up_axis/fps` + `assets[]` + `shots[]`）<br>③ **不自造 schema**：外部项目 `scene-contract.schema.json`（版本 1.1）顶层是 `scene/assets/shots/sequence/events/continuity/budgets`，`shots[]` 里有 `dramatic_intent`（≈我们的 `purpose`）、`shot_size`、`camera.lens_mm`、`path.type`、`continuity_links` |
| **验收** | 能把手上一轮的场景锚 + 角色位姿导成那份 schema 的合法 JSON（用对方的 `validate_previs_fast.py` 校验） |
| **风险** | 别为了对齐 schema 而改动现有字段名（`purpose` 等已在测试里锁住）⇒ 只做**导出层**映射 |

### T6 · 防拦截预设送达（治 P6）

| 项 | 内容 |
|---|---|
| **现象** | 逐镜 `illustration.shot_profile_llm` 全是 `preset_delivered: false` |
| **做法** | 查 `build_shot_requests` 的 `_shot_preset_dir/_shot_preset_name` 来源，以及前端 agent 请求是否带 `preset` |
| **验收** | 真机一轮里 `preset_delivered: true`；NSFW 完整度对比（同正文有无预设各一次） |
| **风险** | 无预设时模型净化内容，任何「内容缺失」结论都要先排除这一项 |
| **结论（2026-11-24）** | **结案**。T8 离线冒烟走真实 `build_shot_requests` 编译：`preset_status=assembled`、`preset_delivered=true` 各 **10/10**（源包 11 锚，C 去重 1 个幽灵镜）；预设 `GrayWill-0.46-demiurge`。历史 `preset_delivered=false` 判断作废。 |

### T7 · 3 条既有红测试裁定（阻碍门禁干净）

| 项 | 内容 |
|---|---|
| **现象** | `tests/test_image_prompt_profiles.py` 三条锁的是 `moss_caption` 的**旧措辞**（第 55/73/146 刀时代），而第 149 刀已把 `moss._system` 的机位条款改成「允许 `from behind`/`rear view`」 |
| **做法** | 二选一：① 把三条测试断言更新到新措辞；② 回退 `moss` 措辞（会重新踩 P2）。**建议 ①**，并在测试 docstring 写清是哪一刀改的 |
| **验收** | 全量 pytest 0 红 |
| **风险** | 改测试必须**只为对齐已确认的新口径**，不许为了让测试变绿而放宽语义 |

### T8 · 存量槽回填 / 重跑决策（业务侧）

| 项 | 内容 |
|---|---|
| **现状** | 旧轮 13 槽只有 2 个残留 `sceneSpec` 且 `pose_facts=None` ⇒ **无法体检** |
| **建议** | 不回填（回填＝用新判据重判旧正文，锚点可能全变）；用**用户认可的那版正文**重跑一轮（第 154 刀已验证可行：11 镜/125s/全部带 `pose_facts`） |
| **待定** | 镜数（11 vs 17）、画幅（9:16 先修再跑？） |

### T9 · NSFW 完整性机械核对（治 P8，风险最高）

| 项 | 内容 |
|---|---|
| **现象** | 正文写了的行为/结果，成稿可能被淡化或省略，且无机械核对 |
| **现状** | 只有 prompt 条款 + `rating=nsfw` 完整性要求；无成稿判据 |
| **建议** | 先做**可观测**：成稿里对「正文出现的行为动词」做封闭表覆盖率统计（只统计、不判死），跑几轮看真实分布再决定是否判死 |
| **风险** | ⛔ 不许做「语义完整性判断」（会误伤含蓄写法）；只做封闭词表覆盖 |

---

## 5. 接手会话必须遵守的规则

1. **判据只读本帧文本**。上一轮我（写这份文档的人）把旧案例的桥段套进了新正文的判断里，误报了两个 blocker——用户当场指出「明明文章都不一样了」。**同一个体位，完全不同的事实**。
2. **先取证再改**。真实锚点回放（`_tmp/shot_plan_v5_154.json`、`build_review_audit.py --anchors`）比读代码猜快得多，也能立刻暴露误报。
3. **诊断器宁缺勿猜**。缺判据时不报（`NO_POSE_FACTS` 只报「有人物但无姿势事实」），别用「可能」「大概」造结论。
4. **改动只作用全局模式**。用户明确：高潮点只是定格画面，不为全局推理多花 token（第 152 刀的分流是范例）。
5. **每刀配门禁**：定向测试 + `ruff` + 必要时全量；文档与 memory 双绑定（`docs/tech-manual/` + `docs/memory/MEMORY.md` + 根 `MEMORY.md`）。
6. **诚实报红**：既有红要单独列，不许把「部分通过」说成全绿。

---

## 6. 已知坑

- **审阅稿生成器**：产出 `shot_plan_review_all.html` 的原脚本**不在仓库**（全仓搜「本轮审核结论」零匹配）。替代品是 `backend/scripts/build_review_audit.py`（两种输入：trace / 判据产物）。
- **`ShotPlanItem` 没有 `pose_facts` 字段**（它是锚点字段）⇒ 体检要走 `audit_plan_items(plan, anchors)` 或自己拼视图。
- **`allow_repair` 是两条链的分水岭**：`agency_scene_comfy`（全局模式）= `False`；`agent_context_assembly`（高潮点）= `True`。任何「审计要不要触发重写」的判断都看它。
- **`<content>` 标记**会混进场景锚/提示词（第 151 刀已剥，但上游正文仍带）。
- **`_FP_UNCOVERED_PROFILES` 已清空**且不应再被写入：第 148 刀改成按形态分派，新增 profile 只要输出是「两行 tag / 散文 / JSON」之一就自动覆盖。
- **`docs/tech-manual/`、`docs/memory/`、`_tmp/` 都在 `.gitignore` 里**（本地真源，不入库）；`docs/handoff-*` 不入库但**会被隐私闸扫**。

---

## 7. 验收与门禁基线（供接手对照）

| 项 | 上次结果 |
|---|---|
| 全量 pytest | 6695 passed / 5 skipped / 0F（第 148 刀）；之后定向集 1249–1388 passed |
| `test_shot_audit.py` | 22 passed |
| `test_pov_audit_all_profiles.py` | 20 passed |
| ruff | All checks passed（含 `scripts/build_review_audit.py`） |
| lint-imports | 18 kept / 0 broken |
| mypy | 330 files / 9 errors＝既有 4 文件欠账（`media_metadata`／`asset_import`／`moss_layout`／`chat_initiative`），与插画链无关 |
| 既有红 | 3 条（见 T7） |

---

## 8. 建议的第一轮动作（给接手会话）

```
1. 读本文件 + 手册 docs/tech-manual/A-roleplay-illustration/03-backend-illustration-pipeline.md §46–§49.8
2. 跑一次基线：pytest tests/test_shot_audit.py tests/test_pov_audit_all_profiles.py -q
3. 做 T1（判据出处闸下沉）→ T2（relation 校准）
4. 用 `_tmp/shot_plan_v5_154.json` 回放验证「手在身前」消失
5. 再决定 T3（接生产构建）
```

**不要一次做多张卡**：这条链每条判据都有历史教训，一张卡一次门禁最省时间。


---

## 9. T9 已落地：NSFW 完整性「只观测」（2026-11-24 · 第 163 刀）

新模块 `backend/app/services/nsfw_coverage.py`：

- `NSFW_ACTIONS`：15 个封闭行为组（penetration / oral / hand_stroke / breast / tear /
  spread / spank / bind / kiss / bite / pin / climax / wetness / vocal / undress），
  每组 `(中文线索, 英文线索)`，任一命中即算「这一组出现在这段文本里」；
- `missing_actions(narrative, prompt)`：正文命中、成稿未命中的组名；
- `coverage(...)`：给 trace 的紧凑摘要 `{written, kept, missing}`。

**接线两处（避开早返回陷阱）**：

| 路径 | 位置 | 统计对象 |
|---|---|---|
| `moss_caption` | `moss.generate_layout` 末尾 | assemble 后的布局 JSON |
| 散文档（natural/krea/niji） | `_render.generate` 的 `prompt = _normalize(...)` 之后 | 归一化后的成稿 |

⚠ **为什么必须两处**：`moss_caption` 在 `_render.generate:957` 就 `return generate_layout(...)`，
走不到函数尾部 —— 这正是 T6 那个"报告字段谎言"的同一个坑。任何**观测字段**都要按
「这条路径走不走到」来落，不是「函数里有没有」。

**门与边界**：只在 `rating=nsfw` 统计；不判死、不触发 repair、不改成稿；空正文/空成稿 ⇒ 空表。

**门禁**：`tests/test_nsfw_coverage.py` **8 passed**；相关 6 套 **867 passed**；ruff ✓；
`mypy app` **9 errors / 4 files**（见 §11 命令口径差异）。

**它只回答「少了哪些组」，不回答「为什么少」** —— 三个可能原因（判据没给事实 / 体检没抓到 /
模型被净化）要靠 T6 的 `preset_status` 与 T1–T3 的事实链分别排除。

**2026-11-24 分档重算（第 167 刀 · T9 复核）**

- 指标拆两档：`state`（图片链：pin / breast / tear / spread / bind / wetness / undress /
  bite / kiss）与 `process`（视频链：penetration / oral / hand_stroke / spank / climax /
  vocal）。`coverage()` 默认只算 state，视频链用 `process_coverage()`。
- 抽验修掉四类假象：① 编译后 narrative 的【本帧落点】指令示例词（「压住」）被算成正文；
  ② `This frame's fixed pose facts:` 机械行被算成正文；③ 词表漏词（捅到底 / is inside /
  buried deep / taking him deep / pulled open）；④ 环境/机械声（啾啾叫、锁扣的声音、
  一点声音都没有）被算成人声/咬。
- 修复前分布（源包 11 锚 → C 去重后 10 镜，真实构建）：**state 6 written / 4 kept（67%）**，
  missing = `breast 1 + wetness 1`（shot 2，成稿只写 "a very full bust"、没有暴露/湿痕，
  属真实丢失）；**process 0 written / 0 kept**（单镜 narrative 这一 scope 没有过程词；
  旧「penetration 11/11 全缺」是假象，不是缺陷）。
- **定案：state_coverage 不升硬闸。** 理由：n=6 太小；指标一天内修掉 4 类误报；
  process 分母为 0。继续观测，累计 ≥3 包 / ≥30 条 state 期望再评估；将来若升闸，
  只闸 state，且只对高精度组（breast / wetness / tear）先试。

**shot 2 深挖（第 168 刀 · 共性根因）**

- **根因**：判据 `image_facts` 只覆盖锚点首句的服装/道具名，同段后文的
  「领口低 / 乳头凸点 / 衬湿透」没有进入事实列表；成稿编译器忠实使用了给到的事实，
  所以只剩角色卡外貌锚里的 `a very full bust`。
- **排除项**：不是第一人称筛分（shot 2 是全身帧，被剔的是下半身
  `veil falling to her waist`，暴露/湿透事实从未在 `image_facts` 里）；
  不是 MOSS 槽位（本镜走 anima 直采；MOSS 的 entities/bbox 同样没有「湿透衬布」
  实体槽，属同一条上游事实缺口）。
- **修法（通用，不是 shot 2 特判）**：`scene_illustration.backfill_state_facts()`
  在 `_wb_comfy_scene_spec` 进筛分/编译器前，按四个通用状态维度（湿透 / 暴露 /
  敞开 / 移位）从正文证据补一条英文事实；只对 `rating=nsfw` 生效，已有同义事实
  或草稿标记时不重复。
- **复测**：T8 重跑 state **6 written / 4 kept → 6 / 6**，`breast`/`wetness` 缺失清零；
  backfills=2（shot 2）。prompt 已实证含 `wet translucent fabric over her chest` 与
  `exposed breasts above a low neckline`——是成稿真的修好，不是指标口径变化。
- **定案不变**：仍不升硬闸（单包 n=6，继续观测）；这次 4/6 是真缺陷，已由通用回填修掉。

---

## 10. 视频链核实（2026-11-24）：主断点属实，另两条一并确证

> 已核实：另一会话交来的视频链报告**成立**，且根因比"忘了写"更明确——**两端契约不同步**。

### 10.1 主断点（确证）

`backend/app/services/chat_stream_protocol.py` 的 `illustrate_request` 分支，白名单只有：

```
prompt / motion / actors / scene_spec / offset / turn_id
+ video_mode / first_frame_desc / last_frame_desc / prev_tail_desc / last_frame_url
+ video_prompt / transition / transition_video_prompt
+ video_params / transition_video_params / id
```

**没有**：`shot_sequence_id`、`shot_index`、`shot_total`、`shot_type`、`shot_duration_s`、
`image_key`、`incoming_shot_index`、`incoming_shot_type`、`image_channel`、`video_channel`、
`bridge_prev_slot`、`batch_index`。

而前端 `frontend/src/api/chatStreamProtocol.ts:255-266` **逐个在解码**这些字段。

⇒ 内部请求里有（`roleplay_turn.py` 与 `agency_scene_comfy` 都在写），SSE 层没人拦，字段蒸发。
前端 `useIllustrationChain.ts:255`：

```ts
const isShotSequence = videoMode === "shots" && !!shotSequenceId;
```

⇒ `false` ⇒ 不建 `:video`/`:move` 副槽 ⇒ 不逐镜提交视频 ⇒ 合并 barrier 永远不满足 ⇒ 无成片。

### 10.2 连带①：`establish` 被前端解码丢掉（确证）

```ts
...(data.shot_type === "cut" || data.shot_type === "move" || data.shot_type === "move_single"
  ? { shotType: data.shot_type } : {}),
```

**`establish` 不在白名单** ⇒ 开场环境镜丢镜型（该镜的视频分支会走错）。

### 10.3 连带②：副槽未带 `shot_total`（代码路径可信，待实施方自验）

`frontend/src/lib/shotSequence.ts:37` 用 `Math.max(total, part.shotTotal || 0)`；
若 `:video`/`:move` 副槽 part 不带 `shotTotal`，总镜数只由锚点图槽贡献 ⇒ 锚点图被重生成/删除时
barrier 判定会漂。

### 10.4 核实方法（给实施方复现）

最小回放：构造一个带分镜字段的 `illustrate_request`，走一遍 `chat_stream_protocol` 的编码，
打印 wire 字段集，与前端解码白名单逐项比对。**补测试时照前端
`frontend/src/lib/useChatSession.contract.test.ts:65` 那份字段清单对齐**——它已经把两端该有的
字段名列全了，后端缺的就是它。

---

## 11. 视频链任务卡（T10–T14，按优先级）

### T10 · SSE 契约补齐（P0，主断点）

| 项 | 内容 |
|---|---|
| **落点** | `backend/app/services/chat_stream_protocol.py` 的 `illustrate_request` 分支 |
| **做法** | 加一个**类型化白名单**（与现有 video 字段同风格）：字符串非空才带 / 数字 `isinstance(int, float)` 才带。字段：`shot_sequence_id`, `shot_index`, `shot_total`, `shot_type`, `shot_duration_s`, `image_key`, `incoming_shot_index`, `incoming_shot_type`, `image_channel`, `video_channel`, `bridge_prev_slot`, `batch_index` |
| **验收** | ① wire 里出现 `shot_sequence_id`；② **后端契约测试**照前端那份字段清单逐项断言（现在后端没有这条测试，就是它缺失的原因）；③ 前端 `isShotSequence=true` 的集成路径有测试 |
| **风险** | ⛔ 不要"顺手"把 `motion` 等既有字段的默认值改掉；⛔ 新字段必须是**可选**（旧前端忽略），不改 `_wire` 的形状语义 |

### T11 · `establish` 解码（P0，连带①）

| 项 | 内容 |
|---|---|
| **落点** | `frontend/src/api/chatStreamProtocol.ts` 的 `shotType` 条件 |
| **做法** | 白名单加 `"establish"`（类型定义里已有该值，只是条件漏了） |
| **验收** | 建立镜 part 的 `shotType === "establish"`；`useIllustrationChain` 的 establish 分支测试（已有 `useIllustrationChain.test.tsx` 里的 establish 用例，补解码侧） |

### T12 · 副槽携带 `shotTotal`（P1，连带②）

| 落点 | `frontend/src/lib/useIllustrationChain.ts` 挂 `:video`/`:move` 副槽处 |
| 做法 | 副槽 part 带上 `shotTotal`（与锚点图槽同值） |
| 验收 | `shotSequence.ts` 的 barrier 在"锚点图槽缺失、副槽齐全"时仍能算出总镜数 |

### T13 · 云端视频双帧（P1，只管视频侧）

现状：云端分支只提交一张图 ⇒ `move` 的双帧语义只在 ComfyUI 路径成立。**前端诚实标注已落地**
（MediaInsertModal / ModelsPanel 能力边界 + move 提示按本轮聚合，2026-11-24）。做法：先**确认
Provider 参数协议**（`image[]` 多图接口不足以证明"首帧/尾帧"语义），拿到语义后再接结构化参数。
**没有协议前不要写提示词假装有双帧**（现有代码在这点上是对的，保持）。

> ⚠ **2026-11-24 收窄**：本卡**只管视频侧双帧**（等 Provider 协议）。
> 图片侧的物料接线（场景图 / 角色状态图 / 分镜图 img2img / 前端参考图上传）全部在
> §13 的 T15–T19，不要在两处各做一遍。

### T14 · 后处理层（P2）

`video_merge.py` 现在只做硬拼接（参数不一致以首段为准重编码，`-an` 删音轨），无转场/字幕/调色/混音。
要做的顺序：**先定音轨策略**（现在是删掉），再谈淡入淡出与字幕——否则做了转场也没声音。

---

## 12. 门禁命令口径差异（必须先统一，否则"0 红"不可比）

- 本会话跑 `cd backend && .venv/Scripts/mypy app` ⇒ **333 files / 9 errors / 4 files**
  （`media_metadata` / `asset_import` / `moss_layout` / `chat_initiative`，都是既有欠账）。
- 交接方报「295 files / 0 error」⇒ **命令或范围不同**。

⚠ 两边跑的如果不是同一条命令，"我这边全绿"就没有意义。**建议把门禁命令写死在手册里**
（`pytest` / `ruff` / `mypy` / `lint-imports` 各一条），所有人都跑同一条，报数才可比。

其余门禁口径沿用：
- 全量 `pytest`：红即新问题（跨进程三条已由 file_lock 修复归零，若再出现先查 `PermissionError: .lock`）；
- `ruff check app tests`：必须 All checks passed；
- `lint-imports`：18 kept / 0 broken。

---

## 13. 链 2 核实与修复任务卡（2026-11-24 · 用户定案后新增）

### 13.0 两条链的准确定义（**推翻此前"shots vs firstlast"的分法**）

用户定案（2026-11-24）：`firstlast` 整楼长片**已废弃**。全局模式现在只有两条，开关是
`reference_form`（`scene_illustration.py:1356`）：

| | 链 1 `referenceForm = local` | 链 2 `referenceForm = cloud` |
|---|---|---|
| 分镜图怎么来 | 锚点提示词直出 | 场景图 + 角色当前状态图 → **图生图** |
| 视频参考 | 图片1 = 分镜图 | 图片1=锚点、图片2=场景、图片3+=角色底图 |
| 对话音频 | 独立生成 | 独立生成 |
| **状态** | **完整**（缺真机成片） | **未接线**（见 13.1） |

🔴 **`shotSequence` 与这两条链无关**：它只决定"分镜序列 vs 整楼长片"，而整楼长片已废弃
⇒ 它现在恒等于 `shots`，不是链的开关。旧预设无该字段时仍走 `firstlast`
（`chatStreamProtocol.b1Contract.test.ts:121` 锁的就是这个向后兼容），**这是废弃码不是可用态**。

### 13.1 链 2 的三处真实断点（都已核实到行）

**断点 ①：物料生产从未进主线**
`scene_reference.generate_scene_reference`（按 `scene_key` 缓存 + prompt 指纹校验）与
`character_reference.generate_character_reference`（图生图锁身份）**实现完整、各有测试**，
但调用方**只有 `backend/scripts/` 的三个离线探针**：

- `scripts/probe_shot_plan.py:1687`
- `scripts/probe_character_refs.py:344`
- `scripts/probe_wedding_video_flow.py:342, 409`

⇒ `app/` 内无任何调用点。三块砖都在地上，没砌。

**断点 ②：分镜图恒文生图，吃不进参考图**
`agency_scene_comfy.py:1833`：`scene_spec["image_mode"] = str(... or "text2img")`
且上游从不设值 ⇒ 全局模式 `image_mode` **恒 `text2img`**，`img2img` 槽零流量
（`scene_illustration.py:1390` 的注释已记此事实）。

**断点 ③：前端唯一参考图入口挂在废弃路径上**
`useIllustrationChain.ts:614`：`const referenceGeneration = mainIsVideo && videoMode === "firstlast";`
`firstlast` 已废弃 ⇒ **恒 false** ⇒ `planFirstlastReferenceImages` 与 `characterBaseImages`
上传通路是死代码。

**连带后果（这是用户能直接感知的那个）**：后端在 `reference_form=cloud` 时**照旧**往提示词写
「图片2=场景、图片3+=角色状态底图」，而前端一张都不传 ⇒ **提示词在说谎**。
用户报的「场景锚点卡死、全是同一处场景」有一半可能是这一条。
UI 已在 `MediaInsertModal.tsx:858 / 868 / 873` 三处诚实标注「分镜序列下参考图上传尚未接线」，
所以不是隐瞒，但**标注不能替代修复**。

### 13.2 任务卡（T15–T18；T19 是验收轮，见 13.3）

#### T15 · 提示词–物料一致性闸（P0，止血，可独立做）

| 项 | 内容 |
|---|---|
| **目标** | `reference_form=cloud` 但参考图未接线时，**提示词不得声明**「图片2=场景 / 图片3+=角色底图」 |
| **做法** | 逐镜编译时判 `refs_wired`（前端是否真的提交了参考图）；`false` ⇒ 提示词降级为"仅图片1"+ trace 写 `refs_wired=false` 与降级原因；**不许静默** |
| **为什么先做** | T16/T17/T18 任一没完成时，提示词都会说谎。这一刀让"没接线"变成**诚实的不接线**，而不是假称有 |
| **验收** | 单测：`cloud` + 无参考图 ⇒ 提示词无「图片2/3」字样、trace 有 `refs_wired=false`；`cloud` + 有参考图 ⇒ 提示词照旧声明 |
| **风险** | 不要改 `reference_form` 本身（属主是 `scene_illustration.reference_form`）；只做**声明侧**收敛 |

#### T16 · 物料生产接入主线（P1，后端）

| 项 | 内容 |
|---|---|
| **目标** | `shots` 模式下按需产出「场景图」与「出场角色当前状态图」，落盘缓存、可复用 |
| **做法** | ① `pre_plan` 拿到 `scene_card` 后按 `scene_key` 调 `scene_reference.generate_scene_reference`（已带缓存 + 指纹校验，**不要另写缓存层**）<br>② 按 `actors_present` 调 `character_reference.generate_character_reference`<br>③ 结果挂进逐镜 request（新增槽字段），失败照实报，不阻塞出图 |
| **验收** | 同一 `scene_key` 第二轮为 `skipped`（复用）；同角色跨镜用同一张状态图；失败时 trace 有明确 error |
| **风险** | 场景图生成要 ComfyUI 在线且耗时长 ⇒ 必须有 `force=false` 默认与超时；别把整轮拖死 |

#### T17 · 分镜图改图生图（P1，后端）

| 项 | 内容 |
|---|---|
| **目标** | `reference_form=cloud` 且参考图可用时，`image_mode=img2img`，吃场景图 + 角色状态图 |
| **做法** | 在 `agency_scene_comfy.py:1833` 处按 `reference_form` + 参考图是否就绪决定 `image_mode`；`text2img` 保持缺省（零回归锁） |
| **验收** | `cloud` + 图可用 ⇒ 提交里 `image_mode=img2img` 且 reference 槽有值；`local` ⇒ 仍 `text2img`（逐字节不变） |
| **风险** | 模板得有 `img2img` / `reference` 槽；没槽 ⇒ 回落 `text2img` **并告警**（不许假装切了） |

#### T18 · 前端参考图上传解耦 firstlast（P1，前端）

| 项 | 内容 |
|---|---|
| **目标** | `referenceGeneration` 不再写死 `videoMode === "firstlast"`，改按 `referenceForm === "cloud"` + 分镜参考图就绪 |
| **做法** | 把 `planFirstlastReferenceImages` 泛化为按"场景图 + 角色状态图"组装；`referenceImages` 上传逻辑（已有截断保护：失败整组不提交）复用 |
| **验收** | `shots` + `cloud` ⇒ 上传场景图与角色底图；`shots` + `local` ⇒ 一张都不传（与链 1 逐字节一致） |
| **风险** | 沿用既有红线：**上传失败必须整组截断**，不许前移顶位（编号与真人错位比少一张更坏）<br>⚠ 云端视频通道只收一张图（T13 已记）⇒ 本卡只解决**图片侧**；视频侧双帧仍待 Provider 协议 |

### 13.3 修复顺序（T15 先行，T19 最后）

```
T15 提示词一致性闸（止血，无依赖）   ← 必须先做
T16 物料接入主线（后端）  ┐可并发
T18 前端解耦 firstlast    ┘
        ↓
T17 分镜图改 img2img
        ↓
T19 真机对照（local 一轮 / cloud 一轮，同正文）
```

- **T15 必须最先**：不先做它，后面每完成一刀，说谎面只是缩小、不会消失；
  它单独做就能让「没接线」变成**诚实的不接线**。
- T16 与 T18 可并发（一个后端、一个前端）；T17 必须在 T16 之后（先有图才能图生图）。
- T19 在 T15+T17+T18 全绿后进行，且**必须与链 1 各跑一轮对照**：同一段正文，
  `local` 一轮、`cloud` 一轮，比较场景一致性与角色一致性。

### 13.4 观测项（真机时必须看，否则无法归因）

| trace 键 | 期望 | 当前落点 / 由谁补 |
|---|---|---|
| `reference_form` | `local` / `cloud` | 事件 `illustration.reference_form` 的 `form`（`agency_scene_comfy.py:2156-2161`）；逐镜 request 另有 `shot_reference_form` |
| `reference_form_source` | `manual` / `auto` | 同事件的 `source`；request 另有 `shot_reference_form_source` |
| `refs_wired` | `true` / `false` | 同事件已带该键，但 **`agency_scene_comfy.py:2160` 硬编码 `False`**；T15 改为真实值（现在不是缺，是恒定谎报） |
| `image_mode` | `text2img` / `img2img` | 逐镜 `scene_spec.image_mode`（`agency_scene_comfy.py:1833`，恒 `text2img`）；T17 改真值并纳入 trace |
| `scene_refs` | `{scene_key: status}` | **尚不存在**；T16 新增（`generated` / `skipped` / `failed`） |
| `character_refs` | `{name: status}` | **尚不存在**；T16 新增。现有 `shot_character_refs` 只是备料诊断，**不等于已接线** |

⇒ 六个键任一缺失或恒为假 = 该卡没真接上，别用「看起来对了」代替观测。

---

## 14. 婚礼回链 1 审核发现的四个缺陷（2026-11-24 · 实测）

### 14.0 本轮实测的基线（复现命令）

```powershell
cd backend
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'
.\.venv\Scripts\python.exe scripts\probe_shot_plan.py `
  --chat "<userdata>/pictures/<作品>/SAVE04/chat.json" `
  --message 741bc6f3-5dd5-45e8-97da-094fbf372b23 `
  --judge --llm live --viewpoint first_person --protagonist 我 `
  --profile moss_caption --profile-llm `
  --preset-dir <presets> --preset-name GrayWill-0.46-demiurge --chars 0 `
  --json-out _tmp\wedding-chain1\plan.json --out _tmp\wedding-chain1\plan.md
```

实测结果：**13 镜 / 134s / 锚点 15**，判据 `deepseek-flash` 真跑（`mock_calls=0`，raw 26015 字符），
预设已送达，**零图片产出**。审核报告：`_tmp/wedding-chain1/REPORT.md`。

⚠ **两个必带的开关，漏了结论就假**：
- `--profile-llm`：漏了会走 `deterministic_fallback`（角色名变 `the primary adult character`、无 POV），
  那不是生产行为；
- probe 的 `camera_position` 传递：2026-11-24 已补（§14.4 同日），漏了 POV 全错。

### 14.1 P1 · 角色名三种英文拼写漂移（🔴 最高危 · 生产）

**现象**（同一角色，同一轮 13 镜）：

| 拼写 | 出现镜 |
|---|---|
| `腓特烈`（中文，正确） | 全 13 镜 |
| `Friedrich` | 0, 1, 8 |
| `Frederick` | 2, 5, 10 |
| `Frederica` | 3, 4, 6, 7, 9, 11 |

图像模型逐镜独立生成 ⇒ `Frederica`（女名）与 `Friedrich`（男名）很可能被画成**两个人**。
链 1 的全部价值是「同一个人连续出现」，这一条直接击穿。

**双根因**：

1. `moss.py:223-248` `_appearance_card_en` 机械拼 `Characters: 腓特烈 — …`，
   这段**在 `assemble` 里拼接**，不再经过 `_anonymize_prompt_names` ⇒ 中文名残留成稿。
2. `_base.py:595` `_anonymize_prompt_names` 只按 `_character_names(scene)` 替换**登记过的中文名**；
   LLM 在 `summary.caption` 里自行音译出的英文变体（`Frederica` 等）**一条都匹配不到**。
   输入侧 `_scene_for_model` → `_anonymize_scene_characters`（`_base.py:525`）已在做，但
   narrative 里的全称变体（「腓特烈大帝」）不在登记表里，LLM 照旧读到并音译。

**治本方向（择一或组合，实施前先定）**：

| 方案 | 做法 | 代价 |
|---|---|---|
| A | 匿名化前把 narrative 里的全称变体归一（「腓特烈大帝」→「腓特烈」）再替换 | 只治输入侧，LLM 仍可能自创 |
| B | 交付前做**英文变体收敛**：以 `_appearance_card_en` 的权威拼写为准，全文替换其它变体 | 需要可靠的变体发现法 |
| C | 彻底不许出现真名（匿名化为唯一路径），外貌卡也用中性指代 | 削弱「这个人是腓特烈」的语义锚 |

⚠ **不要选「加词表枚举 Frederica/Friedrich/Frederick」**——打地鼠，下一个名字还会漏。

**验收**：同一轮 13 镜里指向该角色的英文名**只有一种拼写**（或全部为中性指代）；
单测：给定含三种变体的成稿 ⇒ 收敛后只剩一种。

**风险**：收敛规则过宽会误伤正文其他专名 ⇒ 只对 `_character_names` 登记过的角色做。

### 14.2 P2 · shot 12 写出正文没有的姿势 `on all fours`（🟠 生产）

**现象**：锚点是「肉棒从里面滑出来…滴在地板上」，正文里她是**半跪着靠在主角身上**；
提示词却写：

```
"a woman resting on all fours on a warehouse floor just after intercourse"
"She rests on all fours on the warehouse floor"
```

`on all fours`（四肢着地）是用户此前明确纠正过的错误姿势——她不该撑地。

**定位方向**：这是「判据只读本帧」的边界泄漏。查两处：
- `pose_facts` 是否把上一镜姿势带进来（`shot_plan.with_frame_focus(pose_contract=...)` 的 carry）
- `image_facts` 是否含跨帧惯性事实

⚠ 与 §14.3 同源，**先查是否同一个泄漏点**，别分两次修。

**验收**：同正文重跑，shot 12 不再出现 `on all fours` / `hands and knees`；
且 shot 3/9（真后入镜）**仍允许**这些词——不能一刀切禁词。

### 14.3 P3 · shot 0 的 establish 空镜画进了下一镜内容（🟠 生产）

**现象**：锚点 0 是纯环境（「仓库的窗子…斜斜铺在长椅拼成的神坛上」），
caption 却写：

```
Friedrich — a nearly two-meter-tall woman … — kneels on the wooden floor at the centre of the frame
```

⇒ 空镜里有一个跪着的女人，而且描述的是 **shot 1 的锚点内容**（婚纱肩带滑落）。

**定位方向**：
- `agency_scene_comfy.py` 的 `is_establish` 分支 → `_environment_scene_spec(scene_spec, anchor)`
- `expand_to_scene=False` 已设，但**外貌/主体**仍可能从全局 `base_spec` 漏进空镜
- probe 侧：`_spec_for` 的 establish 分支只在 `scoped` 非空时保留 `appearance`

**验收**：establish 镜的 caption **不含任何人物**（只写空间/光/道具）；非 establish 镜不受影响。

### 14.4 P4 · probe 的 `_anima_format_guard` 对 moss_caption 误处理（🟡 审阅链 · 原判撤回）

**⚠ 原判撤回**：本轮先判「`strategy=format_repair` 13/13 ⇒ moss 格式系统性不稳」，**不成立**。

事实：
- `format_repair` 不是生产策略，是 `probe_shot_plan.py:1230` 打的标签；
- `_anima_format_guard`（`:911`）是给 **anima 两行结构**写的守卫，调用处**没有判 profile**
  ⇒ 对 `moss_caption` 的 layout JSON 也生效。

实测后果（moss 生产本应只输出 JSON）：
1. 强行加一行 tag 前缀（`masterpiece, best quality, score_7…`），生产 moss 没有这一行；
2. **bbox 坐标数字泄漏进 tag 行**：`360, 384, wooden floorboards, dim corners, 240, 160`；
3. 真实 strategy（moss 生产是 `direct` + `mode=layout_json`）被覆盖成 `format_repair`。

**修法**：`_anima_format_guard` 只在 `profile == "anima_tags"`（或 `krea2`）时调用；
moss / niji / natural_language 等 layout-JSON 类 profile 跳过。

**验收**：`--profile moss_caption` 跑一遍，`image_strategy` 等于生产 strategy（`direct`），
成稿**第一行就是 JSON**、不含 bbox 数字。

**风险**：若某 profile 其实依赖该守卫，跳过会暴露真实格式问题——那是好事，别回填。

### 14.5 同时确认的（无需修）

- ✅ **POV 已真正落地**：`camera_position` 补上后，最难的镜（7 口交 / 10 抱在身前）从
  `Behind her` 变为 `camera sits at her lips, eye-line height` / `gaze dropping from … her chest`。
- ✅ **旧三缺陷关键词全部 0 命中**：`hands and knees` / `手掌撑地` / `side view` / `third person`（正面意义）。
- ✅ 视频侧 POV 否定约束每镜都在：`不得切到第三人称机位，不得出现镜头角色的全身`。

### 14.6 依赖与建议顺序

```
P4（审阅链修正）── 先做：不做的话后续所有审核结论都不可信
   ↓
P1（角色名收敛）── 唯一会直接毁成片的问题
   ↓
P2 + P3（判据边界泄漏）── 同源，一起查
```

P4 必须最先：它的存在让「审稿形态」与「生产形态」不一致，后续每轮审核都要先排除它。
