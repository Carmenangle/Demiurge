"""TRAE 显示名读错层级（2026-12-01 用户报障）。

## 用户原话

> 实际获取的模型名称和厂家应用的模型名称差距很大

## 根因

上游把显示名放在 **`display_config.display_name`**（嵌套两层），
而 `fetch_models` 读的是顶层 `item.get("display_name")` —— 永远取不到，
于是退回 `config_name`（`doubao-for-auto` 这种内部 id）。

实测修前后：

```
改前：doubao-for-auto / Doubao_1_6 / doubao_1_8 / glm-5.1
改后：Seed-Code       / Seed-Code   / Doubao-Seed-1.8 / GLM-5.1
      有显示名与 id 不同的：0/29 → 19/29
```

**教训：嵌套字段读错不会报错，只会静默退回默认值。**
"取不到"和"没有"看起来一样，只能靠打原始响应区分。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import trae_sender as ts  # noqa: E402

TRAE_SOURCE = Path(ts.__file__)


def test_读的是嵌套display_config():
    """🔴 源码必须读 `display_config.display_name`。"""
    text = TRAE_SOURCE.read_text(encoding="utf-8")
    assert 'display_config' in text
    assert 'display["display_name"]' in text or "display.get(\"display_name\")" in text


def test_兼容扁平形态():
    """有的版本直接给顶层 `display_name`，也要能读。"""
    text = TRAE_SOURCE.read_text(encoding="utf-8")
    assert 'item.get("display_name")' in text


def test_取不到时退回模型id():
    """不能因为缺名字就显示空白——那比 id 更糟。"""
    text = TRAE_SOURCE.read_text(encoding="utf-8")
    assert '"name": display_name or model_id' in text
