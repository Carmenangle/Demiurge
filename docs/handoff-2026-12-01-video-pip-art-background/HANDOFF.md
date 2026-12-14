# HANDOFF · 宣传片画中画样张与艺术字背景层

> 交接日期：2026-12-01  
> 工作区：`<仓库根>`  
> 状态：**两个 P0 已修复并复验（2026-12-01 晚）——艺术字背景层三份可见、创作样张可从 157.3s 连续播到 179.5s。随后按用户提供的 starlit 官网截图（图2）把艺术字从「右下角露一条」重做为「巨型描边字横贯画面中部、内容浮在字前」（v5）。八份样张 gate 189/189、跨段/艺术字 Playwright 21/21、既有播放回归（pip/next/fix/HUD）全绿。§0–§7 记录的是修复前状态，保留作对照；修复结果见 §9。**

## 0. 先读这一页：当前真实结论

本轮目标是三份宣传片画中画样张：

1. 工作流模板（90.9–110.5 秒）；
2. 工作流回填与 AI 搭建（110.5–144.1 秒）；
3. `/w` 调用与 AI 编排（157.3–179.5 秒）。

当前文件已经包含：

- 1280×720 固定舞台、等比缩放、HUD 播放控制、0.5/1/2/4 倍速、空格播放/暂停；
- 口播字幕、分段解说卡、强调色与背景质感变化；
- 蓝图、科技网格、暖琥珀产线三套主题；
- 真实录屏或演示画面；
- 为艺术字准备的公共 CSS：渐变填充、描边、错位重影、散点、圆环和主题变量；
- 支持 HTTP Range 的本地预览服务。

但交接时的浏览器实测发现：

| 问题 | 实测结果 | 影响 |
|---|---|---|
| 艺术字完全不显示 | 三份页面的 `.wm` 均为 `0×0`，伪元素内容存在但没有定位盒 | 当前磁盘版本没有可见的 TEMPLATE / PIPELINE / WORKFLOW 大字 |
| 旧 CSS 覆盖新样式 | `computed fontSize` 分别为 200/220/210px，而不是 v2 的响应式字号 | 后写的 v2 视觉规则没有完整生效 |
| 创作样张不能跨段 | `/w` 录屏结束后停在 `171.7 / 179.5s`，AI 视频仍为 `currentTime=0` | 22.2 秒样张无法完整播放 |
| 文件未纳入 Git | `_tmp/video-ref/` 被 `.gitignore` 忽略 | 仅提交其他代码无法交接这些样张 |

**上一会话“大字已完成、三种位置变体可复用”的口头结论，不被当前磁盘状态支持。** 特别是：

- 当前没有 `wm-top`、`wm-left` 类；
- 当前三份 HTML 都使用 `<div class="wm" data-wm="…"></div>`，元素内部没有文本；
- `pip-layer.css` 第 120–209 行是后加入的艺术字 v2，但前面第 62–115 行仍保留旧版 `.wm` 规则；
- 当前样式里的伪元素使用 `position:absolute; inset:0`，在父元素为 0×0 时无法撑出可见文字。

本交接只新增本文档与验证截图，**没有修改三份样张、公共 CSS 或预览服务，也没有提交、回滚、清理仓库中的其他改动。**

**路径口径**：下文样张路径默认相对仓库根目录；涉及 HTML 内相对引用、`verification/` 和预览 URL 时，分别相对 `_tmp/video-ref/`、本文所在目录或静态服务根目录。

---

## 1. 文件地图

| 文件 | 职责 |
|---|---|
| `_tmp/video-ref/pip-layer.css` | 三份样张共享的主题、网格/光带、艺术字与装饰层 |
| `_tmp/video-ref/part1-workflow-pip.html` | 90.9–110.5 秒工作流模板样张 |
| `_tmp/video-ref/part1-workflow-next-pip.html` | 110.5–144.1 秒回填、节点同步、AI 搭建样张 |
| `_tmp/video-ref/part1-creative-pip.html` | 157.3–179.5 秒 `/w` 与 AI 编排样张 |
| `_rangeserver.py` | 仅监听 `127.0.0.1:8899` 的静态服务器，支持视频 seek 所需的 Range/206 |
| `_tmp/video-ref/captures/*.mp4` | 样张引用的真实录屏素材 |
| `_tmp/video-ref/_fix_check/media-panel/settings-col-*.png` | 工作流回填样张使用的设置面板截图 |
| `docs/handoff-2026-12-01-video-pip-art-background/HANDOFF.md` | 本文 |
| `docs/handoff-2026-12-01-video-pip-art-background/verification/` | 交接时生成的三张 1280×720 验证截图 |

### 1.1 Git 与工作区边界

- 样张目录命中 `.gitignore:110` 的 `_tmp/` 规则，当前为未跟踪运行资料。
- `_rangeserver.py` 当前也是未跟踪文件。
- 仓库另有大量与本任务无关的未提交修改和未跟踪目录，**不要执行 `git reset --hard`、`git checkout --` 或“顺手清理”**。
- 如需正式交接样张，应把最终采用的 HTML/CSS/预览脚本/必要素材归档到受版本控制的位置，或明确交付一个独立目录及压缩包。不要依赖当前被忽略的 `_tmp/` 路径长期保存。

---

## 2. 三份样张及素材

### 2.1 `part1-workflow-pip.html`

| 项目 | 值 |
|---|---|
| 绝对时间 | 90.90–110.50 秒 |
| 主题 | `data-theme="blueprint"` |
| 艺术字内容 | `TEMPLATE` |
| 主视频 | `captures/workflow_pip_final.mp4` |
| 视频时长 | 19.583333 秒 |
| 映射 | `pipStart=90.90`、`pipSpan=19.60`、`pipLen=19.58` |
| 字幕句 | 5 句，90.90 / 96.50 / 98.90 / 101.90 / 105.70 |
| 画面卡 | A：90.90 起；B：95.50 起；C：97.60 起 |
| 布局节奏 | A 紫、B 绿、C 琥珀；`data-layout` 随段变化 |

播放链路：录屏使用原生 `play()`，时间轴从视频真实 `currentTime` 反推；定帧和拖动时才写 `currentTime`。这样可避免每帧 seek 导致 Chromium 画面冻结。

### 2.2 `part1-workflow-next-pip.html`

| 项目 | 值 |
|---|---|
| 绝对时间 | 110.50–144.10 秒 |
| 主题 | `data-theme="grid"` |
| 艺术字内容 | `PIPELINE` |
| 画面幕 | A 设置参考 → B 六步链路 → C 节点同步 → D AI 搭建 |
| 幕边界 | 110.50 / 115.00 / 124.30 / 132.90 |
| 设置截图 | `_fix_check/media-panel/settings-col-1.png`、`settings-col-2.png` |
| 节点同步视频 | `captures/node_sync_clip.mp4`，实测 8.6 秒 |
| AI 搭建视频 | `captures/ai_build_flow_clip.mp4`，实测 11.2 秒 |
| 映射 | `pipStart=124.30`；`buildStart=132.90` |

本份播放由 `requestAnimationFrame` 推进主时间轴，视频在对应幕内原生播放；这里没有采用“从视频时间反推主时间轴”的单视频模式，维护时不要误套第一份的播放逻辑。

### 2.3 `part1-creative-pip.html`

| 项目 | 值 |
|---|---|
| 绝对时间 | 157.30–179.50 秒 |
| 主题 | `data-theme="conveyor"` |
| 艺术字内容 | `WORKFLOW` |
| 第一段视频 | `captures/pw_clip.mp4`，实测 14.4 秒 |
| 第一段映射 | `pwStart=157.30`、`pwSpan=14.40`、`pwLen=14.40` |
| 第二段视频 | `captures/ai_clip.mp4`，实测 7.8 秒 |
| 第二段映射 | `aiStart=171.70`、`aiSpan=7.80`、`aiLen=7.80` |
| 画面卡边界 | 157.30 / 163.70 / 171.70 |
| 布局节奏 | A 左卡右窗、B 镜像、C 居中放大 |

**跨段播放详见 §5.2。当前不能完整播放。**

---

## 3. 公共视觉层：设计意图与实际代码

### 3.1 三套主题

公共文件开头定义了 `#stage` 的深色底、上下暗角、网格与默认配色，然后按 `data-theme` 覆盖：

| 主题 | 背景语义 | 主要颜色 | 背景纹理 |
|---|---|---|---|
| `blueprint` | 工程图纸 | `#0A1626` / `#08111E`，蓝 `86,160,255` | 96px 主格 + 24px 副格 |
| `grid` | 节点拓扑 | `#0D1219` / `#080B10`，青 `121,200,232` | 34px 点阵与两处光晕 |
| `conveyor` | 产线履带 | `#15100A` / `#0C0906`，琥珀 `232,169,74` | 横向光带与重复刻度 |

主题同时提供 `--wm-line`、`--wm-ghost`、`--wm-fill` 三个艺术字变量。

### 3.2 艺术字 v2 的设计意图

`pip-layer.css` 第 120–209 行记录了 v2 的设计意图：

- 不再只是角落贴条，而是大字号、右下出血的背景主体；
- 父元素自身使用渐变填充并 `background-clip:text`；
- `::before` 是描边层；
- `::after` 是右下偏移 12/10px 的重影层；
- 配合 `.wmDots` 和 `.wmRing.r1/r2/r3`；
- `pointer-events:none; user-select:none`，不应拦截交互；
- 主题变量随 `data-theme` 切换。

伪元素内容由 `content:attr(data-wm)` 提供，所以 HTML 元素内部不必再写一次相同文本。

**但当前实现存在两个阻断生效的问题：**

1. **父元素 0×0**：`.wm` 内没有文本，绝对定位元素在缺少 intrinsic size 时收缩为 0×0。伪元素虽然生成了内容，但其 `inset:0` 的定位盒也是 0×0。
2. **级联覆盖**：前面第 62–115 行的主题规则设置了 `.wm { font-size:200/220/210px; color:rgba(...) }`。这些规则与后面的主题变量规则特异性相同，且主题规则先出现，因此 v2 的通用 `font`、透明色和背景裁切没有按预期接管。

交接时三份页面的 computed style：

| 文件 | fontSize | color | 尺寸 | `::before` |
|---|---:|---|---:|---|
| 工作流模板 | 200px | `rgba(86,160,255,.043)` | 0×0 | `"TEMPLATE"` |
| 工作流回填 | 220px | `rgba(121,200,232,.05)` | 0×0 | `"PIPELINE"` |
| 创作模式 | 210px | `rgba(216,154,61,.055)` | 0×0 | `"WORKFLOW"` |

这证明不是“透明度低所以看不清”，而是**没有可见的文字盒**。

### 3.3 当前可复用的是“意图”，不是“已验证的类”

当前没有以下变体：

- `.wm-top`
- `.wm-left`
- `.wm-vertical`

不要把上一会话提到的这些类写进后续代码或验收标准，除非重新实现。当前唯一实际使用的结构是：

```html
<div class="wm" data-wm="TEMPLATE"></div>
<div class="wmDots"></div>
<i class="wmRing r1"></i>
<i class="wmRing r2"></i>
<i class="wmRing r3"></i>
```

### 3.4 不要走回已知的坑

- **长单词不要直接竖排**：会超出 720px 舞台，被 `overflow:hidden` 裁成难以辨认的局部。
- **不要重新引入“每帧写视频 currentTime”**：项目注释明确记录过这会导致 Chromium 持续 seeking、画面冻结。
- **不要给 seek 增加 `readyState>=1` 才执行的守卫**：定帧首帧 metadata 尚未就绪时会永久跳过，HUD 看起来正常但视频不动。
- **不要把背景字压到正文上**：背景层 `z-index:1`，解说卡 `z-index:6`，画中画窗口 `z-index:7`，字幕 `z-index:20`，HUD `z-index:30`。修复时保持内容层级。

---

## 4. 预览与定帧

### 4.1 启动预览服务

在仓库根目录执行：

```powershell
Set-Location <仓库根>
& .\backend\.venv\Scripts\pythonw.exe .\_rangeserver.py
```

也可以按启动器方式：

```powershell
Set-Location <仓库根>
python .\_rangeserver.py
```

服务固定：

- 根目录：`<仓库根>\_tmp\video-ref`
- 地址：`http://127.0.0.1:8899`
- 必须使用该 HTTP 服务，不要直接 `file://` 打开 HTML；视频 seek 依赖 Range/206。

交接时该端口已由 `pythonw.exe _rangeserver.py` 监听。若端口被占用，先确认是否是本服务，再决定停止或换端口；不要直接结束无关进程。另需注意：当前服务没有“正在播放”的运行状态，页面关闭后预览即结束，重新打开会从该页 `T0` 开始。

### 4.2 预览地址

```text
http://127.0.0.1:8899/part1-workflow-pip.html
http://127.0.0.1:8899/part1-workflow-next-pip.html
http://127.0.0.1:8899/part1-creative-pip.html
```

### 4.3 定帧与导出用 URL

HTML 会识别 `?t=` 并隐藏 HUD，但**当前服务不会自行调整浏览器视口**。截图和后续录屏仍应将视口设为 1280×720；后续如做自动录制，需要由录制脚本显式设置。以下地址适合截图与后续录屏：

```text
http://127.0.0.1:8899/part1-workflow-pip.html?t=92.0
http://127.0.0.1:8899/part1-workflow-next-pip.html?t=120.0
http://127.0.0.1:8899/part1-creative-pip.html?t=158.5
```

也支持：

```text
#auto,t=158500
```

注意：该 hash 的单位是**毫秒**，`158500` 表示 158.5 秒。传入时间会被限制在各页面的 `T0–DUR` 范围内。

### 4.4 交互

- 空格：播放 / 暂停；
- 拖动进度条：定帧并暂停；
- 0.5× / 1× / 2× / 4×：切换预览倍速；
- 窗口变化：舞台按 `min(innerWidth/1280, innerHeight/720)` 等比缩放。

截图验收应使用 1280×720 浏览器视口。若使用更高 DPI，需明确是否按设备像素输出，避免与视频成片尺寸混淆。

---

## 5. 已知问题与修复建议

### 5.1 P0：艺术字不显示

**现象**

三份页面均无可见大字。浏览器检查得到：

```text
wm.textContent === ""
wm.getBoundingClientRect() === { width: 0, height: 0 }
getComputedStyle(wm, "::before").content === "\"TEMPLATE\"" // 或对应单词
```

**建议修复顺序**

1. 先决定唯一可信的艺术字结构，推荐保留 `data-wm`，让伪元素绘制文字；
2. 给 `.wm` 明确、非零的 `width` 和 `height`，或让它保留一层不可见但参与布局的真实文本；
3. 删除或合并第 43–118 行遗留的旧 `.wm` 规则，特别是三个主题中的 `font-size` / `color` 覆盖；
4. 将字号、行高、定位和裁切统一收敛到 v2 规则，并检查 `::before/::after` 是否能覆盖同一文字盒；
5. 三份主题逐一截图，确认文字可见、未压解说卡/窗口/字幕、边缘裁切符合预期。

**不要只把字号改大**：父元素仍为 0×0 时，改字号无法解决定位盒问题。

### 5.2 P0：创作样张 `/w` → AI 不能自动切换

**代码位置**：`part1-creative-pip.html` 第 250–263 行。

当前 `tick()` 先执行：

```js
if (t >= DUR - 0.02 || cur.el.ended) {
  playing = false;
  cur.el.pause();
  // 结束
  return;
}
```

因此当 `pw.ended === true` 时，会在到达下面的跨段分支前退出。下面的：

```js
if (cur.el === pw && pw.ended && t < CUES.aiStart) { ... }
```

在当前流程中不可达，因为 `t < CUES.aiStart` 与前面的结束条件矛盾。

**实测**

将第一段视频 seek 到 14.1 秒并播放，等待 1.6 秒后：

```json
{
  "timeLabel": "171.7 / 179.5s",
  "playLabel": "暂停",
  "pwEnded": true,
  "pwTime": 14.4,
  "aiHidden": false,
  "aiTime": 0
}
```

**建议修复**

- 把“当前视频结束”和“整个样张结束”拆开；
- 若 `pw` 结束且 `t` 到达 `aiStart`，暂停 `pw`、将 `ai.currentTime` 归零、调用 `ai.play()`，然后继续主动画；
- 只有 `ai` 结束或 `t >= DUR` 时才停止整个播放；
- 同步检查暂停后再播放、从中间进度开始播放、4× 倍速、跳转到 171.7 秒附近、进度条回拖等路径。

### 5.3 P1：CSS 有重复时代与重复定义

`pip-layer.css` 同时保留：

- 第 43–118 行的早期主题与旧 `.wm` 规则；
- 第 120–209 行的艺术字 v2；
- 多个相邻选择器分别声明背景、主题变量和强调色。

这会让后续维护者无法判断哪组规则生效。建议在修复 P0 后做一次小范围合并，但**先截图留存，再做清理**，避免把仍有用的主题规则一起删掉。

### 5.4 P1：预览服务是临时脚本

`_rangeserver.py` 当前硬编码工作目录和端口，且：

- 不支持 suffix range；
- 对非法范围的响应较简略；
- 仅适合本机预览，不应作为生产静态服务。

若只交接样张，可保留并注明用途；若要长期维护，建议把脚本参数化，或使用支持 Range 的标准静态服务器。

### 5.5 P1：素材与图片依赖被忽略目录

三份样张依赖 `_tmp/video-ref/captures/` 和 `_tmp/video-ref/_fix_check/`。交接时必须确认这些文件随项目归档。当前浏览器实测所有引用均存在，但 Git 不会自动携带它们。

---

## 6. 交接验证记录

验证时间：2026-12-01，Windows + Edge（Playwright 驱动），视口 1280×720。

### 6.1 已通过

| 检查 | 结果 |
|---|---|
| 三份 HTML 可加载 | 通过，无页面脚本异常 |
| 共享 CSS 可加载 | 通过 |
| 所有引用图片存在并可解码 | 通过 |
| 所有引用视频可加载 | 通过，`readyState=4`，无媒体错误 |
| 绝对时间定帧 | 通过，HUD 按预期隐藏 |
| 主题选择 | 分别为 `blueprint` / `grid` / `conveyor` |
| 字幕节点 | 存在并渲染 |
| HTTP Range | 三份 HTML、CSS、5 个视频、2 张图片均返回 `206` 与正确 `Content-Range` |

### 6.2 未通过 / 待修复后复验

| 检查 | 结果 |
|---|---|
| `.wm` 可见 | **失败：三份均 0×0** |
| v2 响应式字号 | **失败：被 200/220/210px 旧规则覆盖** |
| 创作样张完整播放 | **失败：停在 171.7 秒，AI 视频未启动** |
| 艺术字不遮挡内容 | 待艺术字可见后复验 |
| 三份样张最终视觉验收 | 未完成 |

### 6.3 验证截图

- `verification/part1-workflow-pip-t92.png`
- `verification/part1-workflow-next-pip-t120.png`
- `verification/part1-creative-pip-t158.5.png`

这些截图记录的是**修复前状态**：可用于确认布局与媒体正常，但不能作为艺术字已完成的证据。

### 6.4 交接时文件指纹

| 文件 | Bytes | Lines | SHA-256 |
|---|---:|---:|---|
| `_tmp/video-ref/pip-layer.css` | 9042 | 193 | `1A358FB3B58DFF98376283247FC83E7C1E278BF97D80356FC0C3AD75109C8FBF` |
| `_tmp/video-ref/part1-workflow-pip.html` | 14363 | 253 | `6E5DAD149AFC8A8C37B894CF6C0ECF347EA54BAE14923FA63B7CE0B1601D1F61` |
| `_tmp/video-ref/part1-workflow-next-pip.html` | 23618 | 411 | `F4D188D4975766C0033A6D47A14AFF587BF4393E8D12650867789122C42FB536` |
| `_tmp/video-ref/part1-creative-pip.html` | 15531 | 293 | `7648B9240F5CD13F62915C835491A5565741A8991EEF9FD333E7401795C2B478` |
| `_rangeserver.py` | 2066 | 53 | `E7CD41AE868891DD0C5066B8911D80CB9612C57E7525EFC9404523FDC786E895` |

下个会话如果看到哈希不同，说明文件已被修改，应先重新跑 §7 的验收，不要直接沿用本结论。

---

## 7. 下个会话的最小验收清单

1. 启动 `_rangeserver.py`，确认 `http://127.0.0.1:8899/` 可访问。
2. 分别打开三份 `?t=` 定帧 URL，确认 1280×720 下无横向滚动、HUD 隐藏。
3. 对每份页面执行：

   ```js
   const el = document.querySelector(".wm");
   const r = el.getBoundingClientRect();
   ({
     text: el.dataset.wm,
     width: r.width,
     height: r.height,
     before: getComputedStyle(el, "::before").content,
     fontSize: getComputedStyle(el).fontSize
   })
   ```

   必须同时满足：`width > 0`、`height > 0`、伪元素内容等于预期单词、截图肉眼可见。

4. 检查三套主题的大字颜色、描边和裁切，确认不遮挡左侧解说卡、画中画窗口、底部字幕。
5. 创作样张从 157.3 秒连续播放到 179.5 秒，确认 171.7 秒自动进入 AI 段。
6. 创作样张分别测试：暂停后继续、从 170 秒开始、4× 播放、拖回 160 秒。
7. 工作流回填样张测试 115.0 / 124.3 / 132.9 秒附近，确认四幕切换和两段视频播放正常。
8. 所有媒体 URL 返回 206；浏览器 console 无脚本错误。
9. 修复后重新生成三张截图，并在本文追加“复验结果”，不要覆盖修复前记录。

---

## 8. 推荐交接顺序

1. **先修 P0 艺术字**：这是当前“背景层未完成”的直接原因；
2. **再修创作样张跨段播放**：保证 22.2 秒可完整播放；
3. **复验三份样张**：静态定帧 + 连续播放 + 倍速 + 拖动；
4. **清理旧 CSS**：只在视觉复验通过后做，避免同时改变太多变量；
5. **正式归档**：把需要交付的 HTML/CSS/素材/服务脚本移入受控目录或打独立压缩包；
6. **最后更新交接结论**：只有上述项目通过后，才能写成“艺术字背景层已完成”。

---

## 9. 复验结果（2026-12-01 晚 · 两个 P0 已修复）

> 本节追加在修复之后，**不覆盖 §0–§7 的修复前记录**。修复前哈希与 §6.4 完全一致（已核实），因此 §5 的根因分析仍然有效。

### 9.1 改了什么

| 文件 | 改动 |
|---|---|
| `_tmp/video-ref/pip-layer.css` | 删除三个主题里旧的 `.wm { font-size:200/220/210px; color:… }` 覆盖（原第 62/82/113 行）。把 v2 艺术字改为：`::before` 用 `position:relative; display:inline-block` 承载渐变实心 + 描边并**撑出文字盒**，`::after` 绝对定位做重影；字号走 `clamp(170px,20vw,300px)`。备份 `pip-layer.css.bak-20261201-before-art-fix`。 |
| `_tmp/video-ref/part1-creative-pip.html` | 重写 `tick()`/`playBtn.onclick`：新增 `anchorT/anchorV` 段起点锚点；用「当前视频 `ended`」驱动 pw→ai 切段（原逻辑靠 `t>=aiStart`，但 t 由视频 currentTime 反推、pw 播完恒等于 171.7s，分支不可达）；切段时 `t=aiStart`、`ai.currentTime=0`、`ai.play()`，只有 ai 结束或 `t>=DUR` 才停。备份 `part1-creative-pip.html.bak-20261201-before-crossseg`。 |
| `docs/promo/qa/gate.py` | 探针 JS 增 `art` 采样（盒宽高/伪元素内容/字号/zIndex）；Python 侧新增 G4-art-box / G4-art-content / G4-art-responsive-font / G4-art-under-content 四条断言；补 `part1-creative-pip` spec；修探针用 `file://` 加载时相对 CSS 断链的问题（运行时复制 `<link>` 引用的 CSS 到临时探针目录）。 |
| `_tmp/video-ref/_fix_check/check_pip_art_crossseg.cjs`（新增） | Playwright 回归：三份艺术字可见盒 + 伪元素内容 + 响应式字号 + 层级；创作样张跨段播放、播到片尾、暂停/继续、4× 倍速跨段、播放中拖回第一段、无页面异常。 |

### 9.2 验证结果

| 检查 | 结果 |
|---|---|
| 八份样张完整 gate（含新增 G4） | **189/189**（13+14+11+24+**25**+**50**+29+**23**） |
| `check_pip_art_crossseg.cjs` | **21/21**（修复前 3×G4-art-box 红 + 跨段 waitForFunction 超时） |
| 红测：把 CSS 换回修复前备份 | gate 精确报红 `G4-art-box w=0 h=0` 与 `G4-art-responsive-font 200px`（23/25），证明断言抓得住回退 |
| 既有播放/HUD 回归 | `check_hud_layout` 21/21、`check_pip_playback` 13/13、`check_next_pip_playback` 22/22、`check_fix_playback` 9/9 全绿 |
| 三套主题截图亲验 | `_tmp/video-ref/_fix_check/art-crossseg/{template,pipeline,workflow}-art.png`：大字从底部露出、描边渐变清晰，不遮挡解说卡/窗口/字幕 |

### 9.3 v5：按 starlit 官网重做巨型背景字（同日晚，覆盖 §9.1 的 v4 修法）

用户补发两张截图：图1 是上一轮修好的样子（大字缩在右下角只露一条），图2 是 starlit 官网（**巨型描边字横贯画面中部、星光圆环/散点、内容浮在字前形成纵深**），并指出「之前优化的中途就中断了」。据此把艺术字从 v4 的「右下露一条」重做为 v5：

- `pip-layer.css` 顶部演进史升到 v5；`.wm` 定位由 `right:-90px;bottom:-118px` 改为 `left:50%;top:50%;transform:translate(-50%,-50%)`，字号 `clamp(240px,20vw,340px)`（实测 256px，避开 gate 的 200/210/220 红-line）；
- `::before` 加粗描边到 `2px` + `text-shadow` 光晕，渐变实心提亮；`::after` 改双层错位描边重影；
- `.wmDots` 星光散点、`.wmRing` 三环（大环/中环/带发光小圆标）配主题变量；三套主题补 `--wm-glow`/`--wm-dot` 并提亮 `--wm-fill`；
- 层级不变（字 z-index:1，解说卡 6、画中画 7、字幕 20），字被内容压住形成纵深。
- 备份 `pip-layer.css.bak-20261201-before-starlit-v5`。三张 v5 截图覆盖 `_tmp/video-ref/_fix_check/art-crossseg/{template,pipeline,workflow}-art.png`，已放大亲验。

### 9.12 ③ 段改用项目截图（同日，用户「资产库可以用项目截图展示」）

- 用户定案：③ 段不用录屏占位，改**项目真实截图**。产出精确清单 `docs/promo/asset-library-screenshot-list.md`：五幕 A–E 各 1–3 张，精确到界面路径（RepoGallery 主界面/新建组弹层/语义搜索/详情提示词/标签/视觉描述/GBC/图站市场/凭证页）；隐私红线：真实作品名/角色卡名不进交付、凭证只拍"已配置"不拍明文 key。
- ⚠ 环境探查结论（别再走）：本轮起过隔离实例 8015/5175，但**隔离前端 5175 实际请求的是 8010（用户真实后端）**——`VITE_DEV_API_ORIGIN` 没生效，页面显示真实作品名（Anima 等），不能用来截干净图。尝试建"演示作品"仓库后核查 `backend/data/repos.json`（70 个仓库）**无污染**，新建实际写进隔离 `promo-clean-data`。隔离实例已停。要截干净图必须用能真正隔离 API 的方式（如桌面壳协商端口），否则只能由用户在真机截、我按清单裁切脱敏。

### 9.11 ③ 资产库样张开工 + 口播/TTS 进度登记（同日）

用户定案：**配音走 TTS 合成，先做画面、最后准备配音**。

- 核实口播真源 `docs/promo/voiceover-master.md` v10：逐字稿已全定稿（350 行，①36+②28+③8 句）；但**真人录音 0 秒**——工作区仅 11-24 的 8s 角色示例音轨 `audio/tang_audio_f8s.m4s`（非旁白），Videos 目录只有录屏。WORKLOAD 文档「前 144.1s 已录」的说法无素材支持，已纠正。TTS 用项目 IndexTTS 链路，对轨后按 master 第 16 行「录音后整段重对齐、不改事件顺序」重排 CUES，最后做，不阻塞画面。
- 核实时间轴：② 段 144.1–247.7s，③ 段 247.7–279.1s 直接相接，**②C 已被③取代**（WORKLOAD「②C 起点未定」已过期）。
- ③ 样张 `part1-asset-library.html`（247.7–279.1s，8 句）：五幕换构图 A 文件流入 / B 层级分组 / C 语义索引+提示词 / D 派生信息（打标/视觉描述/GBC）/ E 图站导入（pixiv/danbooru），每幕 `.recSlot` 录屏占位；字幕 8 句逐字照 master 精确换算；艺术字 ASSETS（已淡化）。
- gate 加 `part1-asset-library` spec（23/23）；五幕定帧亲验字幕/幕切换正确、无异常。
- ⚠ 踩坑：③ 树节点文字深棕落暗底要提亮，但 `.row`/`.vnote` 若用通用覆盖会误伤——`.vnote` 是浅底卡，覆盖成白字变白底白字。最终只提亮 `#actB .row`（双 id 精确限定），`#actE .gate` 同理；②B 白卡 `.gate` 保持深字（实测 rgb(76,68,55) 未变）。
- 素材清单 `docs/promo/asset-library-recording-needs.md`（五幕各拍什么/时长/隐私红线/TTS 待办）。十份样张 gate **235/235**，已同步 `promo-samples/`（12 HTML / 118 引用零缺失）。

### 9.10 开场样张背景轻微点缀（同日，用户「画风基础轻微点缀，不改风格」）

用户指出开场（0–44.3s）样张背景也需适当优化，但要求**基于米黄纸面画风轻微点缀、不换风格**。

- `part1-chatwin-demo.html` 备份 `.bak-20261201-before-bg`；原本背景只有 `#stage:after` 极淡径向暗角（`.06`），底色近纯色。
- 在空闲的 `#stage:before`（z-index:0，沉在内容卡之下）加三层：极淡纸纤维点阵 `rgba(120,96,58,.10)` 28px 网格 + 左上暖琥珀光斑 `rgba(190,145,70,.10)` + 右下灰绿光斑 `rgba(124,139,111,.11)`；`#stage:after` 暗角 `.06→.075`。**未动任何内容/版式/配色基调**。
- 5s/15s 定帧亲验：大片留白镜头能看到克制的颗粒与暖光斑，画风一致、内容卡不受影响；先做了更淡一版（`.075`）觉得点缀感偏弱，微调到当前值。
- 九份样张 gate 212/212，已同步 `promo-samples/`（116 引用零缺失）。

### 9.9 AI 编排末帧延伸 0.5s → 成片到 3:00（同日，用户裁决）

用户指出「AI 编排生成的图片不完全展示，录播延伸 1s（查看原完整录播怎么裁），口播留空，时长到 3:00」。

- **还原裁剪记录**（从 DSH 会话历史找到）：`ai_clip.mp4` 7.8s 由 `C:\Users\<用户名>\Videos\2026-12-01 00-22-41.mp4` 四段拼成——a1 `272.025–277.580`(5.555s)、a2 `286.289–287.434`(1.145s)、a3 `868.555–868.655`(0.1s)、a4 `944.200–945.200`(1.0s，即 15:44.200–15:45.200)。用户确认「就是把最后一段的 15:44.200–15:45.200 尾部变为 15:45.700」⇒ a4 结束 945.200→945.700，ai_clip **7.80s→8.30s**。
- 源视频存在且与 `录屏-原始-20261201.mp4` 同字节(135MB)。重裁方案与原件完全一致（同样四段 concat、libx264 crf18 60fps），只改 a4 终点；抽帧确认 945.700 正是生成图片（雪夜咖啡店）完整展示。备份 `ai_clip.mp4.bak-20261201-before-extend`，开发与归档均已替换（SHA256 一致）。
- `part1-creative-pip.html`：DUR/end 179.50→180.00、aiSpan/aiLen 7.80→8.30、HUD max 180、字幕末句仍到 179.50（口播不动）、179.50–180.00 留白；gate spec 同步（23/23）。跨段脚本片尾断言 `>=179.45`→`>=179.95`，21/21（片尾 t=179.98、aiTime=8.28）。
- **成片到 3:00**：重渲末两段——144.1–157.3 仍用 `part1-creative-mode.html`（②A 条件动画+绑定弹窗）、157.3–180.0 换成 `part1-creative-pip.html`（/w + AI 编排含延伸成图）；前 5 段帧复用 `review-20261201/frames`。`export_review_20261201.py` 输出改 `review-20261201-180/frames`（注意 report 路径要用 `OUT.parent`，曾写死旧目录），5400 帧 / 180.0s。
- 成片 `Demiurge_宣传片_前180秒审片_2026-12-01-3min.mp4` **11,155,858 B / 180.0s / 1280×720/30fps**，解码 exit 0；15 点接缝表亲验：157.3 切到 creative-pip、179.266/179.966 均为成图完整展示；末帧 179.9 图片在画中画内完整显示、字幕已留白。
- 看样页顶部换成 3:00 版（179.5s 版与 11-28 版留对照）；成片+报告同步 `promo-samples/`（116 引用零缺失）。

### 9.8 连续审片重出（同日，用户「重新出一个连续审片的 180s，整体看一遍」）

- 用当前最新视觉（淡化大字 + 提亮正文）重渲染前 180s：`_tmp/video-ref/_fix_check/export_review_20261201.py` 输出到独立目录 `review-20261201/frames`（避免复用 11-28 旧帧缓存），段映射与视频时间逻辑与 11-28 版一致（六段：chatwin 0–44.3 / fix 44.3–73.3 / comfyui 73.3–90.9 / workflow-pip 90.9–110.5 / workflow-next 110.5–144.1 / creative 144.1–179.5）。
- **5385 帧 / 179.5s / 1280×720 / 30fps**，渲染耗时 335s；`encode_review_20261201.py` 编码成 `Demiurge_宣传片_前180秒审片_2026-12-01.mp4` **10,456,039 B**，H.264 yuv420p + AAC，全片解码 exit 0、无错误；音频仍在 63.2–70.2s（静音 -91dB → 有声 -8dB → 静音）。
- `verify_review_20261201.py` 生成 12 帧接缝联系表并亲验：六段衔接正确、pip/next/creative 段画面为淡化+提亮后的当前视觉；成片抽帧 `check-pip92.png` 确认正文亮白、背景字暗纹理。
- 看样页顶部已换成 12-01 版（11-28 版保留作对照）；成片与三份报告、接缝表已同步 `promo-samples/`（归档 115 引用零缺失）。

### 9.7 正文对比度提亮（同日，用户裁决）

用户再指出「介绍的文字不要和背景一个色调，要能看清」。根因：4 份引用 `pip-layer.css` 的样张（workflow-pip / next-pip / creative-pip / skills-batch），解说卡正文是写死在各自内联 `<style>` 的深棕色（`#3C352A`/`#5E5546`/`#4C4437`），落在暗主题背景上等于同色系、被吃掉。

- 不改 4 份 HTML，只在共享 `pip-layer.css` 末尾追加「正文对比度覆盖」段：用 `#stage` 前缀提升特异性把 h2→`#F2F5FA`、lead/pt→浅灰白 `.88~.92`、hot→亮紫 `#B9A8FF`、kicker→浅灰 `.74`、brand/sect→浅色；浅底小方块 `.tick` 不覆盖（避免白字白底）。
- ②B 五幕结构无 `.stepCard`，其文字写成 `#actX .cap`（含 id，特异性 1,1,0）；第一版 `#stage .cap` 同分、因 `<link>` 在前被内联覆盖白写。改用 `#stage .act .cap`（1,2,0）才生效。白底浅卡上的 `.gate` 四关阶梯保持深字，**不覆盖**（否则白底白字）。
- 备份 `pip-layer.css.bak-20261201-before-text-contrast`。截图 `contrast-pip/creative/skillsB2.png` 亲验：标题亮白、正文浅灰白、重点亮紫，与暗背景/暗艺术字层次分明；`.gate` 白卡深字保持。
- 另外两份暗背景但不引用共享 CSS 的样张（fix-demo 暗舞台、creative-mode）经截图核对，文字本就是亮色/白底深字，无需改。
- 四份受影响样张 gate 全绿、全片九份 212/212；覆盖版 CSS 已同步 `promo-samples/`。

### 9.6 背景字淡化（同日，用户裁决）

用户给两张截图指出：背景大字颜色太亮、与正文颜色冲突，导致更重要的文字被遮掩；要求「首先把所有背景字淡化」，以参考网址为准——背景艺术字不该那么突出，**只作衬托**。

- `pip-layer.css` 备份 `pip-layer.css.bak-20261201-before-fade-wm`。
- `.wm` 加总闸 `opacity:.42`（所有主题统一压暗）；`::before` 描边 2px→1px、`--wm-line` 由 .38/.34 降到 .16/.15、去掉 `text-shadow` 光晕；三主题 `--wm-fill` 由 .26 降到 .10、`--wm-glow` .16→.06、`--wm-dot` .70→.34、`--wm-ghost` 减半；散点 opacity .38→.18、三环 .5/.38/.7→.28/.22/.4。
- 三张定帧截图亲验 `faded-pip.png`/`faded-creative.png`/`faded-skillsB.png`（在 `_tmp/video-ref/_fix_check/`）：TEMPLATE/WORKFLOW/BATCH 都成暗纹理，左侧正文清晰可读、不再被压住。
- gate 四份受影响样张全绿（25/25、50/50、23/23、23/23）；淡化版 CSS 已同步到 `promo-samples/`。

### 9.5 样张归档（同日续作）

用户要求「接着做样张归档」，已完成：

- 归档到**仓库根 `promo-samples/`**（受版本控制，63 个文件 / 59.0 MiB），含八份样张、共享 CSS、全部素材、连续审片 MP4、支持 Range/206 的 `_rangeserver.py`、`qa/gate.py` 副本、观看入口 `看样张.html`。
- **不放在 `docs/promo/samples/`**：`.gitignore:152` 整目录忽略 `docs/promo/`（第三方参考片逐字稿等内部资料不进公开库）。`promo-samples/` 未被忽略，已确认可被 Git 跟踪。
- 归档方式：从 `archive_manifest.json` 精确依赖闭包复制（63 文件，missing=0），不改 HTML/CSS 的相对引用；`_rangeserver.py` 的 `os.chdir` 改为脚本所在目录，端口可用 `PROMO_SAMPLES_PORT` 覆盖。清单脚本与归档脚本在 `_tmp/video-ref/_fix_check/`（`collect_archive_manifest.py`、`archive_samples.py`）。
- 新增 `promo-samples/README.md`、`qa/verify_links.py`、`qa/smoke_archived.cjs`。
- 验证：相对引用 **112 个零缺失**；归档副本全套 gate **189/189**；Playwright 冒烟 **6/6**（定帧+艺术字+跨段+片尾+无异常）；真实专名（53 条）与本机绝对路径扫描均零命中；`git diff --check` 干净。
- 边界：`_tmp/video-ref/` 的历史备份、探针、第三方参考片仍留开发态，未进归档。

### 9.4 仍未完成（不属于这两个 P0）

- §5.3 的 P1「CSS 有重复时代与重复定义」只做了最小修复（删掉覆盖 v2 的三条旧 `.wm` 规则），未做全量合并。
- ~~样张尚未正式归档~~ → 已完成，见 §9.5。
- ②B/②C/③ 段样张、90.90s 后口播、音效层、全片导出仍按 `docs/promo/WORKLOAD-2026-11-30-remaining.md` 所列待办推进，本轮未涉及。
- `check_creative_mode_playback.cjs`（测的是 `part1-creative-mode.html`，**不引用** `pip-layer.css`、无 `.wm`）本次单跑卡在等待未出结果，属既存问题，与 v4/v5 改动无关，未计入本次回归。
