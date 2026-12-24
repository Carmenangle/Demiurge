"""删除凭据为空的坏账号（互通导入手工修复用）。"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

STATE = Path(__file__).resolve().parent / "data" / "state.json"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    data = json.loads(STATE.read_text(encoding="utf-8"))
    accounts = data.get("accounts") or []
    keep, drop = [], []
    for row in accounts:
        meta = row.get("credential_meta") or {}
        # 坏数据判据：凭据快照为空 **且** 没有真模型（Qoder 那种有 17 个模型的要留）
        if not meta and not (row.get("models") or []):
            drop.append(row)
        else:
            keep.append(row)
    for row in drop:
        print(f"  删除 {row['channel']:<12} {row['name'][:28]}")
    if not drop:
        print("没有需要删除的账号。")
        return 0
    shutil.copy2(STATE, STATE.with_name("state.backup-bad-accounts.json"))
    data["accounts"] = keep
    tmp = STATE.with_suffix(".fix.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)
    print(f"完成：删除 {len(drop)} 个，剩 {len(keep)} 个。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
