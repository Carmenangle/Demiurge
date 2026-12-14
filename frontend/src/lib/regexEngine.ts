// 前端正则引擎：显示层（markdownOnly）用，与后端 regex_engine.py 同逻辑、不同 runtime。
// 后端跑存储/发送档（USER_INPUT/AI_OUTPUT/WORLD_INFO/推理，改落库或改提示）；
// 这里跑显示档——把 AI 输出里的 <think> 灰魂吐槽、状态块等按脚本隐藏/压缩后再渲染。
// 对标 SillyTavern extensions/regex/engine.js（原生 JS 正则，方言天然一致）。

export const Placement = {
  MD_DISPLAY: 0,
  USER_INPUT: 1,
  AI_OUTPUT: 2,
  SLASH_COMMAND: 3,
  WORLD_INFO: 5,
  REASONING: 6,
  IMAGE_PROMPT: 7,
} as const;

// ST RegexScriptData（camelCase，与卡/全局库原样一致）
export interface RegexScript {
  id?: string;
  scriptName?: string;
  findRegex: string;
  replaceString?: string;
  trimStrings?: string[];
  placement?: number[];
  disabled?: boolean;
  markdownOnly?: boolean;
  promptOnly?: boolean;
  runOnEdit?: boolean;
  minDepth?: number | null;
  maxDepth?: number | null;
  substituteRegex?: number;  // 查找时的宏：0 不替换 / 1 原始 / 2 转义
}

// ReDoS 防护（2026-10-24 二轮审计，2026-11-29 审计 R4 P3-3 补第二道）：
// 与后端 regex_engine.py 同逻辑双端合同——常量值与判定必须两边同步改，各有测试锁锚。
// 显示层跑在 UI 主线程，一条指数/多项式回溯模式即可冻结整个界面（实测 `(a|a)+$` 对 28 个
// 字符耗时 64.9 秒、`(\w+\s?)+$` 50.7 秒 ⇒ 界面「冻住后连预设都删不掉」）。
// 两道确定性防线 + 一道实测兜底：
// ① pattern/输入/脚本数上限；
// ② 「组内含无界量词化原子 + 组自身被无界量词修饰」的指数经典形态拒编译；
// ③ **固定样本预算探测**（2026-11-29 新增，补 ② 登记过的已知局限）：形态启发抓不住的
//    交替歧义（`(a|aa)+`）与多项式形态，在编译后用短样本实测——超预算即拉黑该 script。
//    探测只在**首次见到该 pattern** 时跑，结果按 pattern 缓存（见 _PROBE_CACHE），
//    因此流式重渲染的重复代价是一次 Map 查询。
// 已知局限（登记而非假装解决）：③ 是启发式时间预算，不是沙箱；真正的根治是 Worker 化 +
// timeout 终止（本次未做，见技术手册 F 册）。
export const MAX_PATTERN_CHARS = 2000;
export const MAX_INPUT_CHARS = 400_000;
export const MAX_SCRIPTS_PER_RUN = 64;
// 探测预算：单 pattern 全部样本累计的墙钟上限（毫秒）。
// 实测（Node 22，2026-11-29）：良性正则（`喵+`/`\\[(\\d+)\\]`/`(?:https?:\\/\\/)?(\\S+)`/
// `\\s*(\\w+)\\s*`/`(?<y>\\d{4})年`/think 块/中文类）全部 **≤0.15ms**；
// 坏形态 `(a|a)+` n=22 时 483ms、n=30 时 13507ms；`(a|aa)+` n=30 时 20.9ms。
// 预算 8ms：相对良性底数留 50 倍余量（防冷启动/JIT 抖动），同时能抓住全部坏形态的量级。
// ⚠ 别把它调大「以免误杀」——误杀风险远小于一条 13 秒的界面冻结（实测 `(a|a)+` 在
// 真机 28 字符上 64.9 秒），且良性模式的实际开销比预算低两个数量级。
export const PROBE_BUDGET_MS = 8;
// 探测样本固定且**不含用户数据**。三个要害（都是实测踩出来的）：
// ① 样本必须有**重复字符段**——回溯爆炸只发生在"同一段可以被无数种方式切分"的输入上；
// ② 探测必须做**全串锚定匹配**（`^(?:src)$`）：未锚定的 `(a|a)+` 在纯 `a` 串上第一个
//    位置就匹配成功即返回（实测 0.1ms，探测形同虚设），只有把整串钉死、且结尾字符不可能
//    被模式吃下，引擎才被迫穷尽所有切分 ⇒ 指数回溯现形；
// ③ 🔴 **长度必须递增排列**：预算只能在一次 `test()` **返回之后**检查——单次调用本身就
//    可能跑几十秒（`(a|a)+` n=34 实测 >60s），直接拿大样本开刀等于把「预算是保护」变成
//    「预算是马后炮」。递增序列让 n=30 那次先超预算并 break，大样本永远轮不到。
//    实测分界：良性正则 ≤0.24ms；`(a|aa)+` n=30 才 198ms（n=22 仅 4ms）；
//    `(a|a)+` n=22 已 483ms。故 30 是「最快坏形态也过线、良性仍两个数量级低于预算」的点。
const PROBE_SAMPLES: readonly string[] = [
  "a".repeat(22) + "b",                      // 先探：交替歧义在这里已 483ms
  "a".repeat(30) + "b",                      // 再探：多项式/较慢变体（(a|aa)+ = 198ms）
  "aaaaaaaaaaaaaaaaaaa  b",                  // 空白分隔类，必须排在爆炸样本之后
  "123-456-7890xxxxxxxx",                    // 数字/分隔符混合
];
const _PROBE_CACHE = new Map<string, boolean>();

function isQuant(body: string, i: number): boolean {
  if (i >= body.length) return false;
  const c = body[i];
  if (c === "+" || c === "*" || c === "?") return true;
  if (c === "{") {
    const close = body.indexOf("}", i + 1);
    if (close !== -1 && close - i <= 32) {
      const inner = body.slice(i + 1, close);
      return /\d/.test(inner) && /^[0-9,]+$/.test(inner);
    }
  }
  return false;
}

function quantUnbounded(body: string, i: number): boolean {
  const c = body[i];
  if (c === "+" || c === "*") return true;
  if (c === "{") {
    const close = body.indexOf("}", i + 1);
    if (close !== -1) {
      const upper = body.slice(i + 1, close).split(",", 2);
      return upper.length === 2 && !/^\s*\d+\s*$/.test(upper[1]);
    }
  }
  return false; // ? 与 {n,m} 有界
}

function skipQuant(body: string, i: number): number {
  let j = i + 1;
  if (body[i] === "{") {
    const close = body.indexOf("}", i + 1);
    j = close === -1 ? body.length : close + 1;
  }
  if (j < body.length && body[j] === "?") j += 1;
  return j;
}

/** 检测 (a+)+ 家族：某层的组被无界量词修饰、且组内顶层已有无界量词化原子。
 *  有界外量词（(a+)?、(?:https?://)?）放行——真实卡里大量存在且非指数回溯。 */
export function hasNestedUnboundedQuant(body: string): boolean {
  const n = body.length;
  let i = 0;
  let depth = 0;
  const levelUnbounded: boolean[] = [false]; // 每层组：顶层是否出现「原子 + 无界量词」
  while (i < n) {
    const c = body[i];
    if (c === "\\") {
      i += 2;
    } else if (c === "[") {
      let j = i + 1;
      if (j < n && body[j] === "^") j += 1;
      if (j < n && body[j] === "]") j += 1;
      while (j < n && body[j] !== "]") j += body[j] === "\\" ? 2 : 1;
      i = j + 1;
    } else if (c === "(") {
      if (body.startsWith("(?#", i)) {
        const end = body.indexOf(")", i + 3);
        i = end === -1 ? n : end + 1;
        continue;
      }
      depth += 1;
      levelUnbounded.push(false);
      i += 1;
      continue;
    } else if (c === ")") {
      i += 1;
      if (depth > 0) {
        const inner = levelUnbounded.pop() as boolean;
        depth -= 1;
        if (isQuant(body, i)) {
          const unbounded = quantUnbounded(body, i);
          if (inner && unbounded) return true;
          if (unbounded) levelUnbounded[depth] = true;
          i = skipQuant(body, i);
        }
      }
      continue;
    } else {
      i += 1;
    }
    if (i < n && isQuant(body, i) && quantUnbounded(body, i)) {
      levelUnbounded[depth] = true;
      i = skipQuant(body, i);
    }
  }
  return false;
}

// 把 /body/flags 或裸 body 编译成 RegExp（全局替换需 g）。失败返回 null（对标 regexFromString 容错）。
function compile(pattern: string): RegExp | null {
  if (!pattern) return null;
  if (pattern.length > MAX_PATTERN_CHARS) return null;
  let body = pattern;
  let flags = "";
  if (pattern.length >= 2 && pattern.startsWith("/")) {
    const last = pattern.lastIndexOf("/");
    if (last > 0) {
      body = pattern.slice(1, last);
      flags = pattern.slice(last + 1);
    }
  }
  if (hasNestedUnboundedQuant(body)) return null;
  if (!flags.includes("g")) flags += "g"; // 默认全替，与 Python re.sub 一致
  let compiled: RegExp;
  try {
    compiled = new RegExp(body, flags);
  } catch {
    return null;
  }
  if (!patternProbeOk(pattern, compiled)) return null;
  return compiled;
}

/** 固定样本预算探测（2026-11-29 R4 P3-3）：能在预算内跑完 ⇒ true；超时/抛错 ⇒ false。
 *
 * 只测**编译后**的模式，形态启发拦不住的交替歧义与多项式形态在这里暴露。
 * 结果按 pattern 串缓存（同一个坏 pattern 只付一次代价）。
 *
 * 探测手法（关键，别"优化"掉）：对每条样本做 `^(?:src)$` 形式的**全串**匹配。
 * 未锚定的 `(a|a)+` 在纯 `a` 串上第一个位置就匹配成功、立刻返回（实测 0.1ms），
 * 加不加尾部 `b` 都探不出来；只有把整串钉死、且结尾字符不可能被模式吃下，
 * 引擎才被迫穷尽所有切分方式 ⇒ 指数回溯现形（同样本 64ms）。
 */
export function patternProbeOk(pattern: string, re?: RegExp): boolean {
  const cached = _PROBE_CACHE.get(pattern);
  if (cached !== undefined) return cached;
  let probe: RegExp;
  try {
    probe = re ?? new RegExp(pattern);
  } catch {
    _PROBE_CACHE.set(pattern, false);
    return false;
  }
  let runner: RegExp;
  try {
    // 全串锚定 + 保留原 flags（i/s/m 等语义不能丢），源串包一层非捕获组
    runner = new RegExp(`^(?:${probe.source})$`, probe.flags.replace("g", ""));
  } catch {
    _PROBE_CACHE.set(pattern, false);
    return false;
  }
  let ok = true;
  const started = performance.now();
  for (const sample of PROBE_SAMPLES) {
    try {
      runner.test(sample);
    } catch {
      ok = false; // 反方言/超时限等一律按不安全处理
      break;
    }
    if (performance.now() - started > PROBE_BUDGET_MS) {
      ok = false;
      break;
    }
  }
  if (performance.now() - started > PROBE_BUDGET_MS) ok = false;
  _PROBE_CACHE.set(pattern, ok);
  return ok;
}

/** 测试/调试用：清空探测缓存（生产路径不需要调用）。 */
export function clearRegexProbeCache(): void {
  _PROBE_CACHE.clear();
}

function filterMatch(matched: string, trimStrings?: string[]): string {
  let out = matched;
  for (const t of trimStrings || []) if (t) out = out.split(t).join("");
  return out;
}

function runScript(script: RegexScript, text: string): string {
  if (script.disabled || !script.findRegex || !text) return text;
  const re = compile(script.findRegex);
  if (!re) return text;
  return text.replace(re, (...args) => {
    // args: match, p1, p2, ..., offset, string, [groups]
    const groups = typeof args[args.length - 1] === "object" ? args[args.length - 1] : undefined;
    const repl = (script.replaceString || "").replace(/\{\{match\}\}/gi, "$0");
    return repl.replace(/\$(\d+)|\$<([^>]+)>/g, (_m, num, name) => {
      let val: string | undefined;
      if (num !== undefined) val = num === "0" ? String(args[0]) : (args[Number(num)] as string | undefined);
      else if (name && groups) val = groups[name];
      if (!val) return "";
      return filterMatch(val, script.trimStrings);
    });
  });
}

function applies(
  s: RegexScript,
  opts: { isMarkdown: boolean; isPrompt: boolean; isEdit: boolean; depth?: number },
): boolean {
  const md = !!s.markdownOnly;
  const pr = !!s.promptOnly;
  if (!((md && opts.isMarkdown) || (pr && opts.isPrompt) || (!md && !pr && !opts.isMarkdown && !opts.isPrompt)))
    return false;
  if (opts.isEdit && s.runOnEdit === false) return false;
  if (typeof opts.depth === "number") {
    if (s.minDepth != null && s.minDepth >= -1 && opts.depth < s.minDepth) return false;
    if (s.maxDepth != null && s.maxDepth >= 0 && opts.depth > s.maxDepth) return false;
  }
  return true;
}

// 对标 getRegexedString：按序跑命中 placement 且通过三档/depth 过滤的脚本。
export function runScripts(
  text: string,
  placement: number,
  scripts: RegexScript[],
  opts: { isMarkdown?: boolean; isPrompt?: boolean; isEdit?: boolean; depth?: number } = {},
): string {
  if (typeof text !== "string" || !text) return text;
  // ReDoS 上限（与后端同语义）：超长输入整轮跳过、脚本数截到前 N（保 ST 顺序优先级）。
  if (text.length > MAX_INPUT_CHARS) return text;
  const list = scripts.slice(0, MAX_SCRIPTS_PER_RUN);
  const o = { isMarkdown: false, isPrompt: false, isEdit: false, ...opts };
  let out = text;
  for (const s of list) {
    if (!applies(s, o)) continue;
    if (s.placement && s.placement.length > 0 && !s.placement.includes(placement)) continue;
    out = runScript(s, out);
  }
  return out;
}
