"""detect_molecules Tool：单步协议、结果校验、显式失败路径与条件注册。

全部用 httpx2.MockTransport 模拟检测服务，不访问真实端点（与 test_mineru_tool 同模式）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ToolCall
from drugpaper.services import Services
from drugpaper.storage.memory import MemoryBlobStore
from drugpaper.tools.mol_detect import molecule_detect_tool
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
# JPEG 魔数 + 填充：让字节嗅探识别为 image/jpeg（与 test_mineru_tool 的做法一致）
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PDF_BYTES = b"%PDF-1.4\n%fake pdf for tests\n%%EOF\n"
DETECTION: dict[str, Any] = {
    "index": 0,
    "class_id": 0,
    "class_name": "molecule",
    "confidence": 0.91,
    "bbox_xyxy": [32.0, 48.0, 320.0, 240.0],
    "bbox_xywh_normalized": [0.05, 0.1, 0.45, 0.4],
}
GOOD_BODY: dict[str, Any] = {"width": 640, "height": 480, "detections": [DETECTION]}


class FakeYolo:
    """按 /detect 单步协议响应的可脚本化假服务（记录请求供断言）。"""

    def __init__(
        self,
        *,
        status: int = 200,
        body: Any = GOOD_BODY,
        raw: bytes | None = None,
    ) -> None:
        self.status = status
        self.body = body
        self.raw = raw
        self.requests: list[httpx2.Request] = []

    def transport(self) -> httpx2.MockTransport:
        fake = self

        def handler(request: httpx2.Request) -> httpx2.Response:
            fake.requests.append(request)
            if request.method == "POST" and request.url.path == "/detect":
                if fake.raw is not None:
                    return httpx2.Response(
                        fake.status, content=fake.raw, headers={"content-type": "text/plain"}
                    )
                if fake.status != 200:
                    return httpx2.Response(fake.status, json={"detail": "queue is full"})
                return httpx2.Response(200, json=fake.body)
            if request.method == "GET" and request.url.path == "/health":
                return httpx2.Response(200, json={"status": "ready", "queued": 0})
            return httpx2.Response(404, text="not found")

        return httpx2.MockTransport(handler)


async def _invoke(registry: ToolRegistry, args: dict[str, Any], *, allowed: set[str] | None = None) -> Any:
    call = ToolCall(id="call_1", name="detect_molecules", arguments=args)
    return await registry.invoke(
        ToolContext(run_id="run_mol", trace_id="trace_mol"),
        call,
        allowed={"detect_molecules"} if allowed is None else allowed,
    )


def _registry(fake: FakeYolo, blobs: MemoryBlobStore, **kw: Any) -> ToolRegistry:
    tool = molecule_detect_tool(
        lambda _user_id: blobs,
        "http://yolo.test:8015/",
        transport=fake.transport(),
        **kw,
    )
    return ToolRegistry([tool])


# ---------------------------------------------------------------- 正常路径


async def test_happy_path_returns_detections() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo()
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref, "conf": 0.2})
    assert result.ok is True, result.error
    data = result.data
    assert data["source"] == {"blob_ref": ref, "mime": "image/jpeg", "bytes": len(JPEG_BYTES)}
    assert data["width"] == 640 and data["height"] == 480
    assert data["detection_count"] == 1
    assert data["detections"][0]["class_name"] == "molecule"
    assert data["detections"][0]["bbox_xywh_normalized"] == [0.05, 0.1, 0.45, 0.4]
    # refs 只含结果中真实存在的稳定对象引用（被检测的图像）
    assert result.refs == [ref]
    # 协议形状：POST /detect、multipart 字段名 file、查询参数透传
    request = fake.requests[0]
    assert request.method == "POST" and request.url.path == "/detect"
    assert request.url.params.get("conf") == "0.2"
    assert request.headers.get("content-type", "").startswith("multipart/form-data")
    assert b'name="file"' in request.content
    assert JPEG_BYTES in request.content


async def test_default_params_are_not_sent() -> None:
    """conf/iou/imgsz 省略时不进查询串，由服务端用默认值。"""
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo()
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref})
    assert result.ok is True, result.error
    request = fake.requests[0]
    for name in ("conf", "iou", "imgsz"):
        assert request.url.params.get(name) is None


async def test_api_key_header_is_sent() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo()
    registry = ToolRegistry(
        [
            molecule_detect_tool(
                lambda _user_id: blobs,
                "http://yolo.test:8015/",
                api_key="secret-1",
                transport=fake.transport(),
            )
        ]
    )
    result = await _invoke(registry, {"blob_ref": ref})
    assert result.ok is True, result.error
    assert fake.requests[0].headers.get("x-api-key") == "secret-1"


# ---------------------------------------------------------------- 输入侧显式失败


async def test_missing_blob_fails_explicitly() -> None:
    blobs = MemoryBlobStore()
    fake = FakeYolo()
    result = await _invoke(_registry(fake, blobs), {"blob_ref": "0" * 64})
    assert result.ok is False
    assert "不存在" in (result.error or "")
    assert fake.requests == []  # 未发出请求


async def test_non_image_blob_is_rejected() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(PDF_BYTES)
    fake = FakeYolo()
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref})
    assert result.ok is False
    assert "图像" in (result.error or "")
    assert fake.requests == []


async def test_oversize_image_rejected_before_send() -> None:
    """超过服务端 10 MiB 上限的图像在客户端提前拒绝，不发出请求。"""
    blobs = MemoryBlobStore()
    big = b"\xff\xd8\xff\xe0" + b"\x00" * (10 * 1024 * 1024 + 1)
    ref = await blobs.put(big)
    fake = FakeYolo()
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref})
    assert result.ok is False
    assert "上限" in (result.error or "")
    assert fake.requests == []


async def test_argument_schema_rejects_bad_input() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo()
    registry = _registry(fake, blobs)
    bad_conf = await _invoke(registry, {"blob_ref": ref, "conf": 1.5})
    assert bad_conf.ok is False
    bad_imgsz = await _invoke(registry, {"blob_ref": ref, "imgsz": 8})
    assert bad_imgsz.ok is False
    bad_ref = await _invoke(registry, {"blob_ref": "not-a-ref"})
    assert bad_ref.ok is False
    assert fake.requests == []


async def test_whitelist_denies_unlisted_tool() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo()
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref}, allowed={"other_tool"})
    assert result.ok is False
    assert fake.requests == []


# ---------------------------------------------------------------- 服务侧显式失败


@pytest.mark.parametrize("status", [401, 413, 429, 500])
async def test_service_error_is_explicit(status: int) -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo(status=status)
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref})
    assert result.ok is False
    assert str(status) in (result.error or "")
    assert "queue is full" in (result.error or "")  # 服务端 detail 透传


async def test_non_json_response_fails() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo(raw=b"gateway oops, not json")
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref})
    assert result.ok is False
    assert "JSON" in (result.error or "")


@pytest.mark.parametrize(
    "body",
    [
        "not-a-dict",  # 顶层非对象
        {"width": 0, "height": 480, "detections": []},  # width 非法
        {"width": 640, "height": "480", "detections": []},  # height 非法
        {"width": 640, "height": 480},  # 缺 detections
        {"width": 640, "height": 480, "detections": {}},  # detections 非数组
        {"width": 640, "height": 480, "detections": ["x"]},  # 元素非对象
        {"width": 640, "height": 480, "detections": [{**DETECTION, "confidence": 1.5}]},
        {"width": 640, "height": 480, "detections": [{**DETECTION, "confidence": "0.9"}]},
        {"width": 640, "height": 480, "detections": [{**DETECTION, "class_name": 7}]},
        {"width": 640, "height": 480, "detections": [{**DETECTION, "bbox_xyxy": [1, 2, 3]}]},
        {"width": 640, "height": 480, "detections": [{**DETECTION, "bbox_xyxy": [300, 0, 100, 50]}]},
        {
            "width": 640,
            "height": 480,
            "detections": [{**DETECTION, "bbox_xywh_normalized": [0.05, 0.1, 1.4, 0.4]}],
        },
    ],
)
async def test_malformed_payload_fails_explicitly(body: Any) -> None:
    """响应结构不合法必须显式失败，不静默降级为空结果或部分结果。"""
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeYolo(body=body)
    result = await _invoke(_registry(fake, blobs), {"blob_ref": ref})
    assert result.ok is False
    assert result.error


# ---------------------------------------------------------------- 构建与注册


async def test_unconfigured_base_url_refuses_to_build() -> None:
    with pytest.raises(ValueError, match="yolo_base_url"):
        molecule_detect_tool(lambda _u: MemoryBlobStore(), "")


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        documents_root=tmp_path / "documents",
        # 单元测试不连真实 MinIO：显式关掉，覆盖 .env 里的 S3_ENDPOINT_URL
        s3_endpoint_url="",
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
    )


async def test_bootstrap_registers_tool_only_when_configured(tmp_path: Path) -> None:
    # 显式设置字段，不依赖运行环境 .env 里是否配置了 YOLO_URL
    unconfigured = Services.from_settings(_settings(tmp_path))
    unconfigured.settings.yolo_base_url = ""
    await unconfigured.db.create_all()
    try:
        bundle = await unconfigured.skills()
        assert "detect_molecules" not in bundle.tools
    finally:
        await unconfigured.aclose()

    configured = Services.from_settings(_settings(tmp_path / "configured"))
    configured.settings.yolo_base_url = "http://yolo.test:8015"
    await configured.db.create_all()
    try:
        bundle = await configured.skills()
        assert "detect_molecules" in bundle.tools
        spec = bundle.tools.get("detect_molecules").spec
        assert spec.side_effect == "external_model"
        # 外层超时覆盖单次 HTTP 超时
        assert spec.timeout_s > configured.settings.yolo_timeout_s
    finally:
        await configured.aclose()
