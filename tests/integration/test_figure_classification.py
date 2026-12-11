from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from drugpaper.documents.figure_classification.schemas import (
    CreateJob,
    FigureClassificationOutput,
    ListClassifications,
)
from drugpaper.documents.figure_classification.service import FigureClassificationService
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ChatResponse, Usage
from drugpaper.persistence.db import Database
from drugpaper.persistence.migrate import upgrade_async
from drugpaper.persistence.models import DocumentRow, RunRow
from drugpaper.storage.localfs import LocalFsBlobStore

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.integration
if not URL:
    pytest.skip("TEST_DATABASE_URL 未设置", allow_module_level=True)


class Model:
    async def chat(self, req, *, task="default"):
        await asyncio.sleep(0.1)
        return ChatResponse(
            parsed=FigureClassificationOutput(
                decision="classified",
                primary_category="Other",
                secondary_categories=[],
                mixed_content=False,
                confidence=0.9,
                visual_evidence=["plain chart"],
                caption_evidence=[],
                ambiguities=[],
                image_quality="adequate",
            ),
            model="pg-fake",
            usage=Usage(image_count=1),
        )


def service_for(db, root):
    async def provider():
        return Model(), {"pg_test": 1}

    return FigureClassificationService(db, lambda user: LocalFsBlobStore(root, user_id=user), provider)


def child(url, root, doc, mode, job_id, barrier, queue):
    async def run():
        db = Database(url)
        try:
            svc = service_for(db, Path(root))
            if mode == "create":
                return (await svc.create("default", doc, CreateJob(request_id="same-request")))["job_id"]
            while await svc.process_one(user="default", doc=doc, job_id=job_id):
                pass
            return "ok"
        finally:
            await db.dispose()

    try:
        barrier.wait(timeout=30)
        queue.put((True, asyncio.run(run())))
    except Exception as exc:
        queue.put((False, repr(exc)))


def processes(url, root, doc, mode, job_id=None):
    ctx = multiprocessing.get_context("spawn")
    queue, barrier = ctx.Queue(), ctx.Barrier(2)
    children = [
        ctx.Process(target=child, args=(url, str(root), doc, mode, job_id, barrier, queue)) for _ in range(2)
    ]
    try:
        for p in children:
            p.start()
        results = [queue.get(timeout=60) for _ in children]
        for p in children:
            p.join(timeout=20)
            assert p.exitcode == 0
        assert all(ok for ok, _ in results), results
        return [value for _, value in results]
    finally:
        for p in children:
            if p.is_alive():
                p.terminate()
            p.join(timeout=5)
        queue.close()


async def test_pg_multiprocess_idempotency_claim_and_restart(tmp_path):
    await upgrade_async(URL)
    db = Database(URL)
    doc = new_id("pgfigure")
    blobs = LocalFsBlobStore(tmp_path, user_id="default")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False)
    pix.clear_with(255)
    image = await blobs.put(pix.tobytes("png"), "image/png")
    raw = json.dumps(
        [
            {
                "page_idx": 0,
                "para_blocks": [
                    {
                        "type": "image_body",
                        "confirmed_index": i,
                        "bbox": [0, 0, 10, 10],
                        "merged_img_path": f"merged_images/{i}.png",
                        "caption_text": str(i),
                    }
                    for i in range(2)
                ],
            }
        ]
    ).encode()
    layout = await blobs.put(raw, "application/json")
    files = [
        {"path": "test_layout.json", "blob_ref": layout, "content_type": "application/json"},
        *[
            {"path": f"merged_images/{i}.png", "blob_ref": image, "content_type": "image/png"}
            for i in range(2)
        ],
    ]
    try:
        async with db.session() as s:
            s.add(
                DocumentRow(
                    id=doc,
                    user_id="default",
                    filename="test.pdf",
                    sha256=doc,
                    pdf_blob_ref="a" * 64,
                    bytes=100,
                    status="parsed",
                    parse_result={"files": files},
                )
            )
        jobs = await asyncio.to_thread(processes, URL, tmp_path, doc, "create")
        assert jobs[0] == jobs[1]
        await asyncio.to_thread(processes, URL, tmp_path, doc, "work", jobs[0])
        # New connection/service after both independent processes have exited.
        await db.dispose()
        db = Database(URL)
        svc = service_for(db, tmp_path)
        assert (await svc.job("default", doc, jobs[0]))["status"] == "completed"
        page = await svc.listing("default", doc, ListClassifications())
        assert len(page["items"]) == 2
        assert (await svc.inspect("default", doc, page["items"][0]["classification_id"]))["output"][
            "primary_category"
        ] == "Other"
        with pytest.raises(Exception, match="not found"):
            await svc.inspect("someone-else", doc, page["items"][0]["classification_id"])
        async with db.session() as s:
            traces = list(
                await s.scalars(
                    select(RunRow).where(RunRow.scope_id == doc, RunRow.component == "figure_classification")
                )
            )
            assert len(traces) == 2  # no duplicate model call from claim contention
    finally:
        async with db.session() as s:
            row = await s.get(DocumentRow, doc)
            if row:
                await s.delete(row)
        await db.dispose()
