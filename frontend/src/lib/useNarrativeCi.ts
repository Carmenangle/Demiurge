import { useCallback, useEffect, useRef, useState } from "react";
import { listNarrativeCi, resolveNarrativeCi } from "../api/narrative";

export function useNarrativeCi(outputDir: string, repoId: string, open: boolean) {
  const [result, setResult] = useState<Awaited<ReturnType<typeof listNarrativeCi>>>({ items: [] });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const requestRef = useRef(0);

  const load = useCallback(async (resolution?: { id: string; status: string }) => {
    const request = ++requestRef.current;
    setError("");
    if (!outputDir || !repoId) {
      setError("请先配置仓库文件夹并选择作品。");
      return;
    }
    setLoading(true);
    try {
      if (resolution) await resolveNarrativeCi(outputDir, repoId, resolution.id, resolution.status);
      if (request !== requestRef.current) return;
      const next = await listNarrativeCi(outputDir, repoId, "open");
      if (request === requestRef.current) setResult(next);
    } catch (error) {
      if (request === requestRef.current) setError(error instanceof Error ? error.message : "诊断请求失败。");
    } finally {
      if (request === requestRef.current) setLoading(false);
    }
  }, [outputDir, repoId]);

  useEffect(() => {
    if (!open) return;
    void load();
    return () => { requestRef.current++; };
  }, [open, load]);

  return { items: result.items ?? [], arms: result.arms ?? null, loading, error, load };
}
