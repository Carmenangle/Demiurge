"""给已入池的 Qoder 账号补上模型目录（并修正 "bearer" 这种账号名）。

## 为什么需要它

用户实测登录成功后，界面显示"bearer · 0 个模型"：
- 账号名取了 `credential_kind`（凭据形态），不是账号名；
- `models` 恒为空（`_persist` 当时硬传 `[]`）。

代码已修（新登录会正确写入），但**已经存在的账号**不会自动变，
所以这里做一次性回填。判据精确到 channel + 空 models，不碰别的账号。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "freepool"))

STATE = Path(__file__).resolve().parent / "data" / "state.json"
MISLEADING_NAMES = {"bearer", "cookie", "session", "aksk", "apikey", ""}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if not STATE.is_file():
        print(f"没有 state.json：{STATE}")
        return 1

    # 模型目录从适配器取（单一属主，不在脚本里抄一份）。
    from adapters import qoder  # noqa: E402

    catalog = qoder.model_ids()
    data = json.loads(STATE.read_text(encoding="utf-8"))
    accounts = data.get("accounts") or []
    print(f"账号数：{len(accounts)}；Qoder 模型目录 {len(catalog)} 个")

    changed = 0
    for row in accounts:
        if row.get("channel") not in ("qoder", "qodercn"):
            continue
        before_name = row.get("name")
        before_models = len(row.get("models") or [])
        if str(before_name or "").strip().lower() in MISLEADING_NAMES:
            # 账号名回退成渠道显示名；有 user_name 就用它。
            meta = row.get("credential_meta") or {}
            real = str(meta.get("user_name") or "").strip()
            row["name"] = real or qoder.PRODUCTS[row["channel"]]["label"]
        if not row.get("models"):
            row["models"] = list(catalog)
        after_models = len(row.get("models") or [])
        if row.get("name") != before_name or after_models != before_models:
            changed += 1
            print(f"  {row.get('channel')}: name {before_name!r} -> {row['name']!r}, "
                  f"models {before_models} -> {after_models}")

    if not changed:
        print("没有需要回填的账号。")
        return 0

    shutil.copy2(STATE, STATE.with_name("state.backup-model-backfill.json"))
    tmp = STATE.with_suffix(".backfill.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)
    print(f"完成：{changed} 个账号已回填。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
