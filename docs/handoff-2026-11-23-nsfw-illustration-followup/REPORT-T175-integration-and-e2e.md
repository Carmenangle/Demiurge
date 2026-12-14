# T175 实施与验收报告

- 日期：2026-11-26
- 范围：A0–A4、B、C、回归测试、四处文档同步与提示词 HTML 交付
- 用户改定边界：**不提交 ComfyUI 图片/视频生成任务，最终探针不传 `--scene-refs`**
- 结论边界：只证明代码合同、离线测试与提示词编译结果；不证明视觉质量、物料生成、视频生成或合并成片

## 1. 实施结果

### A0/A：全局单图与链 2

- `cut` / `establish` / `move` / `move_single` 均只生成一张当前分镜图。
- `move` 保留正文窗口、运镜语义与独立时长，但走 `shot_move_single`，占本镜 `:video`。
- 旧 firstlast 实现、数据兼容分支与转场桥保留，未删除。
- 新增 `shot_references.prepare_shot_references()` 作为物料生产属主，按 `scene_key` 与演员接入既有场景图、角色状态图、服装图缓存，统一 `force=False`。
- 同一 `scene_key` 第二轮命中为 `skipped`；服装态失败只报 `failed`，不用身份底图冒充成功。
- `local` 恒 `text2img`；`cloud` 仅在真实物料齐全且模板具备可用图片参考槽时走 `img2img`，否则告警并降级。
- 图片阶段消费场景图与角色当前状态图；视频阶段图片1为本镜分镜图，图片2+为真实身份底图。
- 共享同一身份底图的角色保留同一个真实 `image_index`，提示词按真实槽位分组，不按角色数虚增图片号。

### A3/A4：上传截断与声明一致

- 图片阶段主图失败后，后续角色状态图整组不上传；参考图组从首个失败处截断，后图不前移顶位。
- 视频阶段缺本镜分镜图、缺帧槽或参考槽时明确失败；本镜图上传失败为致命错误。
- 角色底图失败只保留成功前缀，并同步删除提示词中失败位及后续声明。
- `reference_wiring(shots)` 按形态、通道、真实槽位与真实文件判定；`role_ref_bindings` 贯穿后端编译与前端上传。
- `move` 使用单图绑定，不声明尾帧。

### B：第一人称镜头元语言

- `_pov_meta_repair` 确定性改写把镜头当第三方观察者的措辞，递归处理 JSON 字符串值而不改键。
- 改写必须通过 `replacement_readability_errors`；失败恢复原串并写 `pov_meta_repair_restored`。
- `from behind` 等合法空间方向不误杀；tag、散文与 MOSS JSON 共用 `pov_finalize` 出口。

### C：节拍逐字出处

- 每拍携带逐字 `source`；合并多出处使用 `sources`，统一经 `scene_illustration.beat_sources()` 读取。
- 代码不 strip、不截断；超长原句逐字保留并显式标记 `too_long`。
- 只在本镜 anchor→下一 anchor 窗口内校验；重复句优先取窗口内出现位置。
- 越界记 `out_of_scope` 并进 `plan.warnings`，缺 source 保持 `unknown`；只告警，不删拍、不阻断生成。

## 2. 离线验证

| 门禁 | 结果 |
|---|---|
| 后端定向回归（T175/派发/视频提示词/音频拼接/视频拼接） | 394 passed |
| 最新 T175 + 审阅 HTML 定向回归 | 25 passed |
| 代理敏感文件修正环境后 | 10 passed |
| Ruff | 通过 |
| mypy 合同域 | 300 files / 0 error |
| import-linter | 18 kept / 0 broken |
| 硬编码门禁 | 通过 |
| release preflight | 通过 |
| capability manifest | 38 条，检查通过 |
| wire contracts `--check` | 通过 |
| 前端 `tsc --noEmit` | 通过 |
| 前端 T175 定向回归 | 183 passed |
| 前端契约/旧 UI 回归 | 96 passed |
| 前端 production build | 通过，2270 modules |
| 前端全量 | 2939 passed / 2 failed；`useAudioTracks.test.tsx`（≤1752）与 `useSessionLoad.test.tsx`（≤1770）两条既有行数闸，被测 `useChatSession.ts` 当前测试口径 1791 行；HEAD 同口径 1774 行，已超限，非 T175 引入 |
| 后端全量（7 个串行分片） | **6995 tests / 0 failures / 0 errors / 1 skipped**；347 个测试文件全覆盖、无遗漏、无重复 |
| 链 2 缓存复用（离线 mock，不生图） | 同一 `scene_key` 第二轮 `skipped`，回归通过 |

### 环境问题记录

- 首次后端全量：6989 passed / 2 failed / 1 skipped。两条失败均为继承的 `NO_PROXY` 含括号 IPv6 导致 httpx 解析端口失败；修正 `NO_PROXY` 后该文件 10 passed。
- 唯一 skipped 是外部 schema 未配置的环境项，符合任务书允许范围。
- 第二次后端全量进程在 63% 处消失，未生成 junit；不据此宣称通过或失败，改用串行分片重新覆盖全部测试。
- 最终七片计数：833 / 1156 / 1045 / 818 / 865 / 724 / 1554，合计 6995；唯一 skipped 为 `test_scene_contract_export.py::test_外部schema校验零错误`，原因是未设置外部 schema 真源 `DEMIURGE_SCENE_SCHEMA`，符合任务书允许范围。

## 3. 最终提示词编译与 HTML

状态：**已完成**。离线门禁通过后只执行了一次纯文本 live 编译，最终 HTML 由同一份 `plan.json` 零 LLM 重渲染；未提交图片、视频或 ComfyUI 任务，最终探针未传 `--scene-refs`。

实际输出（`_tmp/t175-final-wedding/`）：

- `plan.json`
- `plan.md`
- `plan.html`
- `judge-raw.txt`
- `plan.checkpoint.json`

### 编译实测

- 判据模型 `deepseek-flash`，预设 `assembled` / `preset_delivered=true`；完整原始响应 47,595 字，解析 27 个锚点。
- 15 镜、总时长 158s，逐镜时长之和同为 158s；本轮全部为 `cut` / `shot_cut`，视频槽为 `0:video` 至 `14:video`。
- 本轮样本没有 `establish` / `move` / `move_single`，因此不宣称 live 观测到这些镜型；其单图、窗口与 `shot_move_single` 合同由离线回归覆盖。
- 15/15 图片提示词均为合法 MOSS JSON 且键集正确，编译后 CJK=0；16 个 character item 全部含自己的中性 label，CJK 真实登记名泄漏 0。
- `the camera` 0 处，`from behind` 保留 5 处；策略 direct 12 / fallback 3，`pov_found` 1 镜，`pov_meta_repair_restored` 0。
- `appearance_framing_conflict` 3 镜，只观测、不阻断。
- 逐镜诊断累计 `ownership_errors` 10 条，均已在 HTML 展示；`missing_character_refs` 16 条是本次不准备身份底图的预期结果，不是生成失败，也不是生产链 2 的真机证明。

### 节拍与告警

- 47 拍中 source 给出 28/47；verdict 为 inside 22 / out_of_scope 6 / unknown 19。
- 两个拍各有两个 source；HTML 已按“有 source 的拍数 / 总拍数”显示 28/47，不按 source 条数重复计数。
- 超长 source 1 条，逐字保留并标 `too_long`；越界拍为 `(3,0)`、`(4,0)`、`(6,0)`、`(11,0)`、`(13,0)`、`(13,1)`，只告警不删拍。
- warnings 共 23 条：关键帧窗口含对白但不在本镜第一段 13 条、beats 超上限截断 2 条、source 越界 6 条、source 超 40 字 1 条、关键帧自带时间轴 1 条。
- 不为消除越界告警而改判据或重跑 LLM。

### HTML 与浏览器验收

- `plan.html` 为 217,856 字节，含 15 个镜头详情、30 个图片/视频提示词区、43 个默认折叠技术区；默认展开前三镜。
- 每镜完整展示 image/video prompt、beat source/verdict/offset、warnings 与诊断；超长 source 明确标注“未截断”。
- 判据原始输出区标题为“判据原始输出（开头）”；`judge-raw.txt` 只有 300 字，等于探针留档的 `raw_head`，不是完整 47,595 字响应。
- 系统 Edge 以 510×900 可见视口验证：初始、全部展开、全部收起三态的 `clientWidth=scrollWidth=510`，无横向溢出；展开 15 镜、收起 0 镜，43 个技术区保持默认折叠，无 console/page error。
- 截图留档：`_tmp/t175-html-edge-final.png`。该验收只针对独立 HTML，不代表产品 WebView2 或 Demiurge.exe 的真机验收。

## 4. 观测键与未做项

最终纯文本探针不经过生产 `build_shot_requests`，因此不宣称获得生产专属的 `refs_wired` / `image_mode` / `scene_refs` / `character_refs` 真机观测；这些合同由离线接线测试覆盖。

未重启 Demiurge.exe；前端 production build 已更新 dist，后端改动需用户彻底重开 exe 后才会加载。

本轮**未做**：

- 场景图、角色状态图、服装图生成
- 逐镜分镜图生成
- 逐镜视频生成
- 合并成片
- 音轨与成片时长验证
- 视觉质量、POV 画面正确性、动作一致性、跨镜串场景等内容层审核

## 5. 文档同步

- `ARCHITECTURE.md`：合同 #126
- `docs/tech-manual/A-roleplay-illustration/03-backend-illustration-pipeline.md`：§3.12e、§49.27
- `docs/tech-manual/C-comfyui-media/13-frontend-media-generation.md`：§3.8f
- `docs/memory/topic-illustration-multimodal-register.md`：T175 条
- `docs/memory/MEMORY.md`：T175 路由
- 根 `MEMORY.md`：T175 决策与验收边界
