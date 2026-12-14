import { describe, expect, it } from "vitest";
import {
  activeSessionBuilds, enqueueBuildMessage, nextBuildMessage, removeBuildMessage,
  shouldQueueBuild, type QueuedBuildMessage,
} from "./buildMessageQueue";
import type { WorkflowBuildActivity } from "./workflowBuildActivity";

function activity(
  id: string, status: WorkflowBuildActivity["status"], sessionId = "s1",
): WorkflowBuildActivity {
  return {
    id, sessionId, mode: "workflow", need: id, status,
    createdAt: 1, updatedAt: 2,
  };
}

function queued(id: string, sessionId = "s1"): QueuedBuildMessage {
  return {
    id, sessionId, need: id, advisor: false, direct: true, incremental: false,
    createdAt: 1,
  };
}

describe("AI build message queue", () => {
  it("只有 running/queued 算当前会话的 active，终态与其他会话都不算", () => {
    const activities = [
      activity("run", "running"),
      activity("wait", "queued"),
      activity("done", "done"),
      activity("fail", "error"),
      activity("stop", "cancelled"),
      activity("other", "running", "s2"),
    ];

    expect(activeSessionBuilds(activities, "s1").map((item) => item.id)).toEqual(["run", "wait"]);
  });

  it("当前会话仍在跑或正在提交时，新消息必须进排队而不是直接发送", () => {
    expect(shouldQueueBuild([activity("run", "running")], "s1", false)).toBe(true);
    expect(shouldQueueBuild([activity("wait", "queued")], "s1", false)).toBe(true);
    expect(shouldQueueBuild([activity("done", "done")], "s1", false)).toBe(false);
    expect(shouldQueueBuild([], "s1", true)).toBe(true);
  });

  it("排队保持 FIFO，下一条只取当前会话最前面的一条", () => {
    const queue = [queued("a"), queued("b"), queued("other", "s2"), queued("c")];
    const picked = nextBuildMessage(queue, "s1");

    expect(picked?.item.id).toBe("a");
    expect(picked?.rest.map((item) => item.id)).toEqual(["b", "other", "c"]);
    expect(nextBuildMessage([queued("other", "s2")], "s1")).toBeNull();
  });

  it("入队与移除都不改其他消息顺序", () => {
    const queue = enqueueBuildMessage([queued("a")], queued("b"));
    expect(queue.map((item) => item.id)).toEqual(["a", "b"]);
    expect(removeBuildMessage(queue, "a").map((item) => item.id)).toEqual(["b"]);
  });
});
