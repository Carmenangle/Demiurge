"""技能斜杠调用解析/匹配回归（2026-11-17）。

合同：
- `/token + rest` 确定性解析；路径样文本（/foo/bar、D:/x、http://…）不构成调用；
- 匹配固化技能文档（带 skill 头）+ 已启用技能扩展（含纯提示词），精确优先、唯一前缀退路；
- 未命中 / 歧义 → None（fail-safe 放行原文，绝不吞掉）；
- 标记 slim（不含正文），正文由 load_body 按 source+name 现读。
"""
from __future__ import annotations

import pytest

from app.services import agent_knowledge, skill_invocation, skills_store


@pytest.fixture
def fake_library(monkeypatch):
    """两份固化技能文档 + 一份普通知识；两份启用扩展（契约+纯提示词）+ 一份禁用。"""
    docs = [
        {"name": "固化02-小说转合集卡规范", "skill": "curing-02-novel-to-collection",
         "whenToUse": "小说转卡", "tools": ["novel.survey", "file.read_text"]},
        {"name": "固化03-ST迁移规范", "skill": "curing-03-st-migration",
         "whenToUse": "迁移", "tools": ["character.import_source"]},
        {"name": "普通知识", "size": 10},  # 无 skill 头 → 不可调用
    ]
    skills = [
        {"id": "ext-web", "name": "联网调研", "enabled": True,
         "prompt_fragment": "调研流程正文", "whenToUse": "查资料",
         "tools": ["web.search_materials"]},
        {"id": "ext-pure", "name": "口癖", "enabled": True,
         "prompt_fragment": "说话带喵", "tools": []},  # 纯提示词，无契约
        {"id": "ext-off", "name": "禁用技能", "enabled": False,
         "prompt_fragment": "x", "tools": ["file.read_text"]},
    ]
    monkeypatch.setattr(agent_knowledge, "list_docs", lambda: [dict(d) for d in docs])
    monkeypatch.setattr(skills_store, "load_skills", lambda: [dict(s) for s in skills])
    return docs, skills


@pytest.mark.parametrize(("text", "expected"), [
    ("/技能名 任务内容", ("技能名", "任务内容")),
    ("/技能名", ("技能名", "")),
    ("/技能名：内容", ("技能名", "内容")),      # 全角冒号分隔
    ("/技能名  多空格 任务", ("技能名", "多空格 任务")),
    ("普通文本", None),
    ("/foo/bar", None),                          # 路径：token 后紧跟斜杠
    ("http://x", None),
    ("D:/path", None),
    ("/D:/x", None),                             # 盘符冒号截断 token
    ("", None),
    ("/ 空格开头", None),
])
def test_parse(text, expected):
    assert skill_invocation.parse(text) == expected


def test_resolve固化技能按主名命中(fake_library):
    m = skill_invocation.resolve("/固化02-小说转合集卡规范 把这本小说做成卡")
    assert m["source"] == "knowledge"
    assert m["name"] == "固化02-小说转合集卡规范"
    assert m["rest"] == "把这本小说做成卡"
    assert m["tools"] == ["novel.survey", "file.read_text"]


def test_resolve固化技能按slug命中且大小写不敏感(fake_library):
    m = skill_invocation.resolve("/CURING-03-ST-MIGRATION 迁移这张卡")
    assert m["source"] == "knowledge" and m["name"] == "固化03-ST迁移规范"
    assert m["rest"] == "迁移这张卡"


def test_resolve扩展技能按名字与id命中(fake_library):
    by_name = skill_invocation.resolve("/联网调研 查找参考图")
    assert by_name["source"] == "extension" and by_name["name"] == "ext-web"
    assert by_name["tools"] == ["web.search_materials"]
    by_id = skill_invocation.resolve("/ext-web 查找参考图")
    assert by_id["name"] == "ext-web"


def test_resolve纯提示词扩展技能也能显式调用(fake_library):
    # 显式调用是用户意图：无契约的纯提示词技能同样可被 /名字 装载（tools 空＝不解锁）。
    m = skill_invocation.resolve("/口癖 接下来都这么说话")
    assert m["source"] == "extension" and m["name"] == "ext-pure"
    assert m["tools"] == [] and m["rest"] == "接下来都这么说话"


def test_resolve唯一前缀命中(fake_library):
    m = skill_invocation.resolve("/联网 查资料")
    assert m["name"] == "ext-web"


def test_resolve歧义前缀放行(fake_library):
    # 「固化」同时前缀匹配固化02/03 → 歧义 → None（不猜，交常规路由）。
    assert skill_invocation.resolve("/固化 任务") is None


def test_resolve未命中放行(fake_library):
    assert skill_invocation.resolve("/不存在技能 任务") is None


def test_resolve禁用扩展技能不命中(fake_library):
    assert skill_invocation.resolve("/禁用技能 任务") is None
    assert skill_invocation.resolve("/ext-off 任务") is None


def test_resolve普通知识文档不可调用(fake_library):
    # 无 skill 头的常驻知识不是技能，/普通知识 不命中。
    assert skill_invocation.resolve("/普通知识 任务") is None


def test_resolve路径样文本不触发(fake_library):
    assert skill_invocation.resolve("/foo/bar 任务") is None


def test_标记slim不含正文(fake_library):
    m = skill_invocation.resolve("/联网调研 查资料")
    assert "content" not in m and "body" not in m and "prompt_fragment" not in m
    assert set(m) == {"source", "name", "label", "tools", "rest"}


def test_load_body固化去头正文(monkeypatch, fake_library):
    monkeypatch.setattr(agent_knowledge, "read_doc",
                        lambda name: {"content": "技能正文（已去 frontmatter）"})
    m = skill_invocation.resolve("/固化02-小说转合集卡规范 任务")
    assert skill_invocation.load_body(m) == "技能正文（已去 frontmatter）"


def test_load_body扩展取prompt_fragment(fake_library):
    m = skill_invocation.resolve("/联网调研 任务")
    assert skill_invocation.load_body(m) == "调研流程正文"


def test_load_body读失败回空串(monkeypatch, fake_library):
    def boom(name):
        raise FileNotFoundError(name)
    monkeypatch.setattr(agent_knowledge, "read_doc", boom)
    m = skill_invocation.resolve("/固化02-小说转合集卡规范 任务")
    assert skill_invocation.load_body(m) == ""


def test_无候选时resolve放行(monkeypatch):
    monkeypatch.setattr(agent_knowledge, "list_docs", lambda: [])
    monkeypatch.setattr(skills_store, "load_skills", lambda: [])
    assert skill_invocation.resolve("/任意技能 任务") is None