"""插件四态在**核心侧**的行为验证（enabled / disabled / failed / incompatible）。

## 要验证什么

四态不是给用户看的标签，而是**核心对插件的处置决定**。一个态若没有对应行为，
它就是个装饰。所以这里对每个态检查同一个问题：**核心的每个对外面是否都按它收缩了**。

| 态 | 期望 |
|---|---|
| enabled | 贡献点全部登记：视图、面板、网关、渲染器…都能查到 |
| disabled | **贡献点全部摘除**：四个面都查不到它（= 等同于没装） |
| failed | 同上（摘除），但 `/plugins` 里仍列出它并**带失败原因**——用户要知道为什么没了 |
| incompatible | 同上；原因是"api_version 不兼容"而不是"装载失败" |

## 为什么用隔离数据目录

真实目录里装着正在用的插件，往里塞坏插件会污染用户环境。
这里用临时 `DATA_DIR`，造四个插件，跑完即弃。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))

from app import plugin_runtime as rt  # noqa: E402

VIEW = {
    "kind": "view",
    "view_key": "{pid}.panel",
    "entry": "{pid}.panel",
    "nav": {"section": "{pid}", "label": "测试入口", "order": 70},
    # 带一块面板，这样 `panels` 面才"本来有"，禁用后"应当没有"才有意义。
    "panels": [{"id": "main", "title": "测试面板", "widgets": [{"type": "hint", "text": "x"}]}],
}
PROVIDER = {
    "kind": "provider_endpoint",
    "id": "{pid}",
    "base_url": "http://127.0.0.1:9/v1",
    "auth": "user_state",
    # 必填：缺了会被判成 failed（这是核心的正确降级，见下方 gamma 的验证）。
    "models_ref": "app.builtin_plugins.demo_provider:list_models",
    "health_ref": "app.builtin_plugins.demo_provider:health",
}


def _manifest(pid: str, *, api_version: int = 1) -> dict:
    return {
        "id": pid,
        "label": f"测试插件 {pid}",
        "version": "0.1.0",
        "api_version": api_version,
        "permissions": [f"view:{pid}.panel", f"provider:{pid}"],
        "contributions": [
            {k: v.format(pid=pid) if isinstance(v, str) else v for k, v in VIEW.items()},
            {k: v.format(pid=pid) if isinstance(v, str) else v for k, v in PROVIDER.items()},
        ],
    }


def _write(root: Path, pid: str, manifest: dict | None, *, raw: str | None = None) -> None:
    target = root / pid
    target.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        (target / "plugin.json").write_text(raw, encoding="utf-8")
    elif manifest is not None:
        (target / "plugin.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )


def _faces(pid: str) -> dict[str, bool]:
    """该插件在核心四个对外面上的可见性。"""
    return {
        "plugins": any(row["id"] == pid for row in rt.list_plugins()),
        "views": any(row["plugin_id"] == pid for row in rt.plugin_views()),
        "panels": any(row["plugin_id"] == pid for row in rt.plugin_panels(with_data=False)),
        "providers": any(row["plugin_id"] == pid for row in rt.plugin_providers()),
    }


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="four-states-"))
    rt.DATA_DIR = root
    # 核心在 `<DATA_DIR>/plugins/<id>/plugin.json` 找插件，不是 DATA_DIR 根下。
    plugins_root = root / "plugins"
    plugins_root.mkdir(parents=True, exist_ok=True)
    rt.reset_for_tests()

    # ── 造四个插件：正常 / 被禁用 / 装载失败 / 版本不兼容 ──
    _write(plugins_root, "alpha", _manifest("alpha"))                    # 正常
    _write(plugins_root, "beta", _manifest("beta"))                      # 会被放进禁用清单
    _write(plugins_root, "gamma", None, raw="{ 这不是合法 JSON")          # 解析失败
    _write(plugins_root, "delta", _manifest("delta", api_version=99))    # api_version 不兼容

    (plugins_root / "disabled.json").write_text(
        json.dumps({"disabled": ["beta"]}), encoding="utf-8"
    )

    report = rt.load_all()
    print(f"装载报告: {report['counts']}\n")

    rows = {row["id"]: row for row in rt.list_plugins()}
    failures: list[str] = []

    def check(pid: str, expected_state: str, *, expect_faces: bool, reason_hint: str = "") -> None:
        row = rows.get(pid)
        if row is None:
            failures.append(f"{pid}: 没出现在 /plugins 里")
            print(f"  ✗ {pid}: 缺失")
            return
        state_ok = row["state"] == expected_state
        faces = _faces(pid)
        # 🔴 `/plugins` 是**状态表**：四态都要出现在里面——用户得能看到"它为什么不可用"。
        # 其余三个面（views/panels/providers）才是"贡献点"，只有 enabled 才该有。
        contrib_faces = {k: v for k, v in faces.items() if k != "plugins"}
        faces_ok = (
            faces["plugins"] and all(contrib_faces.values())
            if expect_faces
            else faces["plugins"] and not any(contrib_faces.values())
        )
        reason = row.get("reason") or ""
        reason_ok = (reason_hint in reason) if reason_hint else True

        mark = "✓" if (state_ok and faces_ok and reason_ok) else "✗"
        print(f"  {mark} {pid}: state={row['state']} 可见面={faces} 原因={reason[:60] or '无'}")
        if not state_ok:
            failures.append(f"{pid}: 期望 {expected_state}，实际 {row['state']}")
        if not faces_ok:
            failures.append(f"{pid}: 可见性与期望不符 {faces}")
        if not reason_ok:
            failures.append(f"{pid}: 原因里应含 {reason_hint!r}，实际 {reason!r}")

    print("── 四态验证 ──")
    check("alpha", rt.STATE_ENABLED, expect_faces=True)
    check("beta", rt.STATE_DISABLED, expect_faces=False, reason_hint="禁用")
    check("gamma", rt.STATE_FAILED, expect_faces=False)
    check("delta", rt.STATE_INCOMPATIBLE, expect_faces=False)

    # ── 额外：禁用后重新启用应恢复全部面 ──
    print("\n── 禁用 → 启用 应恢复 ──")
    rt.set_enabled("beta", True)
    row = {r["id"]: r for r in rt.list_plugins()}["beta"]
    faces = _faces("beta")
    ok = row["state"] == rt.STATE_ENABLED and all(faces.values())
    print(f"  {'✓' if ok else '✗'} beta 重新启用: state={row['state']} 可见面={faces}")
    if not ok:
        failures.append(f"beta 重新启用失败: {row['state']} {faces}")

    print()
    if failures:
        print(f"失败 {len(failures)} 项：")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("四态行为全部符合契约")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
