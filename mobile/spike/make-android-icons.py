"""从原插图生成 Android 全套启动图标。

为什么存在：手机端长期没有 `android:icon`（清单里一个都没写、res 下也没有 mipmap），
装到桌面上显示的是系统默认安卓机器人头。用户 2026-12-06 要求「封面头像和电脑端一样」。

真源只有一个：`assets/app-icon-source.png`（1024×1024 原插图），**整张直接用，不做任何裁切**。

⚠ 历史（别再照抄电脑端）：第一版为了「和电脑端一样」反解了 `desktop/.../app.ico` 的裁切矩形
（736/1024 中心放大，误差 7.68/255），照做之后手机上看起来明显被放大。
实测「ico vs 整张原图」MAE 56.16、`vs 该裁切 7.68` ⇒ **电脑端那个 ico 本身就是裁过的**。
用户 2026-12-06 定案：图标用整张原图。要改这个决定先确认电脑端 ico 是否重出。

产出（`mobile/spike/android-spike/app/src/main/res/`）：
  mipmap-{m,h,xh,xxh,xxxh}dpi/ic_launcher.png            48/72/96/144/192  （API 24–25 用）
  mipmap-{m,h,xh,xxh,xxxh}dpi/ic_launcher_round.png      同上，圆形裁切（`android:roundIcon`）
  mipmap-{m,h,xh,xxh,xxxh}dpi/ic_launcher_foreground.png 108/162/216/324/432（自适应图标前景层）
  values/colors.xml                                      ic_launcher_background = 画面四角主色
  values/strings.xml                                     app_name = Demiurge
  mipmap-anydpi-v26/ic_launcher{,_round}.xml             自适应图标（API 26+）

前景层**满幅**（108dp 铺满）：Android 自适应图标的遮罩会裁掉四角，这正是「照片型图标」该有的样子。
缩到安全区（72/108）会在圆/圆角方形下露出一整圈背景色，看着像贴了张带边框的贴纸
（2026-12-06 三遮罩预览实测确认）。背景层只作极端缩放时的兜底，取四角平均色。

用法：backend/.venv/Scripts/python.exe mobile/spike/make-android-icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "assets" / "app-icon-source.png"
RES = ROOT / "mobile" / "spike" / "android-spike" / "app" / "src" / "main" / "res"

#: dp 密度 → 缩放倍数（1x = mdpi）
DENSITIES = {
    "mdpi": 1.0,
    "hdpi": 1.5,
    "xhdpi": 2.0,
    "xxhdpi": 3.0,
    "xxxhdpi": 4.0,
}
LEGACY_DP = 48
FOREGROUND_DP = 108
#: 前景层画面占比。**必须满幅（1.0）**——见模块 docstring 末尾的说明。
FOREGROUND_ART_RATIO = 1.0


def edge_color(art: Image.Image) -> str:
    """取画面**四个角**的平均色，作自适应图标的背景层（兜底用）。

    不用整圈边框：这幅插图的边框里混着亮发丝与金色高光，整圈平均是中间灰
    （实测 #635C55），遮罩切角时若露出来会显脏。四角是同一片暗背景。
    """
    w, h = art.size
    band = max(1, min(w, h) // 12)
    total = [0, 0, 0]
    count = 0
    for ox in (0, w - band):
        for oy in (0, h - band):
            for x in range(ox, ox + band, 2):
                for y in range(oy, oy + band, 2):
                    r, g, b = art.getpixel((x, y))
                    total[0] += r
                    total[1] += g
                    total[2] += b
                    count += 1
    r, g, b = (c // count for c in total)
    return f"#{r:02X}{g:02X}{b:02X}"


def square(art: Image.Image) -> Image.Image:
    """保成正方：非正方形时按**短边居中裁**，绝不拉伸变形。"""
    w, h = art.size
    if w == h:
        return art
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    print(f"  非正方形 {w}x{h} ⇒ 居中裁成 {side}x{side}")
    return art.crop((left, top, left + side, top + side))


def main() -> int:
    if not SRC.is_file():
        print(f"缺源图 {SRC}")
        return 1
    src = Image.open(SRC).convert("RGB")
    print(f"源图 {SRC.name} = {src.size[0]}x{src.size[1]}（整张使用，不裁切）")
    art = square(src)
    bg = edge_color(art)
    print(f"  背景层主色 = {bg}")

    for density, scale in DENSITIES.items():
        out = RES / f"mipmap-{density}"
        out.mkdir(parents=True, exist_ok=True)

        legacy_px = round(LEGACY_DP * scale)
        art.resize((legacy_px, legacy_px), Image.LANCZOS).save(out / "ic_launcher.png")

        # 圆形版：满幅画面直接圆裁，圆外透明
        canvas = art.resize((legacy_px, legacy_px), Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", (legacy_px * 4, legacy_px * 4), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, legacy_px * 4 - 1, legacy_px * 4 - 1), fill=255)
        canvas.putalpha(mask.resize((legacy_px, legacy_px), Image.LANCZOS))
        canvas.save(out / "ic_launcher_round.png")

        # 自适应前景层：108dp 画布、画面满幅（遮罩自己裁四角）
        fg_px = round(FOREGROUND_DP * scale)
        art_px = round(fg_px * FOREGROUND_ART_RATIO)
        fg = Image.new("RGBA", (fg_px, fg_px), (0, 0, 0, 0))
        fg.paste(art.resize((art_px, art_px), Image.LANCZOS),
                 ((fg_px - art_px) // 2, (fg_px - art_px) // 2))
        fg.save(out / "ic_launcher_foreground.png")

        print(f"  {density:8s} legacy={legacy_px}px  foreground={fg_px}px（画面 {art_px}px）")

    values = RES / "values"
    values.mkdir(parents=True, exist_ok=True)
    (values / "colors.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<resources>\n"
        f'    <color name="ic_launcher_background">{bg}</color>\n'
        "</resources>\n",
        encoding="utf-8",
    )
    (values / "strings.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<resources>\n"
        '    <string name="app_name">Demiurge</string>\n'
        "</resources>\n",
        encoding="utf-8",
    )

    anydpi = RES / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    for name in ("ic_launcher", "ic_launcher_round"):
        (anydpi / f"{name}.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '    <background android:drawable="@color/ic_launcher_background" />\n'
            '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
            "</adaptive-icon>\n",
            encoding="utf-8",
        )
    print("  values/ + mipmap-anydpi-v26/ 已写")
    print("完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
