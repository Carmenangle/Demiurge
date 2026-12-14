// safeGitUrl（2026-11-18 审计 P1-5）：前端渲染前复检——https + 白名单主机才允许成链接，
// 不合格一律空串（调用方降级纯文本）。白名单镜像后端 node_update.GIT_HOSTS。
import { describe, expect, it } from "vitest";
import { safeGitUrl } from "./nodeRepoSearch";

describe("safeGitUrl", () => {
  it("https 白名单主机放行（归一 www 与尾斜杠）", () => {
    expect(safeGitUrl("https://github.com/acme/repo")).toBe("https://github.com/acme/repo");
    expect(safeGitUrl("https://www.github.com/acme/repo/")).toBe("https://github.com/acme/repo");
    expect(safeGitUrl("https://gitlab.com/a/b/c")).toBe("https://gitlab.com/a/b/c");
    expect(safeGitUrl("https://bitbucket.org/a/b")).toBe("https://bitbucket.org/a/b");
  });

  it("非 https / 凭据 / 端口 / 非白名单主机 / 畸形一律拒绝", () => {
    expect(safeGitUrl("javascript:alert(1)")).toBe("");
    expect(safeGitUrl("data:text/html,x")).toBe("");
    expect(safeGitUrl("http://github.com/acme/repo")).toBe("");
    expect(safeGitUrl("https://user:pass@github.com/a/b")).toBe("");
    expect(safeGitUrl("https://github.com:8443/a/b")).toBe("");
    expect(safeGitUrl("https://github.com.evil.com/a/b")).toBe("");
    expect(safeGitUrl("https://example.com/a/b")).toBe("");
    expect(safeGitUrl("")).toBe("");
    expect(safeGitUrl("not a url")).toBe("");
  });
});
