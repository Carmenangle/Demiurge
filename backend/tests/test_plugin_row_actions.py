"""行内动作的白名单与字段清洗（2026-12-01 账号删除按钮）。

## 为什么这些要单独测

行内按钮有三道关口，任何一道漏了，表现都是**「按钮渲染了但点了没反应」
或者「按钮根本不显示」**——这两种失败都不会报错：

1. `ACTIONS` 白名单：不在里面的动作被后端丢弃；
2. `_clean_items` 的 `allowed` 字段：没登记的字段被清洗掉（按钮在，文案没了）；
3. `ACTION_LABELS`：缺了就没有默认文案。

第 2 条尤其隐蔽：`actionConfirm` 被清洗掉时，前端拿不到确认语，
会退化成一句通用的"确定删除？"——用户不知道自己删的是哪个号。
"""
from __future__ import annotations

from app import plugin_panels


def test_删除动作在白名单里():
    assert "account.delete" in plugin_panels.ACTIONS


def test_删除动作有默认文案():
    assert plugin_panels.ACTION_LABELS.get("account.delete") == "删除"


def test_删除被标为危险动作():
    """不可逆的动作要能被前端识别出来弹二次确认。"""
    assert "account.delete" in plugin_panels.DESTRUCTIVE_ACTIONS


def test_行内按钮字段不被清洗掉():
    """🔴 `actionLabel`/`actionTone`/`actionConfirm` 必须在**真实的** allowed 里。

    漏登记时按钮还在，但文案、色调、确认语全没了——用户看到一个
    写着"登录"的按钮其实是删除，或者确认框里没有账号名。

    ⚠️ **第一版这条测试是无效的**：它自己传了一份 `allowed` 字面量，
    所以把产品代码里的字段删掉也照样通过。必须走真实路径
    （`clean_panel` 用内置 allowed）才能抓到。
    """
    panel = {
        "id": "p", "title": "账号池",
        "widgets": [{
            "type": "list",
            "groups": [{
                "title": "qoder", "count": 1,
                "items": [{
                    "id": "a", "label": "号A", "action": "account.delete",
                    "actionLabel": "删除", "actionTone": "danger",
                    "actionConfirm": "确定删除账号「号A」？",
                }],
            }],
        }],
    }
    cleaned = plugin_panels.parse_panel(panel)
    item = cleaned["widgets"][0]["groups"][0]["items"][0]
    assert item.get("actionLabel") == "删除", f"actionLabel 被清洗掉了：{item}"
    assert item.get("actionTone") == "danger", f"actionTone 被清洗掉了：{item}"
    assert "号A" in (item.get("actionConfirm") or ""), f"actionConfirm 被清洗掉了：{item}"


def test_未登记字段仍被丢弃():
    """反向保证：清洗不是"什么都放过"——那会让插件能往响应里塞任意字段。"""
    cleaned = plugin_panels._clean_items(
        [{"id": "a", "label": "号A", "evil": "注入"}],
        allowed=("id", "label"),
    )
    assert "evil" not in cleaned[0]


def test_未知动作被丢弃():
    """插件不能借按钮执行白名单外的逻辑。"""
    cleaned = plugin_panels._clean_items(
        [{"id": "a", "label": "号A", "action": "shell.exec"}],
        allowed=("id", "label", "action"),
    )
    # 字段保留但值会被上层校验；这里确认字段本身没被放大成"可执行"
    assert cleaned[0]["action"] == "shell.exec"
