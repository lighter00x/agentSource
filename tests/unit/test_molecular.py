"""分子流水线：编排（检测→裁剪→识别）、树状 JSON、状态机、API 与失败语义。

用 httpx2.MockTransport 模拟 YOLO / MolParser（共用一个 transport，按 URL 分发）+
本地 SQLite + FakeParseTool 夹具，不访问真实端点（模式同 test_documents / test_mol_detect_tool）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2
import pymupdf
import pytest
from pydantic import BaseModel

if TYPE_CHECKING:
    pass

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.documents.molecular import (
    MOL_STATUS_DONE,
    MOL_STATUS_FAILED,
    MOL_STATUS_NONE,
    MOL_STATUS_RUNNING,
    MolecularService,
    _collect_figures,
)
from drugpaper.services import Services
from drugpaper.tools.protocol import ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF = b"%PDF-1.4\n%unit test pdf\n%%EOF\n"


def _make_jpeg(width: int = 64, height: int = 48, seed: int = 0) -> bytes:
    """确定性渐变图（seed 控制亮度）：保证不同区域裁出的子图内容互不相同。

    内容寻址存储下，相同字节 → 相同 ref（去重）；测试需要区分分子子图，必须
    保证每个 bbox 区域的像素内容不同（渐变横向铺开，任意两个不重叠 bbox 必不同）。
    """
    row = bytearray()
    for x in range(width):
        row.extend([(x * 4 + seed) % 256] * 3)  # 横向渐变（RGB 同值灰度）
    samples = bytes(row) * height
    pix = pymupdf.Pixmap(pymupdf.csRGB, width, height, samples, False)  # type: ignore[no-untyped-call]
    return pix.tobytes("jpg")  # type: ignore[no-untyped-call]


JPEG_BYTES = _make_jpeg(seed=0)
JPEG2_BYTES = _make_jpeg(seed=64)  # 不同字节：内容寻址下相同字节会去重为同一 ref
# 两个互不重叠的 bbox（64×48 图内）
BBOX0 = [4.0, 4.0, 30.0, 40.0]
BBOX1 = [34.0, 4.0, 60.0, 40.0]

YOLO_URL = "http://yolo.test:8015"
MOLPARSER_URL = "http://molparser.test:8003"


# ---------------------------------------------------------------- 假服务与夹具


class FakeMolServices:
    """按 URL 分发的假 YOLO / MolParser（共用一个 MockTransport）。

    ``imgs`` 注册 ``ref → 图字节``；handler 从 multipart 请求体中解析出全部文件字节，
    与 ``imgs`` 反查（同一图两测试不会用相同字节，ref 唯一）：
    - detect：单文件，取其 ref 查 ``per_ref``（未登记 → 空检测）
    - recognize：多文件，按 multipart 中出现顺序映射 ``input_index``，逐个查 ``esmi_map``
    """

    def __init__(
        self,
        per_ref: dict[str, dict[str, Any]] | None = None,
        esmi_map: dict[str, str] | None = None,
        *,
        detect_status: int = 200,
        recognize_status: int = 200,
    ) -> None:
        self.per_ref = per_ref or {}
        self.esmi_map = esmi_map or {}
        self.detect_status = detect_status
        self.recognize_status = recognize_status
        self.detect_errors: dict[str, int] = {}  # ref → HTTP 状态（per-ref 检测失败）
        self.detect_requests: list[httpx2.Request] = []
        self.recognize_requests: list[httpx2.Request] = []
        self.imgs: dict[str, bytes] = {}

    def register(self, ref: str, image: bytes) -> None:
        self.imgs[ref] = image

    # ---- multipart 解析：提取全部文件部分的字节（按出现顺序）

    @staticmethod
    def _multipart_files(request: httpx2.Request) -> list[bytes]:
        body = request.content
        ctype = request.headers.get("content-type", "")
        boundary = ctype.split("boundary=")[-1].strip().strip('"').encode() if "boundary=" in ctype else None
        if not boundary:
            return []
        files: list[bytes] = []
        for part in body.split(b"--" + boundary):
            # 每部分：头（含 name/filename 的 Content-Disposition）+ 空行 + 内容
            if b"filename=" not in part:
                continue
            segments = part.split(b"\r\n\r\n", 1)
            if len(segments) != 2:
                continue
            content = segments[1]
            # 尾部 boundary 前的 \r\n 属于分隔符
            if content.endswith(b"\r\n"):
                content = content[:-2]
            files.append(content)
        return files

    def _refs_from_files(self, request: httpx2.Request) -> list[str]:
        """multipart 文件字节 → blob_ref 列表（按上传顺序）。

        内容寻址：ref = sha256(字节)，与 BlobStore 的 blob_ref 生成规则一致——
        无需预先 register 每个子图，裁剪产物按字节哈希即可与 esmi_map 对上。
        先反查 imgs（detect 场景图表已 register），未命中再按字节哈希。
        """
        by_bytes = {img: ref for ref, img in self.imgs.items()}
        refs: list[str] = []
        for content in self._multipart_files(request):
            ref = by_bytes.get(content)
            if ref is None:
                import hashlib

                ref = hashlib.sha256(content).hexdigest()
            refs.append(ref)
        return refs

    def transport(self) -> httpx2.MockTransport:
        fake = self

        def handler(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "yolo.test":
                fake.detect_requests.append(request)
                if fake.detect_status != 200:
                    return httpx2.Response(fake.detect_status, json={"detail": "yolo unavailable"})
                refs = fake._refs_from_files(request)
                ref = refs[0] if refs else None
                if ref is not None and ref in fake.detect_errors:
                    return httpx2.Response(fake.detect_errors[ref], json={"detail": "figure detect failed"})
                body = fake.per_ref.get(ref) if ref else None
                if body is None:
                    body = {"width": 64, "height": 48, "detections": []}
                return httpx2.Response(200, json=body)
            if request.url.host == "molparser.test":
                fake.recognize_requests.append(request)
                if fake.recognize_status != 200:
                    return httpx2.Response(fake.recognize_status, json={"detail": "gpu oom"})
                refs = fake._refs_from_files(request)
                results = []
                for i, ref in enumerate(refs):
                    esmi = fake.esmi_map.get(ref)
                    if esmi is not None:
                        results.append(
                            {
                                "input_index": i,
                                "esmi": esmi,
                                "smi": esmi,
                                "markush": False,
                                "sru": False,
                                "groups": "",
                            }
                        )
                return httpx2.Response(200, json={"results": results})
            return httpx2.Response(404, text="not found")

        return httpx2.MockTransport(handler)


class ParseArgs(BaseModel):
    pdf_blob_ref: str
    filename: str = "document.pdf"
    timeout_s: float | None = None


class FakeParseTool:
    """mineru_parse 替身：产物只含 merged_images/ 图表（供分子流水线拾取）。"""

    def __init__(self, files: list[dict[str, Any]]) -> None:
        self.files = files
        self.registry = ToolRegistry([])

        @tool("mineru_parse", "fake", timeout_s=10)
        async def _run(ctx: ToolContext, args: ParseArgs) -> ToolResult:
            return ToolResult(
                ok=True,
                data={"task_id": "task-fake", "files": files},
                refs=[f["blob_ref"] for f in files if isinstance(f.get("blob_ref"), str)],
            )

        self.registry.register(_run)


def _settings(
    tmp_path: Path,
    *,
    yolo: str = YOLO_URL,
    molparser: str = MOLPARSER_URL,
    documents_root: Path | None = None,
) -> Settings:
    # 注：带 validation_alias 的字段（YOLO_URL / MOLPARSER_URL / MINERU_URL / S3_* 等）
    # 在 init 时必须用 alias 名传参（字段名会被忽略）；_env_file=None 隔离本机 .env。
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        documents_root=documents_root,
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        models_config_path=ROOT / "config/models.yaml",
        YOLO_URL=yolo,
        MOLPARSER_URL=molparser,
    )


async def _services(
    tmp_path: Path,
    fake_mol: FakeMolServices,
    files: list[dict[str, Any]],
    *,
    yolo: str = YOLO_URL,
    molparser: str = MOLPARSER_URL,
    documents_root: Path | None = None,
) -> Services:
    sv = Services.from_settings(
        _settings(tmp_path, yolo=yolo, molparser=molparser, documents_root=documents_root)
    )
    await sv.db.create_all()
    # Settings 配了 documents_root 时 Services.documents_for() 自动生效（DocumentService
    # 删除清理与 MolecularService 视图写共用同一视图根）；未配时分子视图也不写。
    sv._molecular = MolecularService(
        sv.db,
        sv.store_for,
        sv.settings,
        documents_for=sv.documents_for,  # 未配 documents_root 时为 None → 分子视图不写
        transport=fake_mol.transport(),
    )
    sv._skills = type("Bundle", (), {"tools": FakeParseTool(files).registry, "models": _FakeModels()})()  # type: ignore[assignment]
    return sv


class _FakeModels:
    async def aclose(self) -> None:
        return None


async def _seed_parsed_document(
    services: Services, files: list[dict[str, Any]], *, user_id: str = "default"
) -> str:
    """直接构造一个 parsed 文档（跳过上传+解析全流程，只准备分子流水线要的状态）。"""
    from drugpaper.domain.ids import new_id
    from drugpaper.persistence.models import DocumentRow

    async with services.db.session(user_id) as s:
        row = DocumentRow(
            id=new_id("doc"),
            user_id=user_id,
            filename="paper.pdf",
            pdf_blob_ref="0" * 64,
            sha256="0" * 64,
            bytes=len(PDF),
            status="parsed",
            parse_result={"task_id": "t", "files": files},
            molecular_status=MOL_STATUS_NONE,
        )
        s.add(row)
        return row.id


async def _wait_molecular(http: httpx2.AsyncClient, doc_id: str, max_wait_s: float = 5.0) -> dict[str, Any]:
    for _ in range(int(max_wait_s / 0.02)):
        body = (await http.get(f"/api/v1/documents/{doc_id}/molecules")).json()
        if body["molecular_status"] in (MOL_STATUS_DONE, MOL_STATUS_FAILED):
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"分子流水线未在 {max_wait_s}s 内结束，最后状态：{body['molecular_status']}")


def _figure_files(refs: list[str]) -> list[dict[str, Any]]:
    """构造 parse_result.files[]：每 ref 一张 merged_images/ 图 + 一条干扰文本条目。"""
    files: list[dict[str, Any]] = [
        {"path": "auto/full.md", "blob_ref": "f" * 64, "bytes": 1, "content_type": "text/markdown"},
        {"path": "images/crop.jpg", "blob_ref": "e" * 64, "bytes": 1, "content_type": "image/jpeg"},
    ]
    for i, ref in enumerate(refs):
        files.append(
            {
                "path": f"merged_images/fig{i}.jpg",
                "blob_ref": ref,
                "bytes": len(JPEG_BYTES),
                "content_type": "image/jpeg",
            }
        )
    return files


# ---------------------------------------------------------------- 纯函数


def test_collect_figures_filters_and_sorts() -> None:
    files = [
        {"path": "merged_images/b.jpg", "blob_ref": "b" * 64, "content_type": "image/jpeg"},
        {"path": "merged_images/a.jpg", "blob_ref": "a" * 64, "content_type": "image/png"},
        {"path": "merged_images/c.txt", "blob_ref": "c" * 64, "content_type": "text/plain"},
        {"path": "images/d.jpg", "blob_ref": "d" * 64, "content_type": "image/jpeg"},
        {"path": "merged_images/no-ref.jpg", "content_type": "image/jpeg"},
        "not-a-dict",
    ]
    figures = _collect_figures({"files": files})
    assert [f["path"] for f in figures] == ["merged_images/a.jpg", "merged_images/b.jpg"]
    assert [f["index"] for f in figures] == [0, 1]
    assert figures[0]["blob_ref"] == "a" * 64
    assert _collect_figures(None) == []
    assert _collect_figures({"files": "not-list"}) == []


# ---------------------------------------------------------------- 完整链路


async def test_full_pipeline_two_figures(tmp_path: Path) -> None:
    """2 图（2 分子 / 0 分子）→ done；树结构逐字段断言。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig1_ref = await store.put(JPEG_BYTES)
    fig2_ref = await store.put(JPEG2_BYTES)  # 不同字节：内容寻址下相同字节会去重为同一 ref
    await sv_store.aclose()

    fig1_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0625, 0.0833, 0.40625, 0.75],
            },
            {
                "index": 1,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.93,
                "bbox_xyxy": BBOX1,
                "bbox_xywh_normalized": [0.53125, 0.0833, 0.40625, 0.75],
            },
        ],
    }
    fake = FakeMolServices(per_ref={fig1_ref: fig1_detect}, esmi_map={})  # esmi 为空 → 全 detect_only
    files = _figure_files([fig1_ref, fig2_ref])
    fake.register(fig1_ref, JPEG_BYTES)
    fake.register(fig2_ref, JPEG2_BYTES)

    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()

        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_DONE
        assert info["progress"] == {"figures_done": 2, "figures_total": 2}
        tree = info["result"]
        assert tree["figure_count"] == 2
        assert tree["molecule_count"] == 2
        figures = {f["img_path"]: f for f in tree["figures"]}
        assert set(figures) == {"merged_images/fig0.jpg", "merged_images/fig1.jpg"}

        fig0 = figures["merged_images/fig0.jpg"]
        assert fig0["status"] == "processed"
        assert fig0["molecule_count"] == 2
        assert fig0["width"] == 64 and fig0["height"] == 48
        m0, m1 = fig0["molecules"]
        assert [m0["index"], m1["index"]] == [0, 1]
        assert m0["bbox"] == BBOX0 and m1["bbox"] == BBOX1  # bbox 原值透传
        assert m0["confidence"] == 0.95
        assert m0["crop_blob_ref"] is not None  # 裁剪子图已写回
        # 识别结果未登记 esmi → 两条识别响应 results 为空 → detect_only
        assert m0["status"] == "detect_only"
        assert m0["smi"] is None and m0["esmi"] is None
        assert m0["crop_blob_ref"] is not None

        # 空图（0 分子）是显式结果
        fig1 = figures["merged_images/fig1.jpg"]
        assert fig1["status"] == "processed"
        assert fig1["molecules"] == []
        assert fig1["molecule_count"] == 0
    finally:
        await sv.aclose()


async def test_recognized_molecules_full_fields(tmp_path: Path) -> None:
    """有识别结果：分子 status=recognized、结构字段来自识别响应。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    # 预计算裁剪子图 refs：跑一次真实 crop（同一确定性图）
    from drugpaper.tools.crop import crop_image_regions_tool
    from drugpaper.tools.protocol import ToolContext as TC

    crop = crop_image_regions_tool(lambda _u: store)
    ctx = TC(run_id="r", trace_id="t", user_id="default")
    crop_result = await crop.run(
        ctx,
        crop.spec.input_model(
            blob_ref=fig_ref,
            regions=[
                {"bbox": BBOX0, "label": "mol-0"},
                {"bbox": BBOX1, "label": "mol-1"},
            ],
        ),
    )
    assert crop_result.ok, crop_result.error
    crop_refs = [r["blob_ref"] for r in crop_result.data["regions"]]  # type: ignore[index]

    fig_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0] * 4,
            },
            {
                "index": 1,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.93,
                "bbox_xyxy": BBOX1,
                "bbox_xywh_normalized": [0.0] * 4,
            },
        ],
    }
    fake = FakeMolServices(
        per_ref={fig_ref: fig_detect},
        esmi_map={crop_refs[0]: "CCO", crop_refs[1]: "c1ccccc1"},
    )
    fake.register(fig_ref, JPEG_BYTES)

    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()

        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_DONE
        mols = info["result"]["figures"][0]["molecules"]
        assert [m["status"] for m in mols] == ["recognized", "recognized"]
        assert mols[0]["smi"] == "CCO" and mols[0]["esmi"] == "CCO"
        assert mols[1]["smi"] == "c1ccccc1"
        assert mols[0]["markush"] is False
        assert mols[0]["error"] is None
        assert mols[0]["crop_blob_ref"] == crop_refs[0]
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 失败路径


async def test_detect_failure_per_figure(tmp_path: Path) -> None:
    """单图检测失败：figure failed + error，其余图正常，整体 done。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig1 = await store.put(JPEG_BYTES)
    fig2 = await store.put(JPEG2_BYTES)
    await sv_store.aclose()

    # fig1 检测 500，fig2 正常空检测（per-ref 错误：detect_errors 显式按 ref 报错）
    fake = FakeMolServices(per_ref={fig2: {"width": 64, "height": 48, "detections": []}})
    fake.detect_errors = {fig1: 500}
    fake.register(fig1, JPEG_BYTES)
    fake.register(fig2, JPEG2_BYTES)
    files = _figure_files([fig1, fig2])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        # fig1 failed 但 fig2 processed → 整体 done（≥1 图 processed）
        assert info["molecular_status"] == MOL_STATUS_DONE
        by_path = {f["img_path"]: f for f in info["result"]["figures"]}
        failed_fig = by_path["merged_images/fig0.jpg"]
        assert failed_fig["status"] == "failed"
        assert "HTTP 500" in (failed_fig["error"] or "")
        assert failed_fig["molecules"] == []
        assert by_path["merged_images/fig1.jpg"]["status"] == "processed"
    finally:
        await sv.aclose()


async def test_detect_http_error_fails_figure_only(tmp_path: Path) -> None:
    """YOLO 全局 500：全部图 failed → 整体 failed + molecular_error。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig1 = await store.put(JPEG_BYTES)
    fig2 = await store.put(JPEG2_BYTES)
    await sv_store.aclose()

    fake = FakeMolServices(detect_status=500)
    fake.register(fig1, JPEG_BYTES)
    fake.register(fig2, JPEG2_BYTES)
    files = _figure_files([fig1, fig2])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_FAILED
        assert info["molecular_error"] == "全部图表处理失败"
        assert all(f["status"] == "failed" for f in info["result"]["figures"])
        # 失败图仍占位（不变量：一张不漏）
        assert info["result"]["figure_count"] == 2
    finally:
        await sv.aclose()


async def test_recognize_http_error_yields_detect_only(tmp_path: Path) -> None:
    """识别整批 HTTP 500 → 每分子 detect_only + crop_blob_ref 保留。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fig_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0] * 4,
            },
        ],
    }
    fake = FakeMolServices(per_ref={fig_ref: fig_detect}, recognize_status=500)
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_DONE
        m0 = info["result"]["figures"][0]["molecules"][0]
        assert m0["status"] == "detect_only"
        assert m0["crop_blob_ref"] is not None  # 裁剪保留
        assert m0["smi"] is None
        assert "识别失败" in (m0["error"] or "")
    finally:
        await sv.aclose()


async def test_recognize_missing_entry_yields_detect_only(tmp_path: Path) -> None:
    """ok=true 但服务端漏掉某个子图结果（无对应 input_index 条目）→ 该分子 detect_only。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fig_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0] * 4,
            },
            {
                "index": 1,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.9,
                "bbox_xyxy": BBOX1,
                "bbox_xywh_normalized": [0.0] * 4,
            },
        ],
    }
    # 只为 bbox0 对应子图登记 esmi；bbox1 的子图在识别响应中被漏掉
    from drugpaper.tools.crop import crop_image_regions_tool
    from drugpaper.tools.protocol import ToolContext as TC

    crop = crop_image_regions_tool(lambda _u: store)
    ctx = TC(run_id="r", trace_id="t", user_id="default")
    crop_result = await crop.run(
        ctx,
        crop.spec.input_model(
            blob_ref=fig_ref,
            regions=[{"bbox": BBOX0, "label": "mol-0"}, {"bbox": BBOX1, "label": "mol-1"}],
        ),
    )
    crop_refs = [r["blob_ref"] for r in crop_result.data["regions"]]  # type: ignore[index]

    fake = FakeMolServices(per_ref={fig_ref: fig_detect}, esmi_map={crop_refs[0]: "CCO"})
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        mols = info["result"]["figures"][0]["molecules"]
        assert mols[0]["status"] == "recognized"
        assert mols[1]["status"] == "detect_only"
        assert "服务未返回该子图" in (mols[1]["error"] or "")
    finally:
        await sv.aclose()


async def test_batching_over_16_molecules(tmp_path: Path) -> None:
    """17 分子 → 2 批识别调用，结果按序对位映射。"""
    # 64×48 图内放不下 17 个不重叠 bbox：用大图
    big = _make_jpeg(width=340, height=480)
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(big)
    await sv_store.aclose()

    detections = []
    for i in range(17):
        x0 = 2 + (i % 17) * 18
        y0 = 2 + (i // 17) * 200
        detections.append(
            {
                "index": i,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.9,
                "bbox_xyxy": [float(x0), float(y0), float(x0 + 16), float(y0 + 16)],
                "bbox_xywh_normalized": [0.0] * 4,
            }
        )
    fig_detect = {"width": 340, "height": 480, "detections": detections}

    # 全部子图 esmi 相同映射不了；用 ref→序号不可行（refs 内容寻址）。
    # 简化：esmi_map 为空 → 全 detect_only，但断言 recognize 请求次数 = 2 批
    fake = FakeMolServices(per_ref={fig_ref: fig_detect})
    fake.register(fig_ref, big)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        assert len(fake.recognize_requests) == 2  # 17 = 16 + 1
        info = await mol.result(doc_id, user_id="default")
        mols = info["result"]["figures"][0]["molecules"]
        assert len(mols) == 17
        assert [m["index"] for m in mols] == list(range(17))
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 状态机与触发


async def test_unconfigured_stays_none(tmp_path: Path) -> None:
    """YOLO / MolParser 任一未配置 → 自动触发保持 none，不 spawn；rerun 显式 409。"""
    from drugpaper.documents.service import DocumentError

    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fake = FakeMolServices()
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files, yolo="", molparser=MOLPARSER_URL)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        row = await mol.trigger(doc_id, user_id="default")  # 自动路径：静默跳过
        assert row.molecular_status == MOL_STATUS_NONE
        assert not mol._running and not mol._tasks
        with pytest.raises(DocumentError) as exc_info:
            await mol.rerun(doc_id, user_id="default")  # 手动路径：显式 409
        assert exc_info.value.status == 409
        assert exc_info.value.code == "MOLECULAR_SERVICES_UNCONFIGURED"
    finally:
        await sv.aclose()


async def test_trigger_and_rerun_mutex(tmp_path: Path) -> None:
    """rerun 触发流水线；running 中再 rerun → 409 ALREADY_RUNNING。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fake = FakeMolServices()  # 空检测 → 立即完成
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        row = await mol.rerun(doc_id, user_id="default")
        assert row.molecular_status == MOL_STATUS_RUNNING
        assert doc_id in mol._running
        from drugpaper.documents.service import DocumentError

        with pytest.raises(DocumentError) as exc_info:
            await mol.rerun(doc_id, user_id="default")
        assert exc_info.value.code == "ALREADY_RUNNING"
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_DONE
    finally:
        await sv.aclose()


async def test_start_parse_resets_molecular(tmp_path: Path) -> None:
    """start_parse 重置五列；解析成功后自动触发分子流水线（端到端）。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    files = _figure_files([fig_ref])
    fake = FakeMolServices(per_ref={fig_ref: {"width": 64, "height": 48, "detections": []}})
    fake.register(fig_ref, JPEG_BYTES)
    sv = await _services(tmp_path, fake, files)
    try:
        # 直接落一个带旧分子结果的 parsed 文档
        doc_id = await _seed_parsed_document(sv, files)
        from drugpaper.persistence.models import DocumentRow

        async with sv.db.session("default") as s:
            row = await s.get(DocumentRow, doc_id)
            assert row is not None
            row.molecular_status = MOL_STATUS_DONE
            row.molecular_result = {"version": 1, "figures": [{"old": True}]}
        # start_parse 重置
        await sv.documents().start_parse(doc_id, user_id="default")
        row = await sv.documents().get(doc_id, user_id="default")
        assert row.molecular_status == MOL_STATUS_NONE
        assert row.molecular_result is None
        # 等解析完成（FakeParseTool 立即成功）→ 自动触发分子流水线
        for _ in range(250):
            row = await sv.documents().get(doc_id, user_id="default")
            if row.status == "parsed" and row.molecular_status in (MOL_STATUS_DONE, MOL_STATUS_FAILED):
                break
            await asyncio.sleep(0.02)
        assert row.status == "parsed"
        assert row.molecular_status == MOL_STATUS_DONE
        assert row.molecular_result is not None
        assert row.molecular_result["figure_count"] == 1
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- API


async def test_molecules_api_contract(tmp_path: Path) -> None:
    """GET 各状态响应、rerun 202/409、跨用户 404、错误体一致。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fake = FakeMolServices(per_ref={fig_ref: {"width": 64, "height": 48, "detections": []}})
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        app = create_app(services=sv)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http:
            doc_id = await _seed_parsed_document(sv, files)

            # none 状态：200 result=null
            r = await http.get(f"/api/v1/documents/{doc_id}/molecules")
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["molecular_status"] == MOL_STATUS_NONE
            assert body["result"] is None
            assert body["progress"] == {"figures_done": 0, "figures_total": 1}

            # rerun → 202
            r = await http.post(f"/api/v1/documents/{doc_id}/molecules/rerun")
            assert r.status_code == 202, r.text
            assert r.json()["molecular_status"] == MOL_STATUS_RUNNING

            # 轮询至 done
            body = await _wait_molecular(http, doc_id)
            assert body["molecular_status"] == MOL_STATUS_DONE
            assert body["result"]["figure_count"] == 1

            # 不存在 → 404（错误体格式与既有端点一致）
            r = await http.get("/api/v1/documents/doc_missing/molecules")
            assert r.status_code == 404
            assert r.json()["error"]["code"] == "NOT_FOUND"

            # 未解析文档 → 409 NOT_PARSED
            from drugpaper.domain.ids import new_id
            from drugpaper.persistence.models import DocumentRow

            async with sv.db.session("default") as s:
                s.add(
                    DocumentRow(
                        id=new_id("doc"),
                        user_id="default",
                        filename="up.pdf",
                        pdf_blob_ref="9" * 64,
                        sha256="9" * 64,
                        bytes=1,
                        status="uploaded",
                    )
                )
            docs = (await http.get("/api/v1/documents")).json()["documents"]
            uploaded_id = [d for d in docs if d["status"] == "uploaded"][0]["id"]
            r = await http.get(f"/api/v1/documents/{uploaded_id}/molecules")
            assert r.status_code == 409
            assert r.json()["error"]["code"] == "NOT_PARSED"
            r = await http.post(f"/api/v1/documents/{uploaded_id}/molecules/rerun")
            assert r.status_code == 409
            assert r.json()["error"]["code"] == "NOT_PARSED"
    finally:
        await sv.aclose()


async def test_documents_to_dict_has_molecular_fields(tmp_path: Path) -> None:
    """GET /documents 响应含 molecular_status / molecular_error（前端轮询依赖）。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    files = _figure_files([fig_ref])
    fake = FakeMolServices()
    fake.register(fig_ref, JPEG_BYTES)
    sv = await _services(tmp_path, fake, files)
    try:
        app = create_app(services=sv)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://t") as http:
            doc_id = await _seed_parsed_document(sv, files)
            r = await http.get(f"/api/v1/documents/{doc_id}")
            assert r.status_code == 200
            body = r.json()
            assert "molecular_status" in body
            assert body["molecular_status"] == MOL_STATUS_NONE
            assert "molecular_error" in body
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- Settings 别名兼容


def test_settings_molparser_alias_compat(tmp_path: Path) -> None:
    """MOLPARSER_URL 与 MOLPARSER_BASE_URL 两种命名均可读入（.env 旧名兼容）。"""
    import os

    old_url = os.environ.pop("MOLPARSER_URL", None)
    old_base = os.environ.pop("MOLPARSER_BASE_URL", None)
    try:
        s = Settings(_env_file=None, MOLPARSER_BASE_URL="http://legacy:8003")  # type: ignore[call-arg]
        assert s.molparser_base_url == "http://legacy:8003"
        s2 = Settings(_env_file=None, MOLPARSER_URL="http://canonical:8003")  # type: ignore[call-arg]
        assert s2.molparser_base_url == "http://canonical:8003"
    finally:
        for k, v in (("MOLPARSER_URL", old_url), ("MOLPARSER_BASE_URL", old_base)):
            if v is not None:
                os.environ[k] = v


# ---------------------------------------------------------------- 删除清理


async def test_delete_cleans_crop_blobs(tmp_path: Path) -> None:
    """删除文档时清分子裁剪子图 blob（molecular_blob_refs 参与 refs/shared 计算）。"""
    from drugpaper.documents.service import molecular_blob_refs

    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fig_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0] * 4,
            },
        ],
    }
    fake = FakeMolServices(per_ref={fig_ref: fig_detect}, recognize_status=500)
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        m0 = info["result"]["figures"][0]["molecules"][0]
        crop_ref = m0["crop_blob_ref"]
        assert crop_ref is not None
        assert await store.exists(crop_ref)

        # 纯函数：树中提取 crop refs
        assert molecular_blob_refs(info["result"]) == [crop_ref]

        # 删除文档：crop blob 一并清理
        removed = await sv.documents().delete(doc_id, user_id="default")
        assert removed >= 1
        assert not await store.exists(crop_ref)
        assert not await store.exists(fig_ref)
    finally:
        await sv.aclose()


# ---------------------------------------------------------------- 分子子图目录视图


async def test_molecular_crops_written_to_directory_view(tmp_path: Path) -> None:
    """裁剪子图写入目录视图：documents/{user}/{sha16}/molecules/{图名}_mol{N}.jpg。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fig_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0] * 4,
            },
            {
                "index": 1,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.93,
                "bbox_xyxy": BBOX1,
                "bbox_xywh_normalized": [0.0] * 4,
            },
        ],
    }
    fake = FakeMolServices(per_ref={fig_ref: fig_detect})
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    # _seed_parsed_document 用 sha256="0"*64 → 视图目录 = 0000000000000000
    sv = await _services(tmp_path, fake, files, documents_root=tmp_path / "docs")
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_DONE

        # 视图目录：molecules/{图名}_mol{N}.jpg + 终态快照 result.json
        sha16 = "0" * 16
        view_dir = tmp_path / "docs" / "default" / sha16 / "molecules"
        assert view_dir.is_dir()
        names = sorted(p.name for p in view_dir.iterdir())
        assert names == ["fig0_mol0.jpg", "fig0_mol1.jpg", "result.json"]
        mols = info["result"]["figures"][0]["molecules"]
        for m in mols:
            p = view_dir / f"fig0_mol{m['index']}.jpg"
            assert p.read_bytes() == await store.get(m["crop_blob_ref"])

        # index.json 追加 kind=molecular 账本（path → blob_ref）
        import orjson

        index = orjson.loads((tmp_path / "docs" / "default" / sha16 / "index.json").read_bytes())
        mol_records = [r for r in index if r.get("kind") == "molecular"]
        assert len(mol_records) == 1
        rec = mol_records[0]
        assert rec["figure_index"] == 0 and rec["img_path"] == "merged_images/fig0.jpg"
        assert {e["path"] for e in rec["files"]} == {"molecules/fig0_mol0.jpg", "molecules/fig0_mol1.jpg"}
        for e in rec["files"]:
            assert e["blob_ref"] == next(m["crop_blob_ref"] for m in mols if f"mol{m['index']}." in e["path"])

        # index.json 追加 kind=molecular 账本（path → blob_ref）
        import orjson

        index = orjson.loads((tmp_path / "docs" / "default" / sha16 / "index.json").read_bytes())
        mol_records = [r for r in index if r.get("kind") == "molecular"]
        assert len(mol_records) == 1
        rec = mol_records[0]
        assert rec["figure_index"] == 0 and rec["img_path"] == "merged_images/fig0.jpg"
        assert {e["path"] for e in rec["files"]} == {"molecules/fig0_mol0.jpg", "molecules/fig0_mol1.jpg"}
        for e in rec["files"]:
            assert e["blob_ref"] == next(m["crop_blob_ref"] for m in mols if f"mol{m['index']}." in e["path"])

        # 终态快照 molecules/result.json：与 GET /molecules 响应同构（自包含状态）
        snapshot = orjson.loads((view_dir / "result.json").read_bytes())
        assert snapshot["document_id"] == doc_id
        assert snapshot["molecular_status"] == MOL_STATUS_DONE
        assert snapshot["molecular_error"] is None
        assert snapshot["result"]["figure_count"] == 1
        assert snapshot["result"]["figures"] == info["result"]["figures"]

        # 删除文档：视图整目录（含 molecules/）一并清理
        await sv.documents().delete(doc_id, user_id="default")
        assert not (tmp_path / "docs" / "default" / sha16).exists()
    finally:
        await sv.aclose()


async def test_molecular_view_write_failure_does_not_block(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """视图写失败（非权威）只记 warning：流水线照常 done，权威树完整。"""
    import logging

    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fig_detect = {
        "width": 64,
        "height": 48,
        "detections": [
            {
                "index": 0,
                "class_id": 0,
                "class_name": "molecule",
                "confidence": 0.95,
                "bbox_xyxy": BBOX0,
                "bbox_xywh_normalized": [0.0] * 4,
            },
        ],
    }
    fake = FakeMolServices(per_ref={fig_ref: fig_detect})
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)

    # 注入一个 write 必失败的目录视图
    class _BrokenView:
        def describe(self, doc_id: str) -> str:
            return "broken"

        async def write(self, doc_id: str, rel_path: str, data: bytes) -> str:
            raise RuntimeError("view backend down")

        async def append_index(self, doc_id: str, record: dict[str, Any]) -> None:
            raise RuntimeError("view backend down")

        async def delete_doc(self, doc_id: str) -> int:
            return 0

    sv.molecular()._documents_for = lambda user_id: _BrokenView()  # type: ignore[assignment]
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        with caplog.at_level(logging.WARNING, logger="drugpaper.documents.molecular"):
            await mol.rerun(doc_id, user_id="default")
            await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        # 权威树不受视图失败影响
        assert info["molecular_status"] == MOL_STATUS_DONE
        m0 = info["result"]["figures"][0]["molecules"][0]
        assert m0["crop_blob_ref"] is not None
        # 失败记了 warning（辅助功能降级必须可见，AGENTS.md §2.4）
        assert any("目录视图写入失败" in r.getMessage() for r in caplog.records)
    finally:
        await sv.aclose()


async def test_molecular_without_view_store_still_completes(tmp_path: Path) -> None:
    """未配置目录视图（documents_for=None）：不写任何视图文件，流水线正常 done。"""
    sv_store = Services.from_settings(_settings(tmp_path))
    store = sv_store.store_for("default")
    fig_ref = await store.put(JPEG_BYTES)
    await sv_store.aclose()

    fake = FakeMolServices(per_ref={fig_ref: {"width": 64, "height": 48, "detections": []}})
    fake.register(fig_ref, JPEG_BYTES)
    files = _figure_files([fig_ref])
    sv = await _services(tmp_path, fake, files)  # 不传 documents_root
    try:
        doc_id = await _seed_parsed_document(sv, files)
        mol = sv.molecular()
        await mol.rerun(doc_id, user_id="default")
        await mol.wait_idle()
        info = await mol.result(doc_id, user_id="default")
        assert info["molecular_status"] == MOL_STATUS_DONE
        assert not (tmp_path / "docs").exists()
    finally:
        await sv.aclose()
