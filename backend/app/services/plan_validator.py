"""计划校验（Autopilot P1 纯函数）：能力存在 / params 合 schema / inputs_from 无环 /
模型缺口 / 副作用分级汇总 / 配额 / 路径域。

校验不调 LLM、不做 I/O；错误逐条中文可读，返回 list[str]（空=通过）。
capability_sandbox path 精确租约是执行期闸门，本模块是计划期前置闸：params 中的
绝对路径必须落在计划声明的作品域（allowed_prefix）内，防越权写。
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.services.capability_registry import Capability

import re
from pathlib import PureWindowsPath
from typing import Any

from app.services.structured_contracts import GenerationPlan

DEFAULT_MAX_STEPS = 24

# JSON schema 基本类型的轻量校验（能力清单只用这几种；避免引入 jsonschema 依赖）
_TYPE_CHECKS: dict[str, tuple] = {
    "string": (str,), "number": (int, float), "integer": (int,),
    "boolean": (bool,), "object": (dict,), "array": (list,),
}

# 像绝对路径的参数值（Windows 盘符/反斜杠 或 POSIX 根开始）
PATH_LIKE_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|[/\\])")

# 「生图提示词/出图提示词」里的「生图/出图」是提示词的**定语**，不是生成动作——
# 2026-09-11 实锤：「顺便跟我讨论各个服装下的这名角色的生图提示词」被意图守卫的
# 「生图」命中 → 讨论型请求被断言必须有 submit/collect 步骤 → 计划编译死路。
# 判定前先剥这类复合词（单一属主在此，plan_compiler.is_delegation_intent 复用）。
_PROMPT_COMPOUND_RE = re.compile(
    r"(?:生图|出图|绘图|画图|生成图|重绘)(?:提示词|词|思路|参考|方向|要点|句式|模板)")


def strip_prompt_compounds(text: str) -> str:
    """剥掉「X图提示词」类复合词，留下纯文本供生成意图判定。"""
    return _PROMPT_COMPOUND_RE.sub("", text or "")


def path_like_param_items(params: dict[str, Any] | None) -> list[tuple[str, str]]:
    """params 里像绝对路径的 (键, 值) 对——需要按参数名分写/读语义时用（执行期闸门）。"""
    return [(key, value) for key, value in (params or {}).items()
            if isinstance(value, str) and PATH_LIKE_RE.match(value)]


def path_like_params(params: dict[str, Any] | None) -> list[str]:
    """params 里像绝对路径的字符串值（路径识别单一属主，机械计划与自由循环共用）。

    只扫顶层字符串：列表型路径参数（如 `task.digest_materials.paths`）不在本判据面内，
    与既有 `_out_domain_paths` 口径一致——扩大识别面要连同两条执行期闸一起改。
    """
    return [value for _key, value in path_like_param_items(params)]


def requires_generation(intent: str) -> bool:
    """意图文本是否要求出图/提交（复合词剥离后判定，防「生图提示词」误命中）。"""
    return bool(re.search(r"出图|生图|生成图|生成图片|生成视频|提交",
                          strip_prompt_compounds(intent))) or requires_repaint(intent)


def requires_repaint(intent: str) -> bool:
    source = strip_prompt_compounds(intent)
    return bool(re.search(r"批量重绘|逐张重绘|把[^。\n]{0,28}重绘|重绘(?:这|那|每|全部|所有)", source)
                and not re.search(r"怎么|如何|为什么|[？?]", source))


def validate(plan: GenerationPlan, *,
             capabilities: Sequence[dict | Capability],
             configured_models: set[str] | frozenset[str] = frozenset(),
             allowed_prefix: str = "", approved_numbered_repaint: bool = False) -> list[str]:
    """返回逐条中文错误；空列表=合法计划。capabilities 接受 manifest dict 或 Capability。"""
    from app.services.capability_registry import Capability

    errors: list[str] = []
    norm = [item.to_manifest() if isinstance(item, Capability) else item
            for item in capabilities]
    by_op = {str(item.get("operation")): item for item in norm}

    # ── budgets：无预算计划校验不通过（红线）────────────────────────────────
    budgets = plan.budgets
    if budgets.max_steps <= 0 or budgets.max_gpu_tasks < 0 or budgets.max_llm_calls < 0:
        errors.append("budgets 非法：max_steps≥1，max_gpu_tasks/max_llm_calls≥0"
                      "（预算是上限，允许声明本计划不调用 GPU 或 LLM）。")
    if budgets.max_steps > DEFAULT_MAX_STEPS:
        errors.append(
            f"budgets.max_steps={budgets.max_steps} 超过默认上限 {DEFAULT_MAX_STEPS}，"
            "请把意图拆成多个小计划，禁止一步到位巨型计划。")

    if not plan.steps:
        errors.append("计划没有任何步骤（steps 为空）。")
    elif not any("submit" in str(st.operation) or "collect" in str(st.operation)
                 for st in plan.steps):
        if requires_generation(plan.intent):
            errors.append("意图要求出图/提交，但计划没有任何 submit/collect 步骤——"
                          "请按意图重新编排（这是意图与计划不一致，不是信息缺失）。")

    # ── 逐步校验 ────────────────────────────────────────────────────────────
    step_ids: set[str] = set()
    expensive_or_durable: list[str] = []
    gpu_tasks = 0
    for index, step in enumerate(plan.steps):
        label = f"步骤 {index + 1}（{step.operation}）"
        if not step.id or step.id in step_ids:
            errors.append(f"{label}: 步骤 id 缺失或重复（{step.id!r}）。")
        step_ids.add(step.id)
        cap = by_op.get(step.operation)
        if cap is None:
            errors.append(f"{label}: 能力清单里没有「{step.operation}」——"
                          "manifest 有什么，agent 才能编排什么。")
            continue
        # params 合 schema
        errors.extend(_check_params(label, step.params, cap.get("params_schema") or {}))
        # 禁止 {{...}} 占位符：计划参数必须写具体值（执行器无宏替换）
        errors.extend(_check_placeholders(label, step.params))
        # inputs_from 引用存在：支持「步骤id」与「步骤id.产出键」两种点引用
        for ref in step.inputs_from:
            if not _ref_resolvable(ref, step_ids - {step.id}):
                errors.append(f"{label}: inputs_from 引用了尚不存在的步骤输出「{ref}」。")
        # 模型缺口
        needs = cap.get("needs_model")
        if needs and needs not in configured_models:
            errors.append(f"{label}: 需要模型「{needs}」但当前未配置，agent 计划阶段即见缺口。")
        # 分级汇总 + GPU 计数
        level = str(cap.get("side_effect_level") or "readonly")
        if level in ("durable", "expensive"):
            expensive_or_durable.append(step.operation)
        if level == "expensive":
            gpu_tasks += 1

    if gpu_tasks > budgets.max_gpu_tasks:
        errors.append(f"expensive 步骤共 {gpu_tasks} 个，超过 budgets.max_gpu_tasks={budgets.max_gpu_tasks}。")

    # ── inputs_from 环检测（引用图上不能回到自身）──────────────────────────
    errors.extend(_check_cycles(plan))

    if plan.approval_required != sorted(set(expensive_or_durable)):
        errors.append(
            "approval_required 与 durable/expensive 步骤汇总不一致，应为 "
            f"{sorted(set(expensive_or_durable))}。")

    # ── 路径域：写类（durable/expensive）步骤的路径必须落在作品域内；
    # readonly 的读取路径豁免（越域读取在审批卡明示并由 capability_sandbox 租约授权）──
    if allowed_prefix:
        errors.extend(_check_paths(plan, allowed_prefix, by_op, approved_numbered_repaint))
    return errors


def _ref_resolvable(ref: str, earlier_steps: set[str]) -> bool:
    """inputs_from 引用可解析：「s1」或「s1.产出键」都指向此前已存在的步骤。"""
    if ref in earlier_steps:
        return True
    head = ref.split(".", 1)[0]
    return head in earlier_steps


def _check_value(label: str, path: str, value: Any, spec: dict) -> list[str]:
    """递归校验一层 JSON Schema（object/array 下钻到 items/嵌套 properties）。

    path 用于报错定位（「{key}」顶层风格延续历史消息，嵌套用 .k / [i]）。
    """
    errors: list[str] = []
    expected = str(spec.get("type"))
    checks = _TYPE_CHECKS.get(expected)
    if checks and not isinstance(value, checks):
        return [f"{label}: 参数{path}应为 {expected}。"]
    if expected == "array" and isinstance(value, list):
        min_items = spec.get("minItems")
        if min_items and len(value) < int(min_items):
            errors.append(f"{label}: 参数{path}至少需要 {min_items} 项。")
        item_spec = spec.get("items")
        if isinstance(item_spec, dict) and item_spec.get("type") in ("object", "array"):
            for index, item in enumerate(value):
                errors.extend(_check_value(label, f"{path}[{index}]", item, item_spec))
    elif expected == "object" and isinstance(value, dict):
        props = spec.get("properties") or {}
        for key in spec.get("required") or []:
            if key not in value:
                errors.append(f"{label}: 参数{path}缺少必填字段「{key}」。")
        for key, item in value.items():
            sub = props.get(key)
            if sub is None:
                if spec.get("additionalProperties") is False:
                    errors.append(
                        f"{label}: 参数{path}含未知字段「{key}」"
                        "（不在能力参数定义里）。")
                continue
            errors.extend(_check_value(label, f"{path}.{key}", item, sub))
    return errors


def _check_params(label: str, params: dict, schema: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(params, dict):
        return [f"{label}: params 必须是对象。"]
    required = schema.get("required") or []
    for key in required:
        if key not in params:
            errors.append(f"{label}: 缺少必填参数「{key}」。")
    properties = schema.get("properties") or {}
    for key, value in params.items():
        spec = properties.get(key)
        if spec is None:
            if schema.get("additionalProperties") is False:
                errors.append(f"{label}: 参数「{key}」不在能力参数定义里。")
            continue
        errors.extend(_check_value(label, f"「{key}」", value, spec))
    return errors


def _check_placeholders(label: str, params: dict) -> list[str]:
    """任何参数值里出现占位符（{{...}} / TO_BE_RESOLVED / PLACEHOLDER / 待解析 等）
    都视为未解析占位符——执行器不会做宏替换或字符串引用解引用。

    **内容宏豁免（2026-09-10）**：`{{user}}`/`{{char}}`/`{{lastUserMessage}}`/`{{lastCharMessage}}`
    是 ST 惯例的**内容**宏（本项目按用户定案把主角名存成 `{{user}}` 写进世界书/角色卡），
    不是「未解析占位符」。此前一律判占位符 → 固化04 产物必然带 `{{user}}` → `solidify_steps`
    每次被拒，**配方从未产出过**（`fabric.solidified status=skipped`）。现先剥登记宏再看残留。
    名单单一属主 = `preset_store.CONTENT_MACRO_NAMES`，不得在此另开一份。
    """
    from app.services import preset_store  # 惰性导入：与 capability_registry 同风格

    errors: list[str] = []

    def _is_placeholder(value: str) -> bool:
        # 剥掉登记的内容宏后仍残留 {{ 与 }} → 真占位符（如 {{step1.output}}）
        residue = preset_store.strip_content_macros(value)
        if "{{" in residue and "}}" in residue:
            return True
        upper = value.upper()
        return "TO_BE_RESOLVED" in upper or "PLACEHOLDER" in upper or "待解析" in value or "待定" in value

    def walk(value, path: str) -> None:
        if isinstance(value, str):
            if _is_placeholder(value):
                shown = value if len(value) <= 80 else value[:80] + "…"
                errors.append(
                    f"{label}: 参数{path or '（顶层）'}包含未解析占位符"
                    f"「{shown}」——计划参数必须写具体值，不能用占位符或 {{...}} 引用前序步骤。")
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")

    walk(params, "")
    return errors


def _check_cycles(plan: GenerationPlan) -> list[str]:
    errors: list[str] = []
    edges: dict[str, set[str]] = {}
    for step in plan.steps:
        for ref in step.inputs_from:
            edges.setdefault(ref, set()).add(step.id)
    for start in edges:
        seen: set[str] = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node == start and node in seen:
                errors.append(f"步骤「{start}」的 inputs_from 依赖成环。")
                break
            if node in seen:
                continue
            seen.add(node)
            stack.extend(edges.get(node, ()))
    return errors


def _check_paths(plan: GenerationPlan, allowed_prefix: str,
                 by_op: dict[str, dict], approved_numbered_repaint: bool = False) -> list[str]:
    errors: list[str] = []
    prefix = PureWindowsPath(allowed_prefix)
    for step in plan.steps:
        if str((by_op.get(step.operation) or {}).get("side_effect_level")) == "readonly":
            continue
        for key, value in path_like_param_items(step.params):
            if (approved_numbered_repaint and step.operation == "workflow.submit_batch"
                    and key in ("source_dir", "prompt_path")):
                continue
            try:
                candidate = PureWindowsPath(value)
                candidate.relative_to(prefix)
            except ValueError:
                errors.append(
                    f"步骤 {index_label(plan, step.id)}: 参数「{key}」的路径 {value} "
                    f"越出作品域 {allowed_prefix}（防越权写）。")
    return errors


def index_label(plan: GenerationPlan, step_id: str) -> str:
    for index, step in enumerate(plan.steps):
        if step.id == step_id:
            return f"{index + 1}（{step.operation}）"
    return f"（{step_id}）"
