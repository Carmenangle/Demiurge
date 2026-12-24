"""签到回执语义的唯一判定（2026-12-17 修）。

## 为什么单独成模块

「今天已签到」必须**整句锚定**，不能用子串。

上游的真实失败报文里经常带「已签到」三个字：

    今日已签到记录写入失败
    账号已被限制，今日已签到次数异常
    当前账号已签出，请重新登录
    领取名额已签满
    今日已签到记录写入失败，请稍后再试

早先 `"已签" in message` / `"已经" in message` 这类子串匹配会把它们
翻成 `already`（`ok=True`，归入「跳过」）—— 面板上就成了「今日已签到」，
于是当天不会再重试，用户看到的却是没领到。

这里只认**整句就是已签到**的几种固定措辞；带任何失败词的报文一律不算。
`checkin.py` / `quota.py` / `trae_sender.py` 都从这里取判据，避免各写一套。
"""
from __future__ import annotations

import re
from typing import Any

#: 等价于「今日已领/已签到」的整句（比较前统一小写、去首尾空白与句末标点）。
ALREADY_CHECKIN_EXACT: frozenset[str] = frozenset({
    "已签到",
    "今日已签到",
    "今天已签到",
    "已经签到",
    "已经签到过",
    "今日已签",
    "今天已签",
    "您今天已签到",
    "您今日已签到",
    "您今天已经签到",
    "您今日已经签到",
    "已领取",
    "今日已领取",
    "今天已领取",
    "今日已领",
    "今天已领",
    "已领",
    "已经领取",
    "已领取过",
    "今日已领取过",
    "今天已领取过",
    "already checked in",
    "already checked-in",
    "already claimed",
    "already checked in today",
    "you have already checked in",
})

#: 出现任一即说明这是一条失败/受限报文，不是「已签到」。
CHECKIN_FAILURE_MARKERS: tuple[str, ...] = (
    "失败",
    "异常",
    "限制",
    "签出",
    "名额已签满",
    "重新登录",
    "过期",
    "拒绝",
    "错误",
    "未成功",
    "未到账",
    "稍后再试",
    "error",
    "fail",
    "refused",
    "denied",
    "invalid",
    "expired",
)

_ALREADY_CHECKIN_PATTERN = re.compile(
    r"^(?:今日|今天)?(?:已签到|已领取|已签|已领)[。.!！]?$"
)


def has_checkin_failure_marker(message: Any) -> bool:
    """报文里是否出现失败/受限词（大小写不敏感）。"""
    text = str(message or "").strip().lower()
    if not text:
        return False
    return any(marker in text for marker in CHECKIN_FAILURE_MARKERS)


def is_already_checkin_message(message: Any) -> bool:
    """这条上游报文是否表示「今天已经签到/领取过了」。

    带失败词 → 恒 False；否则只认整句锚定的固定措辞。
    """
    raw = str(message or "").strip()
    if not raw:
        return False
    lowered = raw.lower()
    if has_checkin_failure_marker(lowered):
        return False
    compact = lowered.rstrip("。.!！ ")
    if compact in ALREADY_CHECKIN_EXACT:
        return True
    return bool(_ALREADY_CHECKIN_PATTERN.match(compact))


__all__ = [
    "ALREADY_CHECKIN_EXACT",
    "CHECKIN_FAILURE_MARKERS",
    "has_checkin_failure_marker",
    "is_already_checkin_message",
]
