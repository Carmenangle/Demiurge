"""把 .credentials.yaml 里的 TRAE 账号导入 FreePool 号池。

## 为什么从这里读

用户的账号池（xdpool / channel-pack）实际把凭据存在
`<DSH_HOME>/.credentials.yaml` 的 `refs` 段，
`channel-pack/state.json` 只有元数据 + `credentialRef` 指针。

TRAE 账号有 `machine_id` / `device_id` / `uid` —— 这三个都参与请求头构造，
缺一个上游就会把它当成"非官方客户端"。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import yaml

STATE = Path(__file__).resolve().parent / "data" / "state.json"


def dsh_home() -> Path:
    import os

    override = os.environ.get("DSH_HOME", "").strip()
    return Path(override) if override else Path.home() / ".dsh"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    cred_path = dsh_home() / ".credentials.yaml"
    if not cred_path.is_file():
        print(f"没有凭据文件：{cred_path}")
        return 1
    refs = (yaml.safe_load(cred_path.read_text(encoding="utf-8")) or {}).get("refs") or {}
    trae = {k: v for k, v in refs.items() if "TRAE" in str(k)}
    print(f"找到 {len(trae)} 个 TRAE 账号")
    if not trae:
        return 1

    data = json.loads(STATE.read_text(encoding="utf-8"))
    accounts = data.get("accounts") or []
    existing = {a.get("name") for a in accounts if a.get("channel") == "trae"}
    added = 0
    for ref, raw in trae.items():
        try:
            cred = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            print(f"  {ref}: 不是 JSON，跳过")
            continue
        if not isinstance(cred, dict) or not cred.get("access_token"):
            print(f"  {ref}: 缺 access_token，跳过")
            continue
        name = str(cred.get("phone") or cred.get("nickname") or ref)
        if name in existing:
            print(f"  {name}: 已在池中，跳过")
            continue
        accounts.append({
            "id": f"trae-{ref.split('_')[-1].lower()[:8]}",
            "channel": "trae",
            "name": name,
            "base_url": "",
            "api_key": cred["access_token"],
            "models": [],
            "discovered": [],
            "credential_kind": "bearer",
            "credential_meta": {
                "access_token": cred["access_token"],
                "refresh_token": str(cred.get("refresh_token") or ""),
                "uid": str(cred.get("uid") or ""),
                "machine_id": str(cred.get("machine_id") or ""),
                "device_id": str(cred.get("device_id") or ""),
                "enterprise_id": str(cred.get("enterprise_id") or ""),
                "expires_at": str(cred.get("expires_at") or ""),
                "user_name": str(cred.get("nickname") or name),
            },
            "priority": 100,
            "enabled": True,
            "blocked": False,
            "fail_count": 0,
        })
        added += 1
        print(f"  + {name}  uid={cred.get('uid')}  machine_id={'有' if cred.get('machine_id') else '无'}")

    if not added:
        print("没有新增账号。")
        return 0
    shutil.copy2(STATE, STATE.with_name("state.backup-before-trae.json"))
    data["accounts"] = accounts
    tmp = STATE.with_suffix(".trae.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)
    print(f"完成：新增 {added} 个 TRAE 账号。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
