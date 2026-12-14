"""服装完整态底图的生成入口（不打真机：只验参数守卫与委托关系）。"""


from app.services import character_reference as cr


def test_wardrobe_image_requires_outfit_text(tmp_path):
    """服装描述为空 ⇒ 直接 failed，不提交任务（不浪费一次图生图）。"""
    result = cr.generate_wardrobe_image(
        {}, character="腓特烈", key="", source_text="",
        template_id="tpl", url="http://127.0.0.1:8188", out_dir=tmp_path,
    )
    assert result.status == "failed"
    assert "服装描述为空" in result.error


def test_wardrobe_image_delegates_with_full_state_prompt(monkeypatch, tmp_path):
    """委托给 `generate_character_reference`：完整态 prompt + `<角色>_<键>` 文件名 + 服装哈希缓存键。"""
    captured: dict = {}

    def fake_generate(card, *, prompt, template_id, url, out_dir, force=False,
                      negative="", style_loras=None, timeout_s=0, poll_s=0, filename=""):
        captured.update({
            "name": card.get("name"), "state_hash": card.get("state_hash"),
            "prompt": prompt, "out_dir": str(out_dir), "filename": filename,
        })
        return cr.CharacterReferenceResult(name=card.get("name") or "", scene_key="",
                                           status="skipped")

    monkeypatch.setattr(cr, "generate_character_reference", fake_generate)
    cr.generate_wardrobe_image(
        {}, character="腓特烈", key="婚纱",
        source_text="白色婚纱，半褪到腰",
        template_id="tpl", url="http://x", out_dir=tmp_path,
    )

    assert captured["name"] == "腓特烈"
    assert "白色婚纱" in captured["prompt"] and "整齐" in captured["prompt"]
    assert "半褪" not in captured["prompt"], "破损/半褪不许进底图提示词"
    assert captured["filename"] == "腓特烈_婚纱.png"
    assert captured["out_dir"].endswith("wardrobe")
    assert len(captured["state_hash"]) == 16


def test_wardrobe_image_same_outfit_same_cache_key(monkeypatch, tmp_path):
    """同套衣服（不同剧情修饰）命中同一张图：缓存键相同。"""
    keys: list[str] = []

    def fake_generate(card, **kwargs):
        keys.append(str(card.get("state_hash")))
        return cr.CharacterReferenceResult(name="x", scene_key="", status="skipped")

    monkeypatch.setattr(cr, "generate_character_reference", fake_generate)
    for text in ("白色婚纱，项圈藏在头纱下", "白色婚纱，半褪到腰"):
        cr.generate_wardrobe_image(
            {}, character="腓特烈", key="婚纱", source_text=text,
            template_id="tpl", url="http://x", out_dir=tmp_path,
        )
    assert keys[0] == keys[1], "同套服装必须命中同一缓存键（只生成一次）"
