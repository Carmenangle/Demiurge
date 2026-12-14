// 后端统一后台任务：轮询 GET /jobs，把视觉索引/数据表补充/缩略图等**长时操作**的进度
// （X/N）暴露给「后台活动」面板(SupportWidget)展示进度条（2026-10-18）。
// 与 comfyBackgroundActivity 并列：那个管 ComfyUI 出图（纯前端 localStorage），这个管后端 Job。
import { listJobs, type JobInfo } from "../api/jobs";
import { type Generation } from "../api/ai/rag";

export type JobActivity = JobInfo;

const POLL_MS = 1500;
const listeners = new Set<(items: JobActivity[]) => void>();
let snapshot: JobActivity[] = [];
let timer: ReturnType<typeof setInterval> | null = null;

// 客户端驱动的 job（反推/描述/场景图）登记目标资产，供「后台活动」点击深链回该图详情（2026-11-19）。
// 这些 job 的 worker 跑在浏览器里、目标只有前端知道，后端 JobInfo 不带资产引用 ⇒ 前端按 jobId 记一份。
// 随快照收敛防无界增长；登记后 5s 宽限——job 刚建、还没进首次轮询快照时不被在途轮询误清。
const TARGET_GRACE_MS = 5000;
const jobTargets = new Map<string, { gen: Generation; at: number }>();
export function registerJobTarget(jobId: string, gen: Generation) {
  if (jobId) jobTargets.set(jobId, { gen, at: Date.now() });
}
export function jobTarget(jobId: string): Generation | undefined {
  return jobTargets.get(jobId)?.gen;
}

async function refresh() {
  try {
    const r = await listJobs();
    snapshot = (r.jobs || []).slice();
  } catch {
    return; // 后端离线/重启：保留上次快照，不清空（避免面板闪烁）
  }
  const live = new Set(snapshot.map((j) => j.id));
  const now = Date.now();
  for (const [id, entry] of jobTargets) {
    if (!live.has(id) && now - entry.at > TARGET_GRACE_MS) jobTargets.delete(id);
  }
  listeners.forEach((fn) => fn(snapshot));
}

function ensurePolling() {
  if (timer) return;
  void refresh();
  timer = setInterval(() => { void refresh(); }, POLL_MS);
}

export function subscribeJobActivities(listener: (items: JobActivity[]) => void) {
  listeners.add(listener);
  ensurePolling();
  listener(snapshot);
  return () => { listeners.delete(listener); };
}

/** 任务类型 → 面板标题。 */
export const JOB_KIND_LABEL: Record<string, string> = {
  visual_index: "视觉索引",
  thumbnails: "补缩略图",
  sync_index: "仓库同步",
  tag_infer: "反推打标",
  vlm_describe: "视觉描述",
};
