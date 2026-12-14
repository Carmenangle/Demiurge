"""生成产出的前端可取回 URL 构造：本地留存图 / ComfyUI 在线图。

集中拼接后端 /api/comfyui 两个取图端点的地址，避免 URL 格式散落在 generation_store。
- local_view：已留存到本地的图，前端经后端 local-view 端点按绝对路径回取。
- remote_view：尚未留存的 ComfyUI 产出，前端经后端 view 端点代理回取。

**wire 形态＝根相对（`/api/comfyui/...`），不带 origin。** origin 表达的是「客户端怎么到达本机」，
把它写进 URL 等于将一次性的到达方式烧进存档与对话正文：局域网设备、壳协商端口
（`LAF_RUNTIME_PORT`）、Tailscale Serve 域名三种场景下必然取不到图（2026-10-24 LAN 实测：
绝对回环地址让 4 张素材缩略图挂 3 张，且客户端会把带 origin 的地址回写进仓库封面）。
需要真正发起 HTTP 的地方（后端自取图）用 `fetchable()` 拼回本机地址；历史落盘的绝对回环
地址由 `normalize_wire()` 在出口收敛，不做存档迁移。
纯字符串构造，无副作用，可直接单测。
"""
import re
from collections.abc import AsyncIterator, Iterable, Iterator
from urllib.parse import quote, urlencode

from app import config

LOCAL_VIEW_PATH = "/api/comfyui/local-view"
VIEW_PATH = "/api/comfyui/view"

# 历史形态：绝对回环 origin（端口不限，兼容隔离实例与老存档）＋ 自家两个取图端点。
# 只收敛回环，不碰任何外部主机：`http://evil.com/api/comfyui/local-view?...` 必须留在原样，
# 让 url_guard 的 SSRF 校验继续判假（两处锚定的是同一条端点形状，改动要一起看）。
_LOOPBACK_ORIGIN = r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?"
_VIEW_ENDPOINT = r"(/api/comfyui/(?:local-view|view)\?)"
_WIRE_TEXT = re.compile(_LOOPBACK_ORIGIN + _VIEW_ENDPOINT)
_WIRE_BYTES = re.compile(_LOOPBACK_ORIGIN.encode() + _VIEW_ENDPOINT.encode())


def local_view(path: str) -> str:
    """本地留存图的取回地址（按绝对路径）。"""
    return f"{LOCAL_VIEW_PATH}?path={quote(path)}"


def remote_view(filename: str, type: str = "output", subfolder: str = "",
                comfyui_url: str = "") -> str:
    """ComfyUI 在线产出的取回地址（经后端 view 端点代理）。"""
    params = {"filename": filename, "type": type,
              "subfolder": subfolder, "url": comfyui_url}
    return f"{VIEW_PATH}?{urlencode(params)}"


def fetchable(url: str) -> str:
    """把根相对地址拼成后端自己能发起 HTTP 的绝对地址；其余形态原样返回。

    `//` 开头的协议相对地址**不拼**：它的主机由调用方给出，拼上去等于让后端去敲一个
    不由我们决定的主机（SSRF 面），而自家根相对地址从来不该长这样。
    origin 在调用期取（不是 import 期）：端口来自 `LAF_RUNTIME_PORT`，隔离实例/测试要能
    在不改导入顺序的前提下换掉它。
    """
    if url.startswith("//"):
        return url
    if url.startswith("/"):
        return f"{config.BACKEND_BASE_URL}{url}"
    return url


def normalize_wire(text: str) -> str:
    """出口归一：历史落盘的绝对回环取图地址收敛成根相对（不改存档，读时归一）。"""
    return _WIRE_TEXT.sub(r"\1", text)


def normalize_wire_bytes(raw: bytes) -> bytes:
    """`normalize_wire` 的字节口径，供 JSON 响应出口直接改写（省掉解码再编码）。"""
    return _WIRE_BYTES.sub(rb"\1", raw)


# ── 流式改写（2026-11-29 审计 P3） ────────────────────────────────────────────
# 中间件逐块透传改写 JSON 响应的属主。回拖窗口必须 ≥ 最长完整匹配（上界 48B：
# "https://localhost:65535/api/comfyui/local-view?"），保证结尾的「半条匹配」
# （会被后续字节补全的前缀，长度 < 完整匹配上界）整体落在回拖区、绝不把半条
# 发射出去。改动正则要一起核这个数。
STREAM_WITHHOLD_BYTES = 64


def _rewrite_head(data: bytes) -> tuple[bytes, int]:
    """改写 data 的「已定」前缀，返回 (改写输出, 未定起点 cut)。

    `finditer` 找到的都是**完整匹配＝终态**（本模式无可变尾，后续字节不会把它
    接长），即使末尾落在回拖区内也照发，cut 前移到它的末尾；cut 之后留给下一轮。
    """
    cut = len(data) - STREAM_WITHHOLD_BYTES
    out = bytearray()
    pos = 0
    for m in _WIRE_BYTES.finditer(data):
        if m.end() > cut:
            cut = m.end()
        out += data[pos:m.start()]
        out += m.group(1)
        pos = m.end()
    out += data[pos:cut]
    return bytes(out), cut


def rewrite_stream(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """`normalize_wire_bytes` 的流式口径：逐块透传改写，内存 O(窗口+单块)。

    与整块口径逐字节等价（含跨块匹配）——test_view_urls 的任意切块穷举锁住。
    """
    tail = b""
    for chunk in chunks:
        data = tail + chunk
        if len(data) <= STREAM_WITHHOLD_BYTES:
            tail = data                      # 窗口未满不发射（小块流内存仍以单块为界）
            continue
        out, cut = _rewrite_head(data)
        if out:
            yield out
        tail = data[cut:]
    if tail:
        yield normalize_wire_bytes(tail)     # 收尾：不会再有后续字节，回拖区整体定案


async def arewrite_stream(achunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """`rewrite_stream` 的异步口径（响应 body_iterator 直接喂），语义逐字一致。"""
    tail = b""
    async for chunk in achunks:
        data = tail + chunk
        if len(data) <= STREAM_WITHHOLD_BYTES:
            tail = data
            continue
        out, cut = _rewrite_head(data)
        if out:
            yield out
        tail = data[cut:]
    if tail:
        yield normalize_wire_bytes(tail)
