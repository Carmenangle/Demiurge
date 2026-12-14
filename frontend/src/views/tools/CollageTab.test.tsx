import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CollageTab } from "./CollageTab";

// 只验证空态骨架与关键开关都在：拼接本身由后端 compose + collageOrder 的单测覆盖，
// 这里用静态渲染（项目既有约定）不需要 DOM。
describe("CollageTab", () => {
  it("renders the empty state with direction and background controls", () => {
    const html = renderToStaticMarkup(<CollageTab onBack={() => {}} />);
    expect(html).toContain("拼图");
    expect(html).toContain("横向");
    expect(html).toContain("竖向");
    expect(html).toContain("透明底");
    expect(html).toContain("至少选两张图片");
  });
});
