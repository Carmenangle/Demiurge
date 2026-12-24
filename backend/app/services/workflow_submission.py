"""ComfyUI 工作流提交：模板读取、转换、注入、校验与提交。"""
from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from app.services import comfyui_client, model_lease, reranker, template_store, workflow_injector
from app.services.comfyui_client import ComfyError
from app.services.url_guard import validate_comfyui_url
from app.services.workflow_convert import ui_to_api


class WorkflowSubmissionError(ValueError):
    def __init__(self, status: int, detail: object):
        super().__init__(str(detail))
        self.status = status
        self.detail = detail


def _uniquify_output_filenames(api: dict) -> None:
    """输出文件名逐次唯一化（2026-08-30 用户实锤）：模板的 filename_prefix 若为固定
    字面量（含 ComfyUI 不展开的 %date:… 伪日期模式），每次提交都写同一个文件——
    首尾帧两任务几乎同时提交，后存者覆盖先存者，两个槽位/资产库记录指向同一文件。
    每次提交给输出前缀追加提交级唯一后缀；模板文件不必改。"""
    suffix = uuid.uuid4().hex[:8]
    for node in api.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        prefix = inputs.get("filename_prefix")
        if isinstance(prefix, str) and prefix.strip():
            inputs["filename_prefix"] = f"{prefix.strip()}_{suffix}"


def _ready_url(url: str) -> str:
    try:
        normalized = validate_comfyui_url(url)
    except ValueError as exc:
        raise WorkflowSubmissionError(400, str(exc)) from exc
    if not comfyui_client.is_up(normalized):
        raise WorkflowSubmissionError(400, "ComfyUI 未运行，请先启动")
    return normalized


def _require_prompt_id(prompt_id: str | None) -> None:
    """提交后必须拿到 prompt_id，否则等于没提交（2026-11-30 用户实锤）。

    背景：用户在画布上点「选择完毕」并看到了「已提交」，但 ComfyUI 队列和历史
    里查不到任何任务——因为后端在 prompt_id 为空时仍然返回 `ok: True`，
    前端照着提示「已提交到 ComfyUI 生成（prompt_id: undefined）」。

    没有 prompt_id 就没有任务凭据：无法轮询结果、无法中断、无法归档，
    任务可能压根没被 ComfyUI 接收。这种情况必须报错让用户重试，
    绝不能假装成功——"说提交了其实没提交"比直接失败更难排查。
    """
    if not prompt_id:
        raise WorkflowSubmissionError(
            502,
            "ComfyUI 未返回 prompt_id：任务没有被真正接收"
            "（可能刚重启、队列被清或校验未通过）。请确认 ComfyUI 正常后重试 /s。",
        )


def _prepare_template(template_id: str, url: str) -> tuple[dict, dict, str]:
    template = template_store.get_template(template_id)
    if template is None:
        raise WorkflowSubmissionError(400, "模板不存在")
    normalized_url = _ready_url(url)
    # 2026-11-12：AIO 等含 subgraph 的模板可带预编译 API 快照；有它就直接用，
    # 不再现场 ui_to_api（子图内 Switch/Resolution 的 widget 映射会丢失）。
    api_workflow = template.get("api_workflow")
    has_repaint_sizes = any(f.get("binding") in ("repaint_width", "repaint_height")
                            for f in template.get("exposed", []))
    if isinstance(api_workflow, dict) and api_workflow:
        api = api_workflow
    else:
        # 源优先级：source_path 指向的原始文件 → 保存期内嵌的 workflow_data 快照。
        # 单文件导入没有 source_path（useWorkflowTemplates.onPickFile 置空），
        # 但保存时已把整份图嵌进 workflow_data（template_store.save_template）；
        # 旧逻辑只认 source_path，导致这类模板保存成功却永远提交 400。
        source = str(template.get("source_path") or "")
        workflow = None
        if source and Path(source).is_file():
            try:
                workflow = json.loads(Path(source).read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise WorkflowSubmissionError(400, f"工作流 JSON 解析失败：{exc}") from exc
        if workflow is None:
            workflow = template.get("workflow_data")
        # 只判类型不判空：空图属于"读到了但没东西可跑"，该由后续注入/输出节点校验
        # 报 422（点名缺哪个输入），不能在这里混成"缺文件"的 400。
        if not isinstance(workflow, dict):
            raise WorkflowSubmissionError(400, "模板缺少原始工作流文件，无法启动")
        # ui_to_api 对已是 API 格式原样返回（仅做展平），UI 格式则现场转换；
        # 两条来源都走同一出口，保证注入/校验口径一致。
        try:
            widget_targets: dict[str, list[tuple[str, str]]] = {}
            # 只为声明了尺寸语义的模板保留子图映射；其他提交路径不变。
            if has_repaint_sizes:
                api = ui_to_api(workflow, normalized_url, widget_targets=widget_targets)
                template = {**template, "_widget_targets": widget_targets}
            else:
                api = ui_to_api(workflow, normalized_url)
        except (KeyError, RecursionError, TypeError, ValueError) as exc:
            raise WorkflowSubmissionError(422, f"模板「{template.get('name') or template_id}」转换失败：{exc}") from exc
    return template, api, normalized_url


@dataclass
class BatchTemplateSubmission:
    """仅本次批量有效，不跨批或跨目标 ComfyUI 重用。"""

    prepared: dict[tuple[str, str], tuple[dict, dict, str] | WorkflowSubmissionError] = field(default_factory=dict)

    def get(self, template_id: str, url: str) -> tuple[dict, dict, str]:
        key = (template_id, url)
        if key not in self.prepared:
            try:
                self.prepared[key] = _prepare_template(template_id, url)
            except WorkflowSubmissionError as exc:
                self.prepared[key] = exc
        item = self.prepared[key]
        if isinstance(item, WorkflowSubmissionError):
            raise item
        return item


def submit_template(template_id: str, values: dict[str, object], prompt: str = "",
                    url: str = "", client_id: str = "",
                    loras: list[dict[str, object]] | None = None,
                    lora_mode: str = "single", *,
                    batch: BatchTemplateSubmission | None = None,
                    widget_overrides: dict[str, int] | None = None,
                    cancel_event: Event | None = None) -> dict[str, object]:
    template, baseline, normalized_url = (batch.get(template_id, url) if batch is not None
                                          else _prepare_template(template_id, url))
    api = copy.deepcopy(baseline)
    # 唯一输出前缀：模板自带 %date% 秒级前缀，同秒完成任务会互相覆盖输出文件
    workflow_injector.set_unique_output_prefix(
        api, f"Demiurge_{uuid.uuid4().hex[:12]}")
    missing = workflow_injector.inject_template_values(
        api,
        template.get("exposed", []),
        values,
        prompt,
        str(template.get("prompt_node_id") or ""),
    )
    if missing:
        raise WorkflowSubmissionError(422, {"missing": missing})
    for address, value in (widget_overrides or {}).items():
        node, _, key = address.partition(".")
        api[node]["inputs"][key] = value
    # preserve_loras：模板自带 LoRA 就是能力的一部分（如 MiniMax H3 的 6 步蒸馏加速 LoRA），
    # 空 LoRA 栈既不能把它清零，外部角色/风格 LoRA 也不能串进来改变蒸馏链。
    if not template.get("preserve_loras"):
        # 模板会保存编辑时的 LoRA 节点值。自动插画未选中任何 LoRA 时必须清零，
        # 否则空角色栈会静默执行模板里遗留的任意风格/真人 LoRA。
        if lora_mode == "none" or not loras:
            workflow_injector.disable_all_loras(api)
        elif loras:
            lora_node_id = workflow_injector.pick_lora_anchor(
                api, template.get("exposed", []),
            )
            if not workflow_injector.inject_lora_stack(api, lora_node_id, loras):
                detail = "模板没有已标注且受支持的 LoRA 加载器，无法应用所选 LoRA 模式"
                unsupported = workflow_injector.unsupported_lora_types(api)
                if unsupported:
                    detail += f"；检测到未适配的 LoRA 节点：{'、'.join(unsupported)}"
                raise WorkflowSubmissionError(422, detail)
    _uniquify_output_filenames(api)
    if cancel_event is not None and cancel_event.is_set():
        raise WorkflowSubmissionError(409, "计划已停止，本项未发送")
    reranker.release_accelerator_memory()
    lease = model_lease.acquire(
        f"comfy-submit:{uuid.uuid4().hex}", "comfyui", priority=100, ttl_seconds=1800,
    )
    if lease is None:
        raise WorkflowSubmissionError(503, "本地模型资源正被更高优先级任务占用，请稍后重试")
    if cancel_event is not None and cancel_event.is_set():
        model_lease.release(lease.token)
        raise WorkflowSubmissionError(409, "计划已停止，本项未发送")
    try:
        prompt_id = comfyui_client.submit_prompt(normalized_url, api, client_id)
    except ComfyError as exc:
        model_lease.release(lease.token)
        raise WorkflowSubmissionError(exc.status, f"提交失败：{exc.detail}") from exc
    if prompt_id:
        model_lease.rebind(lease.token, f"comfyui:{prompt_id}")
    else:
        model_lease.release(lease.token)
    _require_prompt_id(prompt_id)
    return {"ok": True, "prompt_id": prompt_id, "node_count": len(api)}


def submit_graph(workflow: dict[str, object], url: str, client_id: str = "") -> dict[str, object]:
    normalized_url = _ready_url(url)
    try:
        api = ui_to_api(workflow, normalized_url)
    except Exception as exc:  # noqa: BLE001
        raise WorkflowSubmissionError(400, f"工作流转换失败：{exc}") from exc
    class_types = tuple({
        str(node.get("class_type"))
        for node in api.values()
        if isinstance(node, dict) and node.get("class_type")
    })
    # 只问这张图用到的类型：全量 /object_info 在本机 4474 类 / 9.4 MB、冷缓存 92.9~115.4 s，
    # 30 s 上限必然失败，每次画布提交都要白等一整个超时（2026-10-31 实锤）。
    object_info = comfyui_client.fetch_object_info_types(normalized_url, class_types)
    if class_types and not object_info:
        raise WorkflowSubmissionError(502, "无法校验工作流输出节点：目标 ComfyUI 未响应 /object_info")
    output_nodes = [
        node_id for node_id, node in api.items()
        if isinstance(node, dict)
        and bool((object_info.get(str(node.get("class_type") or "")) or {}).get("output_node"))
    ]
    if not output_nodes:
        raise WorkflowSubmissionError(
            422,
            "工作流没有可执行输出节点；单节点参数画布不能作为完整工作流提交，请重新打开卡片并选择完毕",
        )
    _uniquify_output_filenames(api)
    reranker.release_accelerator_memory()
    lease = model_lease.acquire(
        f"comfy-submit:{uuid.uuid4().hex}", "comfyui", priority=100, ttl_seconds=1800,
    )
    if lease is None:
        raise WorkflowSubmissionError(503, "本地模型资源正被更高优先级任务占用，请稍后重试")
    try:
        prompt_id = comfyui_client.submit_prompt(normalized_url, api, client_id)
    except ComfyError as exc:
        model_lease.release(lease.token)
        raise WorkflowSubmissionError(exc.status, f"ComfyUI 拒绝：{exc.detail[:800]}") from exc
    if prompt_id:
        model_lease.rebind(lease.token, f"comfyui:{prompt_id}")
    else:
        model_lease.release(lease.token)
    _require_prompt_id(prompt_id)
    return {"ok": True, "prompt_id": prompt_id, "node_count": len(api)}
