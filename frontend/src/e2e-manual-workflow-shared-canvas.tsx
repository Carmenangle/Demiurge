import { useState } from "react";
import { createRoot } from "react-dom/client";
import { WorkflowCard } from "./components/WorkflowCard";
import type { ChatMessage } from "./types/chat";
import "./styles.css";

const COMFY = "http://127.0.0.1:8188";
const graph = {
  last_node_id: 3,
  last_link_id: 2,
  nodes: [
    { id: 1, type: "ResolutionPreset", pos: [0, 0], size: [320, 270], flags: {}, order: 0, mode: 0, properties: {} },
    {
      id: 2, type: "Power Lora Loader (rgthree)", pos: [420, 0], size: [360, 300], flags: {}, order: 1, mode: 0,
      properties: {}, widgets_values: [{ lora: "__e2e_nonexistent__.safetensors", strength: 1, clipStrength: 1, on: true }],
    },
    {
      id: 3, type: "EmptyLatentImage", pos: [840, 0], size: [280, 120], flags: {}, order: 2, mode: 0,
      inputs: [
        { name: "width", type: "INT", link: 1 },
        { name: "height", type: "INT", link: 2 },
        { name: "batch_size", type: "INT", link: null, widget: { name: "batch_size" } },
      ],
      outputs: [], properties: {}, widgets_values: [512, 512, 1],
    },
  ],
  links: [
    [1, 1, 0, 3, 0, "INT"],
    [2, 1, 1, 3, 1, "INT"],
  ],
  groups: [],
  config: {},
  extra: {},
  version: 0.4,
};

function Harness() {
  const [done, setDone] = useState(false);
  const [draft, setDraft] = useState<unknown>(null);
  const [captured, setCaptured] = useState<unknown>(null);
  const [notices, setNotices] = useState<string[]>([]);
  const msg = {
    id: "shared-canvas-e2e", role: "assistant", text: "",
    workflow: { templateId: "shared-canvas-e2e", templateName: "单画布验证", draftGraph: draft, capturedGraph: captured, done },
  } as ChatMessage;
  return (
    <div style={{ width: 920, padding: 16 }}>
      <WorkflowCard
        msg={msg}
        comfyUrl={COMFY}
        chatModel={{ baseUrl: "", apiKey: "", modelName: "" }}
        onDraft={(value) => { setDraft(value); (window as any).__sharedDraft = value; }}
        onDone={(nextDraft, nextGraph) => {
          setDone(true);
          setDraft(nextDraft);
          setCaptured(nextGraph);
          (window as any).__sharedCapture = { draft: nextDraft, graph: nextGraph };
        }}
        onReopen={() => setDone(false)}
        onRun={() => {}}
        onNotify={(text) => setNotices((items) => [...items, text])}
        onOrchestrate={() => {}}
      />
      <pre data-testid="notices">{notices.join("\n")}</pre>
    </div>
  );
}

createRoot(document.getElementById("root") as HTMLElement).render(<Harness />);
