"""精确清理 FreePool 号池里的测试凭据账号（P0-4）。

## 为什么不能直接删文件 / 整份重写

`state.json` 里除了 9 个 `SECRET_*` 测试条目，还有：
- `gw_key`（Demiurge 调网关用的密钥，删了所有对话模型配置当场失效）；
- 用户自己真实登录得到的账号（如果有）。

所以这里只做一件事：**按 `api_key` 含 `SECRET_` 这个可判定特征删条目**，
其余原样保留。删除前打印每一项将被删/保留的判定依据，删完再读回校验。

## 判据为什么是 `SECRET_`

交接文档 §1.2 记录这些条目的 key 形如 `sid=SECRET_A1; uid=1001`、
`sk-SECRET_I0_abcdefgh`——即**值里带 `SECRET_` 前缀的测试数据**。
用"值里含 SECRET_"而不是"等于某个固定串"，是因为它们各不相同且有 9 条。

这不是通用规则：真实凭据（cookie/token）几乎不可能含 `SECRET_` 这种字样，
且我们先备份、删完人工核对数量。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

#: 状态文件位置。**源码目录里的 `data/` 是空壳**——真正的运行数据在宿主的
#: `DATA_DIR/plugins/freepool/data/state.json`（安装插件时 `data/` 会被保留并搬过去）。
#:
#: 所以这里默认指向**运行副本的绝对路径**，同时允许命令行覆盖：
#:     python maintenance_cleanup_secret_accounts.py [state.json 路径]
#: 写错路径不会误删：文件不存在就直接报错退出。
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_STATE = _REPO_ROOT / "backend" / "data" / "plugins" / "freepool" / "data" / "state.json"
STATE = Path(sys.argv[1]) if len(sys.argv) > 1 else _DEFAULT_STATE
MARK = "SECRET_"


def main() -> int:
    if not STATE.is_file():
        print(f"没有 state.json：{STATE}")
        print("用法：python maintenance_cleanup_secret_accounts.py [state.json 路径]")
        return 1
    backup = STATE.with_name("state.backup-freepool-cleanup.json")
    if not backup.exists():
        shutil.copy2(STATE, backup)
        print(f"已备份到 {backup.name}")

    data = json.loads(STATE.read_text(encoding="utf-8"))
    accounts = data.get("accounts") or []
    print(f"清理前：{len(accounts)} 个账号，gw_key {'存在' if data.get('gw_key') else '缺失'}")

    keep: list[dict] = []
    drop: list[dict] = []
    for row in accounts:
        key = str(row.get("api_key") or "")
        if MARK in key:
            drop.append(row)
        else:
            keep.append(row)

    print(f"\n将删除 {len(drop)} 个测试凭据账号：")
    for row in drop:
        print(f"  - {row.get('channel'):<18} name={row.get('name')!r} id={row.get('id')}")
    print(f"\n保留 {len(keep)} 个账号：")
    for row in keep:
        print(f"  - {row.get('channel'):<18} name={row.get('name')!r} id={row.get('id')}")

    if not drop:
        print("\n没有需要删除的条目。")
        return 0

    data["accounts"] = keep
    # 先写临时文件再原子替换：写到一半崩掉会留下一个空/半截 state.json，
    # 那等于把用户的 gw_key 和真账号一起弄丢。
    tmp = STATE.with_suffix(".cleanup.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)

    # 读回校验：数量对、gw_key 没丢、没有残留 SECRET_。
    again = json.loads(STATE.read_text(encoding="utf-8"))
    restored = again.get("accounts") or []
    assert len(restored) == len(keep), f"数量不符：{len(restored)} != {len(keep)}"
    assert again.get("gw_key") == data.get("gw_key"), "gw_key 被改动了"
    leaked = [r for r in restored if MARK in str(r.get("api_key") or "")]
    assert not leaked, f"仍有测试凭据残留：{leaked}"
    print(f"\n完成：{len(drop)} 个已删除，{len(restored)} 个保留，gw_key 未变。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
