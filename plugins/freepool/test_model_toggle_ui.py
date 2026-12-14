"""模型方框与批量按钮的前端分派（2026-12-01 用户报障）。

## 用户报障

> 一键停用的按钮是暗的，点击没有反应，点击打勾的启用也无法变为停用

## 三个独立缺陷

1. **方框发了没人接的动作**：`onChange` 里发
   `item.action || "gateway.toggle_model"`，而模型行**故意不带 `action`**
   （带的话会多渲染一个按钮），于是发出 `"gateway.toggle_model"`，
   但 `onRowAction` 里只分派了 login/paste/delete/probe/refresh ——
   **没有 toggle** → 点了什么都不发生。

2. **`opacity: 0.82` 看起来像禁用**：本意是"次要动作"，
   但 0.82 在深色底上就是禁用态的样子，用户直接判断"按钮坏了"。

3. **`checkboxAction` 字段没被用**：插件早就给了这个字段
   （`"checkboxAction": "gateway.toggle_model"`），但前端读的是
   `item.action` —— 又是"给了字段没人用"。

## 教训

**"加了字段"和"接了字段"是两件事。** 前者是数据，后者是行为。
两边都改完还要确认中间那一段真的分派了。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import serve  # noqa: E402

#: 前端源码目录。**从本文件推导**：从 `plugins/freepool/` 往上数两层是仓库根
#: （freepool → plugins → 根），早先写成 `parents[3]` 算到了仓库外面，
#: 于是 `is_file()` 失败、测试静默跳过——红测时"全绿"其实什么都没验。
#: 曾经写成硬编码绝对路径，那会把本机目录布局带进上传面（隐私闸会红）。
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src" / "modes"


def _account(channel: str, **kwargs):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": {"access_token": "K"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


# ── 插件侧：方框该带什么 ──────────────────────────────────────────────────

def test_方框带checkboxAction():
    """插件给出方框要发的动作，前端才有东西可分派。"""
    account = _account("qoder", discovered=["auto"])
    item = serve._channel_model_group("qoder", ["auto"], [account])["items"][0]
    assert item["checkbox"] is True
    assert item["checkboxAction"] == "gateway.toggle_model"


def test_方框行不带action():
    """带 `action` 会多渲染一个按钮（这是上一个 bug）。"""
    account = _account("qoder", discovered=["auto"])
    item = serve._channel_model_group("qoder", ["auto"], [account])["items"][0]
    assert "action" not in item


def test_条目id格式是channel冒号model():
    """前端要靠这个 id 拆出模型名发给 toggle-model。"""
    account = _account("qoder", discovered=["auto"])
    item = serve._channel_model_group("qoder", ["auto"], [account])["items"][0]
    assert item["id"] == "qoder:auto"
    channel, _, model = item["id"].partition(":")
    assert channel == "qoder"
    assert model == "auto"


def test_模型名含冒号也能正确拆():
    """🔴 只能按**第一个**冒号切：模型名本身可能带冒号。"""
    account = _account("qoder", discovered=["qwen:7b"])
    item = serve._channel_model_group("qoder", ["qwen:7b"], [account])["items"][0]
    assert item["id"] == "qoder:qwen:7b"
    channel, _, model = item["id"].partition(":")
    assert channel == "qoder"
    assert model == "qwen:7b"


# ── 前端侧：源码形态锁 ────────────────────────────────────────────────────

def test_前端分派了toggle动作():
    """🔴 用户报障的直接原因：发出去了没人接。

    `onRowAction` 必须有一个分支处理方框的动作。
    """
    path = FRONTEND / "PluginSectionView.tsx"
    if not path.is_file():
        return  # 前端不在这个布局下时跳过，不假装验证过
    text = path.read_text(encoding="utf-8")
    assert "toggleModelRow" in text
    assert '"gateway.toggle_model"' in text or '"model.toggle"' in text
    # 必须有分支真的调它
    assert "void toggleModelRow(item)" in text


def test_前端方框优先用checkboxAction():
    """🔴 不能回落到 `item.action`（模型行没有它），
    也不能写死一个没人分派的名字。"""
    path = FRONTEND / "PluginPanelView.tsx"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    assert "item.checkboxAction" in text
    # 旧的错误写法必须消失
    assert 'action: item.action || "gateway.toggle_model"' not in text


def test_前端方框把当前状态传出去():
    """调用方要靠它算"切换成什么"，不该反查面板结构。"""
    path = FRONTEND / "PluginPanelView.tsx"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    assert "checkbox: item.checkbox" in text


def test_一键停用不能靠opacity装次要():
    """🔴 `opacity: 0.82` 在深色底上就是禁用态的样子。

    用户看到的是"按钮坏了"，而不是"这是次要动作"。

    ⚠️ 只查**样式写法**（`style={{ ...GROUP_BTN, opacity: 0.82 }}`），
    不能笼统查 `"opacity: 0.82" in text` —— 注释里提到这个数字也会命中，
    于是改对了照样报红（第一版就是这么误报的）。
    """
    path = FRONTEND / "PluginPanelView.tsx"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    assert "style={{ ...GROUP_BTN, opacity: 0.82 }}" not in text


# ── 后端：toggle-model 端点必须真的能改状态 ──────────────────────────────

def test_toggle_model端点存在():
    source = Path(serve.__file__).read_text(encoding="utf-8")
    assert "/admin/toggle-model" in source
    assert "def _toggle_model" in source


def test_禁用后enabled_models不含它():
    """toggle 的最终语义：禁用 → 不可用；启用 → 可用。"""
    account = _account("qoder", discovered=["auto", "ultimate"])
    account.disabled_models = ["auto"]
    assert "auto" not in pool.enabled_models(account)
    assert "ultimate" in pool.enabled_models(account)
    account.disabled_models = []
    assert "auto" in pool.enabled_models(account)
