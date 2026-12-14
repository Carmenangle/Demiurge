"""拼图接口约定：字段齐全、顺序即请求顺序、坏输入是 400 而不是 500。

服务层的像素级行为见 test_image_collage.py；这里只锁 HTTP 这一层
（data URI 解码、响应字段、错误映射）——顺序错了成品就错，必须端到端验一次。
"""
import base64
import io

from fastapi.testclient import TestClient
from PIL import Image

from app.main import app

# 必须显式给回环对端：默认 client 是 "testclient"，会被 main 的 loopback_only 判 403
_client = TestClient(app, client=("127.0.0.1", 50000))

RED = (220, 30, 30, 255)
BLUE = (30, 60, 220, 255)


def _uri(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _decode(uri: str) -> Image.Image:
    payload = uri.split(",", 1)[1]
    return Image.open(io.BytesIO(base64.b64decode(payload))).convert("RGBA")


def _solid(w: int, h: int, color) -> Image.Image:
    return Image.new("RGBA", (w, h), color)


def test_horizontal_response_fields_and_order():
    r = _client.post("/api/image-collage/compose", json={
        "images": [_uri(_solid(100, 100, RED)), _uri(_solid(100, 100, BLUE))],
        "direction": "horizontal",
    })
    assert r.status_code == 200
    body = r.json()
    assert (body["width"], body["height"]) == (200, 100)
    assert body["bytes"] > 0
    img = _decode(body["image"])
    assert img.size == (200, 100)
    assert img.getpixel((10, 10)) == RED
    assert img.getpixel((190, 10)) == BLUE


def test_reversed_request_order_flips_the_result():
    r = _client.post("/api/image-collage/compose", json={
        "images": [_uri(_solid(100, 100, BLUE)), _uri(_solid(100, 100, RED))],
        "direction": "horizontal",
    })
    img = _decode(r.json()["image"])
    assert img.getpixel((10, 10)) == BLUE
    assert img.getpixel((190, 10)) == RED


def test_vertical_with_gap_and_background():
    r = _client.post("/api/image-collage/compose", json={
        "images": [_uri(_solid(20, 20, RED)), _uri(_solid(20, 20, BLUE))],
        "direction": "vertical",
        "gap": 4,
        "margin": 6,
        "background": "#112233",
    })
    body = r.json()
    # 高 = 20+20 两张 + 4 间隔 + 6×2 留边；宽 = 20 + 12
    assert (body["width"], body["height"]) == (32, 56)
    img = _decode(body["image"])
    assert img.getpixel((0, 0)) == (0x11, 0x22, 0x33, 255)


def test_single_image_is_a_readable_400():
    r = _client.post("/api/image-collage/compose", json={
        "images": [_uri(_solid(10, 10, RED))],
    })
    assert r.status_code == 400
    assert "至少需要两张" in r.json()["detail"]


def test_unknown_direction_is_a_readable_400():
    r = _client.post("/api/image-collage/compose", json={
        "images": [_uri(_solid(10, 10, RED)), _uri(_solid(10, 10, BLUE))],
        "direction": "diagonal",
    })
    assert r.status_code == 400
    assert "direction" in r.json()["detail"]


def test_garbage_payload_is_a_readable_400():
    r = _client.post("/api/image-collage/compose", json={
        "images": ["data:image/png;base64,bm90LWFuLWltYWdl", _uri(_solid(10, 10, BLUE))],
    })
    assert r.status_code == 400
    assert r.json()["detail"]
