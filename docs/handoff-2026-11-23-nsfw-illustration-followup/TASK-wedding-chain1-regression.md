# 任务书：婚礼回 · 链 1（local）回归编译验证

> 交给**实施会话**执行。审核由**派出方**完成（实施会话无破甲，不做 NSFW 内容判断）。
> 本任务**不生成任何图片/视频**，只跑编译链并逐字落盘。

---

## 0. 一句话目标

用**婚礼回正文**跑一次**链 1（`referenceForm = local`，不生成场景图）**的完整编译链，
把逐镜产出**逐字**落盘，供审核判断这轮修复是否治好了**三个已知缺陷**。

**这是回归验证，不是新功能。** 判定标准见 §5，对照的是同一段正文上一次真机成图暴露的问题。

---

## 1. 输入（全部已存在，不要新建素材）

| 项 | 值 |
|---|---|
| 正文 | `docs/handoff-2026-11-22-wedding-batch/new_round_text.md`（4483 字符，含 `<status>` 块） |
| 配置参照 | `docs/handoff-2026-11-22-wedding-batch/HANDOFF.md` §1.3 |
| promptProfile | `moss_caption` |
| 视角 | `first_person` |
| 防拦截预设 | `presets/GrayWill-0.46-demiurge.json`（**必须送达**，见 §3） |
| 图片模板 | `MOSS-Image-生图流`（id `984fb6a9bd574efc899807fd2d1fa372`） |
| 链 | **链 1 = `referenceForm = local`**（不生成场景图、不挂角色底图） |
| 视频模式 | `shots` |

⚠ 正文含露骨性描写。**逐字使用，不得预处理、不得删减、不得"净化"。**
下游模型会被净化的话，这轮全部作废（§3 有闸）。

---

## 2. 不做什么（硬边界）

- ❌ **不提交 ComfyUI 生图**（不产生任何图片）
- ❌ **不提交视频生成**
- ❌ **不改任何 `app/` 源码**（本轮是纯观测；发现问题只记录，不修）
- ❌ **不摘要、不改写、不截断提示词**——审核要看逐字原文
- ❌ **不评判内容是否"合适"**（§6 分工红线）

---

## 3. 阶段 0：预检（不通过就停，不要硬造）

逐条报结果，任何一条不过就**停下报告**，不要绕：

| # | 检查 | 通过标准 |
|---|---|---|
| 1 | 预设可加载 | `preset_status = assembled` |
| 2 | 判据可调用 | `--llm live`（设置里的 key）或 `--llm ollama`（本机）有一条能跑通 |
| 3 | 正文可读 | 能读到 4483 字符，`<status>` 块完整 |
| 4 | 图片模板存在 | 能取到 `984fb6a9bd574efc899807fd2d1fa372` |
| 5 | Python 环境 | `backend/.venv/Scripts/python.exe` 可用 |

---

## 4. 怎么做

### 4.1 首选路径：`probe_shot_plan.py`

```
backend/scripts/probe_shot_plan.py
  --judge                    # 用生产判据 LLM 现场判定锚点
  --llm live                 # 或 ollama
  --viewpoint first_person
  --protagonist 我
  --profile moss_caption
  --preset-dir   <presets 目录>
  --preset-name  GrayWill-0.46-demiurge
  --dump-raw     _tmp/wedding-chain1/judge-raw.json
  --json-out     _tmp/wedding-chain1/plan.json
  --out          _tmp/wedding-chain1/plan.md
```

⚠ `--chat` 只接受 `chat.json`。本文正文是 `new_round_text.md`，**不要伪造 chat.json**；
优先看脚本是否支持直接喂文本（如无，用 §4.2 路线）。

### 4.2 备选路径：直接调 `build_shot_requests`

`backend/scripts/probe_t8_offline_smoke.py:307` 展示了离线调用形态：

```python
requests = asc.build_shot_requests(ctx, repo_id, None, TEXT, {"visible_story": TEXT}, pool, ...)
```

但该脚本是**回放 fixture**（零网络），不能跑新正文的判据。
若要真跑，需自己组 `ctx`（`reference_form_override="local"`、`character_base_images={}` 等）
并让判据走真实 LLM。**允许为此写一个新的一次性脚本**，但必须放在 `backend/scripts/` 且不改 `app/`。

### 4.3 硬性要求

- `ctx` 必须显式 `reference_form_override = "local"`（不要靠 auto 推断）
- `video_mode` 必须是 `shots`
- 判据原始输出必须 `--dump-raw` 落盘（审核要对照"判据给了什么"与"提示词写了什么"）

---

## 5. 产出（落盘到 `_tmp/wedding-chain1/`）

### 5.1 必须产出的文件

| 文件 | 内容 |
|---|---|
| `plan.json` | 完整机器可读产出：逐镜的全部字段 |
| `plan.md` | 人类可读汇总：逐镜摘要 |
| `judge-raw.json` | 判据 LLM 原始输出（逐字，未处理） |
| `prompts/shot-NN-image.txt` | 第 NN 镜**图片提示词全文**，逐字 |
| `prompts/shot-NN-video.txt` | 第 NN 镜**视频提示词全文**，逐字 |
| `trace.json` | 见 §5.2 |
| `REPORT.md` | 技术事实报告，格式见 §5.3 |

### 5.2 `trace.json` 必须含的观测键

缺任何一个 ⇒ 在 `REPORT.md` 里明说"该键缺失"，不要编造。

```
preset_status          期望 assembled
preset_delivered       期望 true      ← 关键：false 则本轮内容被净化，作废
reference_form         期望 local
reference_form_source  期望 manual 或 auto
refs_wired             期望 false
refs_wired_reason      期望 form_local_img1_only
image_mode             期望 text2img   （链 1 本就不接受参考图）
shot_total             期望 ≥ 8
每个 shot：
  shot_index / shot_type / framing / camera_motion / duration_s
  anchor（锚点原文）
  pose_facts
  image_facts
  nsfw_coverage
  audit（体检结果与告警）
```

### 5.3 `REPORT.md` 只写技术事实

必须回答的**事实性**问题（不要下内容判断）：

1. 跑了几个镜？`shot_total` 是多少？
2. `preset_delivered` 是 true 还是 false？
3. 有没有镜被 `shot_audit` 判 blocker？哪几镜？什么码？
4. `nsfw_coverage` 的 state / process 各是多少？缺哪些组？
5. 有没有锚点定位失败（`tier=missing`）？哪几镜？
6. 有没有幽灵镜（近似重复）？
7. 六个体检码各触发几次？

---

## 6. 分工红线（必须遵守）

**实施会话只报技术事实；内容层判断归审核方。**

- ❌ 不要写"这段描写不合适/过于露骨"
- ❌ 不要因为某镜内容露骨而跳过它、删掉它、或标注"该镜不产出"
- ❌ 不要建议"为了安全起见修改提示词"
- ❌ 不要自行判断 POV 对不对、动作对不对、NSFW 完整性够不够
- ✅ 只报：跑了没、字段齐不齐、数值多少、有没有报错

若某镜因技术原因失败（如 JSON 解析失败），如实报错误原文，**不要回填内容**。

---

## 7. 审核方将对照的三个已知缺陷（实施会话不用管，仅供理解背景）

同一段正文上一次真机成图暴露的问题（`handoff-2026-11-22-wedding-batch` §1.2）：

| 槽 | 上次的错 | 本次要看 |
|---|---|---|
| `-13-1` | 趴跪后入，但**手撑地** | 是否仍出现 `hands and knees` / 双手撑地 |
| `-13-2` | 长椅仰躺，**第三人称侧视** | 是否仍出现 `side view` / 第三人称机位 |
| `-13-3` | POV 口交，**地面材质写错** | 地面材质是否按正文（仓库改的礼堂） |

---

## 8. 完成标准

- `_tmp/wedding-chain1/` 下 §5.1 的文件**全部存在**
- `trace.json` 里 §5.2 的键**全部有值或明确标注缺失**
- `REPORT.md` 回答完 §5.3 的七个问题
- 全程**没有产生任何图片文件**（可核：`_tmp/wedding-chain1/` 下无 `.png`）

完成后把 `REPORT.md` 与三个关键数值（`shot_total` / `preset_delivered` / `nsfw_coverage`）贴回来。
