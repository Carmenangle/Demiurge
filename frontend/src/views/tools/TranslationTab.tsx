import { PageShell } from "../../components/layout/PageShell";
import { TranslationTool } from "../../components/TranslationTool";
import type { Settings } from "../../stores/settings";

/** 多功能工具 → 翻译：与右侧快捷工具共用同一个 TranslationTool。 */
export function TranslationTab({ onBack, settings, update }: {
  onBack: () => void;
  settings?: Settings;
  update?: (patch: Partial<Settings>) => void;
}) {
  return (
    <PageShell title="翻译" back={onBack}>
      <p style={{ color: "var(--text-muted)", fontSize: 12, margin: "0 0 4px" }}>
        百度翻译开放平台全功能 / Google 文本翻译；百度各页签共用 AppID 与密钥，只保存在本机设置档。
      </p>
      <TranslationTool settings={settings} update={update} />
    </PageShell>
  );
}
