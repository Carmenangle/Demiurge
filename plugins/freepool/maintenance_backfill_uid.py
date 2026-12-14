"""给已入池的 Qoder 账号补 uid（加密推理签名必需）。"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "freepool"))

STATE = Path(__file__).resolve().parent / "data" / "state.json"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    from adapters import qoder

    data = json.loads(STATE.read_text(encoding="utf-8"))
    accounts = data.get("accounts") or []
    changed = 0
    for row in accounts:
        channel = row.get("channel")
        if channel not in ("qoder", "qodercn"):
            continue
        meta = row.get("credential_meta") or {}
        if str(meta.get("uid") or ""):
            print(f"  {channel}: 已有 uid，跳过")
            continue
        token = str(meta.get("access_token") or row.get("api_key") or "")
        if not token:
            print(f"  {channel}: 没有 token，跳过")
            continue
        info = qoder.fetch_userinfo(qoder.PRODUCTS[channel], token)
        if not info.get("uid"):
            print(f"  {channel}: userinfo 没返回 uid")
            continue
        meta["uid"] = info["uid"]
        if info.get("organization_id"):
            meta["organization_id"] = info["organization_id"]
        if info.get("user_name"):
            meta["user_name"] = info["user_name"]
            row["name"] = info["user_name"]
        row["credential_meta"] = meta
        changed += 1
        print(f"  {channel}: uid={info['uid']}  name={info.get('user_name')!r}  "
              f"org={info.get('organization_id')!r}")

    if not changed:
        print("没有需要补的账号。")
        return 0
    shutil.copy2(STATE, STATE.with_name("state.backup-uid.json"))
    tmp = STATE.with_suffix(".uid.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)
    print(f"完成：{changed} 个账号已补 uid。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
