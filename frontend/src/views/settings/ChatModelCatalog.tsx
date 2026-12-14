import { X } from "lucide-react";
import { groupCatalogEntries } from "../../lib/pluginChannelGroups";
import type { ChatModel } from "../../stores/settings";

type Props = Pick<ChatModel, "models" | "modelName"> & {
  onChange: (patch: Partial<Pick<ChatModel, "models" | "modelName">>) => void;
};

export function ChatModelCatalog({ models, modelName, onChange }: Props) {
  if (!models?.length) return null;
  return (
    <div className="model-catalog" aria-label="API 模型目录"
      style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 4 }}>
      {groupCatalogEntries(models).map((segment) => (
        <div key={segment.key} style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
          {segment.key && <span className="field-hint">{segment.key}：</span>}
          {segment.entries.map((entry) => {
            const active = entry.id === modelName;
            return (
              <span key={entry.id} style={{
                display: "inline-flex", alignItems: "center", gap: 2,
                border: "1px solid var(--line, #3a3a44)", borderRadius: 6,
                padding: "1px 4px", opacity: active ? 1 : 0.72,
              }}>
                <button type="button" className="btn" aria-pressed={active}
                  style={{ padding: "0 4px", border: "none", background: "transparent", fontWeight: active ? 700 : 400 }}
                  onClick={() => onChange({ modelName: entry.id })}>
                  {entry.label || entry.id}
                </button>
                <button type="button" className="btn" aria-label={`从目录移除 ${entry.id}`}
                  style={{ padding: "0 2px", border: "none", background: "transparent" }}
                  onClick={() => {
                    const remaining = models.filter((item) => item.id !== entry.id);
                    onChange({ models: remaining, modelName: active ? remaining[0]?.id || "" : modelName });
                  }}>
                  <X size={12} />
                </button>
              </span>
            );
          })}
        </div>
      ))}
    </div>
  );
}
