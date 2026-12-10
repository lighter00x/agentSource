"""recognize_molecules Tool：单步协议、esmi 回退链、显式失败路径与条件注册。

全部用 httpx2.MockTransport 模拟识别服务，不访问真实端点（与 test_mol_detect_tool 同模式）。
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
from drugpaper.tools.mol_recognize import molecule_recognize_tool
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF_BYTES = b"%PDF-1.4\n%fake pdf for tests\n%%EOF\n"
ESMI = "COC(=O)*Nc1cc(CS(=O)(=O)/C=C/c2ccccc2)ccc1OC<sep><a>4:R[2]</a><r>1:R[1]</r>"
RECORD: dict[str, Any] = {
    "source": "image_0.png",
    "input_index": 0,
    "page_index": None,
    "bbox": None,
    "confidence": None,
    "raw_caption": "raw text",
    "caption": "post text",
    "smi": "COC(=O)Nc1ccccc1",
    "esmi": ESMI,
    "cxsmiles": "COC(=O)Nc1ccccc1 |$R$|",
    "markush": True,
    "sru": False,
    "groups": "<a>4:R[2]</a><r>1:R[1]</r>",
}


def _record(**overrides: Any) -> dict[str, Any]:
    return {**RECORD, **overrides}


class FakeMolParser:
    """按 /recognize 单步协议响应的可脚本化假服务（记录请求供断言）。"""

    def __init__(self, *, status: int = 200, body: Any = None, raw: bytes | None = None) -> None:
        self.status = status
        self.body = body if body is not None else {"results": [RECORD]}
        self.raw = raw
        self.requests: list[httpx2.Request] = []

    def transport(self) -> httpx2.MockTransport:
        fake = self

        def handler(request: httpx2.Request) -> httpx2.Response:
            fake.requests.append(request)
            if request.method == "POST" and request.url.path == "/recognize":
                if fake.raw is not None:
                    return httpx2.Response(
                        fake.status, content=fake.raw, headers={"content-type": "text/plain"}
                    )
                if fake.status != 200:
                    return httpx2.Response(fake.status, json={"detail": "gpu oom"})
                return httpx2.Response(200, json=fake.body)
            if request.method == "GET" and request.url.path == "/health":
                return httpx2.Response(200, json={"status": "ok"})
            return httpx2.Response(404, text="not found")

        return httpx2.MockTransport(handler)


async def _invoke(registry: ToolRegistry, args: dict[str, Any], *, allowed: set[str] | None = None) -> Any:
    call = ToolCall(id="call_1", name="recognize_molecules", arguments=args)
    return await registry.invoke(
        ToolContext(run_id="run_molrec", trace_id="trace_molrec"),
        call,
        allowed={"recognize_molecules"} if allowed is None else allowed,
    )


def _registry(fake: FakeMolParser, blobs: MemoryBlobStore, **kw: Any) -> ToolRegistry:
    tool = molecule_recognize_tool(
        lambda _user_id: blobs,
        "http://molparser.test:8001/",
        transport=fake.transport(),
        **kw,
    )
    return ToolRegistry([tool])


# ---------------------------------------------------------------- 正常路径


async def test_happy_path_returns_results_and_esmiles() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser()
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is True, result.error
    data = result.data
    assert data["source"] == {"blob_refs": [ref], "unique_uploaded": 1, "rec_only": True}
    assert data["result_count"] == 1
    assert data["results"][0]["esmi"] == ESMI
    assert data["esmiles"] == [ESMI]
    assert result.refs == [ref]
    # 协议形状：POST /recognize、multipart 字段名 files、表单 rec_only
    request = fake.requests[0]
    assert request.method == "POST" and request.url.path == "/recognize"
    assert b'name="files"' in request.content
    assert b'name="rec_only"' in request.content and b"true" in request.content
    assert JPEG_BYTES in request.content


async def test_rec_only_false_is_sent() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser(
        body={
            "results": [
                _record(input_index=0, bbox=[1, 2, 3, 4], confidence=0.9),
                _record(input_index=0, bbox=[5, 6, 7, 8], confidence=0.8, source="image_0.png"),
            ]
        }
    )
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref], "rec_only": False})
    assert result.ok is True, result.error
    assert result.data["result_count"] == 2
    assert result.data["esmiles"] == [ESMI, ESMI]
    assert fake.requests[0].content.count(b"false")


async def test_multiple_images_uploaded_together() -> None:
    blobs = MemoryBlobStore()
    ref_a = await blobs.put(JPEG_BYTES)
    ref_b = await blobs.put(PNG_BYTES)
    fake = FakeMolParser(body={"results": [_record(input_index=0), _record(input_index=1)]})
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref_a, ref_b]})
    assert result.ok is True, result.error
    assert result.data["source"]["unique_uploaded"] == 2
    assert result.refs == [ref_a, ref_b]
    request = fake.requests[0]
    assert JPEG_BYTES in request.content and PNG_BYTES in request.content


async def test_duplicate_refs_are_uploaded_once() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser()
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref, ref, ref]})
    assert result.ok is True, result.error
    # 上传去重（1 张），refs 保留原始引用列表
    assert result.data["source"] == {
        "blob_refs": [ref, ref, ref],
        "unique_uploaded": 1,
        "rec_only": True,
    }
    assert result.refs == [ref]
    assert fake.requests[0].content.count(JPEG_BYTES) == 1


# ---------------------------------------------------------------- esmi 回退链


async def test_esmi_fallback_to_caption_then_raw() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    cap_only = FakeMolParser(
        body={"results": [_record(esmi="", caption="caption-value", raw_caption="raw-value")]}
    )
    result = await _invoke(_registry(cap_only, blobs), {"blob_refs": [ref]})
    assert result.ok is True, result.error
    assert result.data["esmiles"] == ["caption-value"]

    raw_only = FakeMolParser(body={"results": [_record(esmi="", caption="", raw_caption="raw-value")]})
    result = await _invoke(_registry(raw_only, blobs), {"blob_refs": [ref]})
    assert result.ok is True, result.error
    assert result.data["esmiles"] == ["raw-value"]


async def test_all_empty_esmi_chain_fails_explicitly() -> None:
    """esmi/caption/raw_caption 全空 = 拿不到结构文本，必须显式失败。"""
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser(body={"results": [_record(esmi="", caption="", raw_caption="")]})
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is False
    assert "E-SMILES" in (result.error or "")


# ---------------------------------------------------------------- 输入侧显式失败


async def test_missing_blob_fails_explicitly() -> None:
    blobs = MemoryBlobStore()
    fake = FakeMolParser()
    result = await _invoke(_registry(fake, blobs), {"blob_refs": ["0" * 64]})
    assert result.ok is False
    assert "不存在" in (result.error or "")
    assert fake.requests == []


async def test_non_image_blob_is_rejected() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(PDF_BYTES)
    fake = FakeMolParser()
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is False
    assert "图像" in (result.error or "")
    assert fake.requests == []


async def test_oversize_image_rejected_before_send() -> None:
    blobs = MemoryBlobStore()
    big = b"\xff\xd8\xff\xe0" + b"\x00" * (10 * 1024 * 1024 + 1)
    ref = await blobs.put(big)
    fake = FakeMolParser()
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is False
    assert "上限" in (result.error or "")
    assert fake.requests == []


async def test_argument_schema_rejects_bad_input() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser()
    registry = _registry(fake, blobs)
    empty = await _invoke(registry, {"blob_refs": []})
    assert empty.ok is False
    too_many = await _invoke(registry, {"blob_refs": [ref] * 17})
    assert too_many.ok is False
    bad_ref = await _invoke(registry, {"blob_refs": ["not-a-ref"]})
    assert bad_ref.ok is False
    assert fake.requests == []


async def test_whitelist_denies_unlisted_tool() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser()
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]}, allowed={"other_tool"})
    assert result.ok is False
    assert fake.requests == []


# ---------------------------------------------------------------- 服务侧显式失败


@pytest.mark.parametrize("status", [400, 413, 500, 503])
async def test_service_error_is_explicit(status: int) -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser(status=status)
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is False
    assert str(status) in (result.error or "")
    assert "gpu oom" in (result.error or "")  # 服务端 detail 透传


async def test_non_json_response_fails() -> None:
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser(raw=b"proxy error page, not json")
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is False
    assert "JSON" in (result.error or "")


@pytest.mark.parametrize(
    "body",
    [
        "not-a-dict",  # 顶层非对象
        {"results": {}},  # results 非数组
        {"results": []},  # results 为空：识别拿不到任何结果必须显式失败
        {"results": ["x"]},  # 元素非对象
        {"results": [_record(input_index=-1)]},  # input_index 非法
        {"results": [_record(input_index=True)]},  # input_index 布尔
        {"results": [_record(smi=7)]},  # 字符串字段类型错
        {"results": [_record(markush="yes")]},  # markush 非布尔
        {"results": [_record(bbox=[1, 2, 3])]},  # bbox 非 4 元
    ],
)
async def test_malformed_payload_fails_explicitly(body: Any) -> None:
    """响应结构不合法必须显式失败，不静默降级。"""
    blobs = MemoryBlobStore()
    ref = await blobs.put(JPEG_BYTES)
    fake = FakeMolParser(body=body)
    result = await _invoke(_registry(fake, blobs), {"blob_refs": [ref]})
    assert result.ok is False
    assert result.error


# ---------------------------------------------------------------- 构建与注册


async def test_unconfigured_base_url_refuses_to_build() -> None:
    with pytest.raises(ValueError, match="molparser_base_url"):
        molecule_recognize_tool(lambda _u: MemoryBlobStore(), "")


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
    # 显式设置字段，不依赖运行环境 .env 里是否配置了 MOLPARSER_URL
    unconfigured = Services.from_settings(_settings(tmp_path))
    unconfigured.settings.molparser_base_url = ""
    await unconfigured.db.create_all()
    try:
        bundle = await unconfigured.skills()
        assert "recognize_molecules" not in bundle.tools
    finally:
        await unconfigured.aclose()

    configured = Services.from_settings(_settings(tmp_path / "configured"))
    configured.settings.molparser_base_url = "http://molparser.test:8001"
    await configured.db.create_all()
    try:
        bundle = await configured.skills()
        assert "recognize_molecules" in bundle.tools
        spec = bundle.tools.get("recognize_molecules").spec
        assert spec.side_effect == "external_model"
        # 外层超时覆盖单次 HTTP 超时
        assert spec.timeout_s > configured.settings.molparser_timeout_s
    finally:
        await configured.aclose()
