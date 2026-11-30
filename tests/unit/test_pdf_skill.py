"""pdf_pages Skill：注册回放、真实渲染/拼接和显式失败路径。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pymupdf

from drugpaper.config.settings import Settings
from drugpaper.gateway.base import ToolCall
from drugpaper.persistence.db import Database
from drugpaper.services import Services
from drugpaper.skills.registry import SkillRegistry
from drugpaper.tools.protocol import ToolContext

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / "skills"
PDF_SKILL = SKILLS_ROOT / "pdf_pages"
FIXTURE = PDF_SKILL / "tests" / "fixtures" / "sample.pdf"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        blob_root=tmp_path / "blobs",
        # 单元测试不连真实 MinIO：显式关掉，覆盖 .env 里的 S3_ENDPOINT_URL
        s3_endpoint_url="",
        runs_dir=tmp_path / "runs",
        skills_root=SKILLS_ROOT,
        skills_watch_enabled=False,
        redis_url="",
        trace_jsonl=False,
        models_config_path=ROOT / "config/models.yaml",
    )


async def _invoke(
    bundle: Any,
    ctx: ToolContext,
    inputs: dict[str, object],
    *,
    target_ref: str = "doc_demo",
) -> Any:
    return await bundle.tools.invoke(
        ctx,
        ToolCall(
            id="call_pdf",
            name="pdf_pages",
            arguments={"target_ref": target_ref, "inputs": inputs},
        ),
        allowed={"pdf_pages"},
    )


async def test_pdf_skill_registers_with_deterministic_replay(tmp_path: Path) -> None:
    db = Database(f"sqlite:///{tmp_path / 'pdf.db'}")
    await db.create_all()
    try:
        registry = SkillRegistry(db, snapshot_root=tmp_path / "snapshots")
        row = await registry.register(PDF_SKILL, scope="system")
        assert row.status == "active"
        assert row.test_report == {
            "ok": True,
            "cases": [
                {"name": "render_pages", "ok": True},
                {"name": "stitch_pages", "ok": True},
            ],
        }
    finally:
        await db.dispose()


async def test_pdf_skill_renders_and_stitches_through_blob_store(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        bundle = await services.skills()
        assert "pdf_pages" in bundle.tools
        ref = await services.store.put(FIXTURE.read_bytes(), "application/pdf")
        ctx = ToolContext(run_id="run_pdf", trace_id="trace_pdf")

        rendered = await _invoke(
            bundle,
            ctx,
            {
                "pdf_blob_ref": ref,
                "operation": "render_pages",
                "pages": [1, 3],
                "dpi": 72,
                "max_side_px": 300,
            },
        )
        assert rendered.ok, rendered.error
        assert rendered.data is not None
        payload = rendered.data["artifacts"][0]["payload"]
        assert payload["operation"] == "render_pages"
        assert payload["source"] == {"pdf_blob_ref": ref, "page_count": 4}
        assert [item["page"] for item in payload["pages"]] == [1, 3]
        for item in payload["pages"]:
            data = await services.store.get(item["blob_ref"])
            assert data.startswith(b"\xff\xd8\xff")
            pix = pymupdf.Pixmap(data)
            assert (pix.width, pix.height) == (item["width"], item["height"])
            assert max(pix.width, pix.height) <= 300
            assert item["bytes"] == len(data)

        stitched = await _invoke(
            bundle,
            ctx,
            {
                "pdf_blob_ref": ref,
                "operation": "stitch_pages",
                "pages": [1, 2, 3, 4],
                "dpi": 72,
                "max_side_px": 300,
                "gap_px": 4,
            },
        )
        assert stitched.ok, stitched.error
        assert stitched.data is not None
        sheet = stitched.data["artifacts"][0]["payload"]["sheet"]
        assert sheet["pages"] == [1, 2, 3, 4]
        assert (sheet["columns"], sheet["rows"]) == (2, 2)
        # 每页 225×300，2×2 加 3 条 4px 间距（含画布边距）
        assert (sheet["width"], sheet["height"]) == (462, 612)
        sheet_data = await services.store.get(sheet["blob_ref"])
        assert sheet_data.startswith(b"\xff\xd8\xff")
        sheet_pix = pymupdf.Pixmap(sheet_data)
        assert (sheet_pix.width, sheet_pix.height) == (sheet["width"], sheet["height"])
        assert sheet["bytes"] == len(sheet_data)
    finally:
        await services.aclose()


async def test_pdf_skill_fails_explicitly(tmp_path: Path) -> None:
    services = Services.from_settings(_settings(tmp_path))
    await services.db.create_all()
    try:
        bundle = await services.skills()
        ref = await services.store.put(FIXTURE.read_bytes(), "application/pdf")
        ctx = ToolContext(run_id="run_pdf_fail", trace_id="trace_pdf_fail")

        out_of_range = await _invoke(
            bundle,
            ctx,
            {
                "pdf_blob_ref": ref,
                "operation": "render_pages",
                "pages": [99],
            },
        )
        assert out_of_range.ok is False
        assert "超出范围" in (out_of_range.error or "")

        too_many = await _invoke(
            bundle,
            ctx,
            {
                "pdf_blob_ref": ref,
                "operation": "stitch_pages",
                "pages": [1, 2, 3, 4, 5],
            },
        )
        assert too_many.ok is False
        assert "Schema" in (too_many.error or "")

        missing = await _invoke(
            bundle,
            ctx,
            {
                "pdf_blob_ref": "0" * 64,
                "operation": "render_pages",
                "pages": [1],
            },
        )
        assert missing.ok is False
        assert "不存在" in (missing.error or "")
    finally:
        await services.aclose()
