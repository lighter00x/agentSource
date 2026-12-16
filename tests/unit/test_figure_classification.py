from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import httpx
import pymupdf
import pytest
from pydantic import ValidationError
from sqlalchemy import event, select, update

from drugpaper.api.app import create_app
from drugpaper.config.settings import Settings
from drugpaper.documents.figure_classification.schemas import (
    ClassificationError,
    CreateJob,
    FigureClassificationOutput,
    ListClassifications,
)
from drugpaper.documents.figure_classification.service import FigureClassificationService
from drugpaper.documents.figure_classification.targets import collect_targets
from drugpaper.documents.figure_classification.tools import classification_tools
from drugpaper.gateway.base import ChatResponse, ToolCall, Usage
from drugpaper.persistence.db import Database
from drugpaper.persistence.migrate import downgrade_async, upgrade_async
from drugpaper.persistence.models import (
    DocumentRow,
    utcnow,
)
from drugpaper.persistence.models import (
    FigureClassificationItemRow as Item,
)
from drugpaper.persistence.models import (
    FigureClassificationJobRow as Job,
)
from drugpaper.persistence.models import (
    FigureClassificationResultRow as Result,
)
from drugpaper.services import Services
from drugpaper.storage.localfs import LocalFsBlobStore
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry

OUTPUT = dict(
    decision="classified",
    primary_category="Reported_Structures",
    secondary_categories=[],
    mixed_content=False,
    confidence=0.95,
    visual_evidence=["Two static molecules"],
    caption_evidence=[],
    ambiguities=[],
    image_quality="adequate",
)


class FakeModel:
    def __init__(self):
        self.calls = 0
        self.error = False
        self.wait = None
        self.entered = asyncio.Event()

    async def chat(self, req, *, task="default"):
        assert task == "figure_classification"
        assert req.response_schema is FigureClassificationOutput
        assert req.messages[-1].content[-1].data_b64
        self.calls += 1
        self.entered.set()
        if self.wait:
            await self.wait.wait()
        if self.error:
            raise RuntimeError("model unavailable")
        return ChatResponse(
            parsed=FigureClassificationOutput(**OUTPUT), model="fake-vlm", usage=Usage(image_count=1)
        )


async def seed(db, blobs, doc="doc", user="default"):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
    pix.clear_with(255)
    image = await blobs.put(pix.tobytes("png"), "image/png")
    layout = [
        {
            "page_idx": 0,
            "para_blocks": [
                {
                    "type": "image_body",
                    "confirmed_index": None,
                    "belong_to": 7,
                    "bbox": [0, 0, 1, 1],
                    "img_path": "images/child.png",
                },
                {
                    "type": "image_body",
                    "confirmed_index": 7,
                    "bbox": [0, 0, 20, 20],
                    "merged_img_path": "merged_images/a.png",
                    "caption_text": "Static structures",
                },
                {
                    "type": "table_body",
                    "confirmed_index": 9,
                    "bbox": [0, 30, 20, 50],
                    "img_path": "images/table.png",
                    "caption_text": "Activity table",
                },
            ],
        }
    ]
    layout_ref = await blobs.put(json.dumps(layout).encode(), "application/json")
    files = [
        dict(path="test_layout.json", blob_ref=layout_ref, content_type="application/json"),
        dict(path="merged_images/a.png", blob_ref=image, content_type="image/png"),
        dict(path="images/table.png", blob_ref=image, content_type="image/png"),
    ]
    async with db.session(user) as s:
        s.add(
            DocumentRow(
                id=doc,
                user_id=user,
                filename="test.pdf",
                pdf_blob_ref="a" * 64,
                sha256=doc,
                bytes=100,
                status="parsed",
                parse_result={"files": files},
            )
        )
    return layout_ref, image, layout, files


@pytest.fixture
async def env(tmp_path):
    db = Database(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.create_all()
    blobs = LocalFsBlobStore(tmp_path / "blobs", user_id="default")
    model = FakeModel()

    async def provider():
        return model, {"model": "fake"}

    service = FigureClassificationService(
        db, lambda user: LocalFsBlobStore(tmp_path / "blobs", user_id=user), provider
    )
    layout_ref, image, layout, files = await seed(db, blobs)
    yield db, blobs, model, service, layout_ref, image, layout, files
    await db.dispose()


async def drain(service, job_id):
    while await service.process_one(user="default", doc="doc", job_id=job_id):
        pass
    return await service.job("default", "doc", job_id)


def test_schema_uncertain_other_and_constraints():
    FigureClassificationOutput(**{**OUTPUT, "primary_category": "Other"})
    FigureClassificationOutput(
        **{
            **OUTPUT,
            "decision": "uncertain",
            "primary_category": None,
            "ambiguities": ["unclear"],
            "image_quality": "unreadable",
        }
    )
    for changes in (
        {"primary_category": None},
        {"confidence": float("nan")},
        {"extra": "bad"},
        {"secondary_categories": ["SAR_Table"]},
        {"image_quality": "unreadable"},
        {"decision": "uncertain", "primary_category": None},
    ):
        with pytest.raises(ValidationError):
            FigureClassificationOutput(**{**OUTPUT, **changes})


async def test_targets_only_merged_and_independent_table(env):
    _, _, _, _, _, _, layout, files = env
    targets = collect_targets(json.dumps(layout).encode(), files)
    assert [t["block_ref"] for t in targets] == ["blk:0:7", "blk:0:9"]
    assert targets[1]["img_path"] == "images/table.png"
    layout[0]["para_blocks"][1]["merged_img_path"] = "missing.png"
    assert collect_targets(json.dumps(layout).encode(), files)[0]["source_error"] == "MERGED_IMAGE_MISSING"
    layout[0]["para_blocks"][1].pop("merged_img_path")
    layout[0]["para_blocks"][1]["merged_from"] = [1, 2]
    assert collect_targets(json.dumps(layout).encode(), files)[0]["source_error"] == "MERGED_IMAGE_MISSING"
    with pytest.raises(ClassificationError):
        collect_targets(b"{}", files)


async def test_persistence_cache_idempotency_pagination_and_isolation(env):
    db, _, model, service, layout_ref, _, _, _ = env
    body = CreateJob(request_id="one")
    job = await service.create("default", "doc", body)
    assert job["target_count"] == 2
    assert (await drain(service, job["job_id"]))["status"] == "completed"
    assert model.calls == 2  # same image, distinct captions
    page = await service.listing("default", "doc", ListClassifications(limit=1))
    assert page["items"][0]["block_number"] == 7
    result_id = page["items"][0]["classification_id"]
    assert (await service.inspect("default", "doc", result_id))["is_current"]
    with pytest.raises(ClassificationError):
        await service.inspect("other", "doc", result_id)
    page2 = await service.listing(
        "default", "doc", ListClassifications(job_id=page["job_id"], after=page["next_after"])
    )
    assert page2["items"][0]["block_number"] == 9
    assert (await service.create("default", "doc", body))["job_id"] == job["job_id"]
    with pytest.raises(ClassificationError, match="different input"):
        await service.create("default", "doc", CreateJob(request_id="one", force=True))
    cachejob = await service.create("default", "doc", CreateJob(request_id="two"))
    await drain(service, cachejob["job_id"])
    assert model.calls == 2
    page = await service.listing(
        "default", "doc", ListClassifications(primary_category="Reported_Structures")
    )
    assert all(i["cached"] for i in page["items"])
    async with db.session() as s:
        await s.execute(update(DocumentRow).where(DocumentRow.id == "doc").values(parse_generation=1))
    with pytest.raises(ClassificationError, match="no longer current"):
        await service.listing("default", "doc", ListClassifications(job_id=job["job_id"]))
    assert not (await service.inspect("default", "doc", result_id))["is_current"]
    fresh = await service.create(
        "default", "doc", CreateJob(request_id="new-parse", expected_layout_blob_ref=layout_ref)
    )
    await drain(service, fresh["job_id"])
    assert model.calls == 2
    current = await service.inspect("default", "doc", result_id)
    assert current["current_sources"][0]["generation"] == 1
    assert current["source"]["generation"] == 0  # immutable original provenance


async def test_force_failure_retains_history_and_retry(env):
    db, _, model, service, *_ = env
    first = await service.create("default", "doc", CreateJob(request_id="base"))
    await drain(service, first["job_id"])
    old = (await service.listing("default", "doc", ListClassifications()))["items"][0]["classification_id"]
    model.error = True
    forced = await service.create("default", "doc", CreateJob(request_id="force", force=True))
    assert (await drain(service, forced["job_id"]))["status"] == "failed"
    assert not (await service.inspect("default", "doc", old))["is_current"]
    assert all(
        i["classification_id"] is None
        for i in (await service.listing("default", "doc", ListClassifications()))["items"]
    )
    model.error = False
    retry = await service.resume("default", "doc", forced["job_id"], "retry")
    assert retry["job_id"] != forced["job_id"]
    assert (await drain(service, retry["job_id"]))["status"] == "completed"
    async with db.session() as s:
        assert len(list(await s.scalars(select(Result)))) >= 2


async def test_cancel_reparse_and_lease_prevent_late_commit(env):
    db, _, model, service, *_ = env
    job = await service.create("default", "doc", CreateJob(request_id="cancel"))
    model.wait = asyncio.Event()
    task = asyncio.create_task(service.process_one(job_id=job["job_id"]))
    await model.entered.wait()
    await service.cancel("default", "doc", job["job_id"])
    model.wait.set()
    await task
    async with db.session() as s:
        assert not list(await s.scalars(select(Result)))
    assert (await service.job("default", "doc", job["job_id"]))["status"] == "cancelled"
    job = await service.create("default", "doc", CreateJob(request_id="reparse"))
    model.entered.clear()
    model.wait.clear()
    task = asyncio.create_task(service.process_one(job_id=job["job_id"]))
    await model.entered.wait()
    async with db.session() as s:
        await s.execute(update(DocumentRow).where(DocumentRow.id == "doc").values(parse_generation=1))
    model.wait.set()
    await task
    async with db.session() as s:
        assert not list(await s.scalars(select(Result)))


async def test_expired_lease_recovery_and_three_attempt_limit(env):
    db, _, model, service, *_ = env
    job = await service.create("default", "doc", CreateJob(request_id="lease"))
    async with db.session() as s:
        await s.execute(
            update(Item)
            .where(Item.job_id == job["job_id"])
            .values(status="running", lease_token="old", lease_until=utcnow() - timedelta(seconds=1))
        )
    assert (await drain(service, job["job_id"]))["status"] == "completed"
    assert model.calls == 2
    forced = await service.create("default", "doc", CreateJob(request_id="exhaust", force=True))
    async with db.session() as s:
        await s.execute(update(Item).where(Item.job_id == forced["job_id"]).values(attempt=3))
    assert (await drain(service, forced["job_id"]))["status"] == "failed"
    assert model.calls == 2


async def test_registry_contract(env):
    _, _, model, service, layout_ref, *_ = env
    reg = ToolRegistry(classification_tools(service))
    ctx = ToolContext(run_id="run", trace_id="trace", scope_id="doc")
    call = ToolCall(
        id="c",
        name="classify_figure",
        arguments=dict(request_id="tool", block_ref="blk:0:7", expected_layout_blob_ref=layout_ref),
    )
    assert not (await reg.invoke(ctx, call, allowed=set())).ok
    bad = call.model_copy(update={"arguments": {**call.arguments, "document_id": "other"}})
    assert not (await reg.invoke(ctx, bad, allowed={call.name})).ok
    assert not (await reg.invoke(ctx.model_copy(update={"scope_id": None}), call, allowed={call.name})).ok
    result = await reg.invoke(ctx, call, allowed={call.name})
    assert result.ok and len(result.refs) == 3
    inspect = await reg.invoke(
        ctx,
        ToolCall(
            id="i", name="inspect_figure_classification", arguments={"classification_id": result.refs[0]}
        ),
        allowed={"inspect_figure_classification"},
    )
    assert inspect.ok and inspect.data["output"]["primary_category"] == "Reported_Structures"
    assert model.calls == 1
    model.error = True
    call.arguments["request_id"] = "broken"
    call.arguments["block_ref"] = "blk:0:9"
    assert not (await reg.invoke(ctx, call, allowed={call.name})).ok


async def test_api_closes_loop(env, tmp_path):
    db, blobs, model, _, layout_ref, *_ = env
    settings = Settings(
        _env_file=None,
        database_url=db.url,
        blob_root=tmp_path / "blobs",
        redis_url="",
        trace_jsonl=False,
        skills_watch_enabled=False,
    )
    services = Services(settings=settings, db=db, store=blobs, model_override=model)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(services)), base_url="http://test"
    ) as client:
        base = "/api/v1/documents/doc/figure-classifications"
        response = await client.post(base, json={"request_id": "api"})
        assert response.status_code == 202
        job = response.json()
        await drain(services.figure_classification(), job["job_id"])
        page = (await client.get(base, params={"limit": 1})).json()
        assert page["items"][0]["classification_id"]
        result = await client.get(base + "/results/" + page["items"][0]["classification_id"])
        assert result.status_code == 200
        assert (await client.post(base, json={"request_id": "api", "force": True})).status_code == 409
        assert (await client.get(base.replace("/doc/", "/missing/"))).status_code == 404
    if services._skills:
        await services._skills.models.aclose()


async def test_sar_preview_api_uses_current_classification_and_image(env, tmp_path, monkeypatch):
    db, blobs, model, _, _, image, *_ = env
    monkeypatch.setitem(OUTPUT, "primary_category", "SAR_Table")
    local_root = tmp_path / "documents"
    settings = Settings(
        _env_file=None, database_url=db.url, blob_root=tmp_path / "blobs", documents_root=local_root
    )
    services = Services(settings=settings, db=db, store=blobs, model_override=model)
    base = "/api/v1/documents/doc/figure-classifications"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(services)), base_url="http://test"
    ) as client:
        job = (await client.post(base, json={"request_id": "preview"})).json()
        await drain(services.figure_classification(), job["job_id"])
        context = {"job_id": job["job_id"], "block_ref": "blk:0:7"}
        page = (await client.get(base, params={"block_ref": context["block_ref"]})).json()
        path = f"{base}/results/{page['items'][0]['classification_id']}/table-preview"
        assert (await client.get(path, params=context)).json() is None
        payload = {"source_image_blob_ref": image, "markdown": "<table><tr><td>1</td></tr></table>"}
        wrong_image = await client.post(
            path, params=context, json={**payload, "source_image_blob_ref": "0" * 64}
        )
        assert wrong_image.json()["error"]["code"] == "SOURCE_MISMATCH"
        local_root.touch()
        failed_export = await client.post(path, params=context, json=payload)
        assert failed_export.status_code == 503
        assert failed_export.json()["error"]["code"] == "FIGURE_EXPORT_FAILED"
        existing = (await client.get(path, params=context)).json()
        local_root.unlink()
        saved = await client.post(path, params=context, json=payload)
        assert saved.status_code == 200
        assert saved.json()["artifact_id"] == existing["artifact_id"]
        assert saved.json()["markdown"] == payload["markdown"]
        area_dir = local_root / "default" / "doc" / "figure_results" / "page-1-region-7"
        markdown_only = area_dir / saved.json()["artifact_id"]
        assert (markdown_only / "markdown.md").read_text() == payload["markdown"]
        assert not (markdown_only / "content_list.json").exists()
        assert (await client.post(path, params=context, json=payload)).json() == saved.json()
        assert (await client.get(path, params=context)).json() == saved.json()
        assert (await client.get(path, params={**context, "block_ref": "blk:0:9"})).status_code == 409
        assert (await client.get(path.replace("/doc/", "/missing/"), params=context)).status_code == 404
        figure = {
            "img_path": "merged_images/a.png",
            "blob_ref": image,
            "width": 20,
            "height": 20,
            "molecules": [
                {"index": 0, "bbox": [1, 1, 8, 8]},
                {"index": 1, "bbox": [11, 11, 19, 19]},
                {"index": 2, "bbox": [1, 11, 8, 19]},
            ],
        }
        async with db.session() as sql:
            await sql.execute(
                update(DocumentRow)
                .where(DocumentRow.id == "doc")
                .values(molecular_result={"figures": [figure]})
            )

        oxr = {
            "pages": [
                {
                    "page_size": {"w": 20, "h": 20},
                    "blocks": [
                        {
                            "idx": 0,
                            "type": "Text",
                            "bbox": [0, 0, 20, 2],
                            "content": "Table caption",
                            "format": "text",
                        },
                        {
                            "idx": 3,
                            "type": "Chemical Structure",
                            "bbox": [10, 11, 19, 19],
                            "content": "OC",
                            "format": "smiles",
                        },
                        {"idx": 8, "type": "Chemical Structure", "bbox": [1, 1, 8, 8]},
                        {
                            "idx": 9,
                            "type": "Table",
                            "bbox": [0, 0, 20, 20],
                            "content": payload["markdown"],
                            "format": "html",
                        },
                    ],
                }
            ]
        }
        enriched = await client.post(path, params=context, json={**payload, "oxr": oxr})
        assert enriched.status_code == 200
        assert enriched.json()["molecule_links"] == {
            "status": "ready",
            "links": [
                {"oxr_block_idx": 3, "molecule_index": 1, "status": "matched"},
                {"oxr_block_idx": 8, "molecule_index": 0, "status": "matched"},
            ],
        }
        blocks = enriched.json()["content_list"]["pages"][0]["blocks"]
        assert [(block["type"], block["idx"]) for block in blocks] == [
            ("Text", 3),
            ("Chemical Structure", 1),
            ("Chemical Structure", 0),
            ("Table", 4),
        ]
        assert blocks[1]["bbox"] == [11, 11, 19, 19]
        assert blocks[1]["content"] == "OC"
        assert blocks[3]["bbox"] == [0, 0, 20, 20]
        assert blocks[3]["content"] == payload["markdown"]
        assert blocks[3]["format"] == "html"
        export = area_dir / enriched.json()["artifact_id"]
        assert (export / "markdown.md").read_text() == payload["markdown"]
        assert json.loads((export / "content_list.json").read_bytes()) == enriched.json()["content_list"]
        assert (await client.post(path, params=context, json=payload)).json() == enriched.json()
        assert (await client.get(path, params=context)).json() == enriched.json()
        oxr["pages"][0]["blocks"].append({"idx": 12, "type": "Chemical Structure", "bbox": [1, 1, 8, 8]})
        competing = await client.post(path, params=context, json={**payload, "oxr": oxr})
        assert [link["status"] for link in competing.json()["molecule_links"]["links"]] == [
            "matched",
            "ambiguous",
            "ambiguous",
        ]
        assert [block["idx"] for block in competing.json()["content_list"]["pages"][0]["blocks"]] == [3, 1, 4]
        figure["molecules"][0]["bbox"] = [2, 2, 8, 8]
        async with db.session() as sql:
            await sql.execute(
                update(DocumentRow)
                .where(DocumentRow.id == "doc")
                .values(molecular_result={"figures": [figure]})
            )
        reopened = await client.get(path, params=context)
        assert reopened.json()["molecule_links"] == {"status": "stale", "links": []}
        assert reopened.json()["content_list"] is None
        async with db.session() as sql:
            await sql.execute(update(DocumentRow).where(DocumentRow.id == "doc").values(parse_generation=1))
        assert (await client.get(path, params=context)).status_code == 409


async def test_commit_failure_does_not_publish_result(env):
    db, _, _, service, *_ = env
    job = await service.create("default", "doc", CreateJob(request_id="rollback"))

    def reject(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO figure_classification_results"):
            raise RuntimeError("injected insert failure")

    event.listen(db.engine.sync_engine, "before_cursor_execute", reject)
    try:
        assert (await drain(service, job["job_id"]))["status"] == "failed"
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", reject)
    async with db.session() as s:
        assert not list(await s.scalars(select(Result)))
        assert all(i.result_id is None for i in await s.scalars(select(Item)))


async def test_incremental_migration_and_cascade(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/migration.db"
    await upgrade_async(url, "0006_json_files")
    await upgrade_async(url)
    db = Database(url)
    try:
        blobs = LocalFsBlobStore(tmp_path / "blobs", user_id="default")
        await seed(db, blobs)
        async with db.session() as s:
            row = await s.get(DocumentRow, "doc")
            assert row.parse_generation == 0
        model = FakeModel()

        async def provider():
            return model, {}

        service = FigureClassificationService(db, lambda _: blobs, provider)
        job = await service.create("default", "doc", CreateJob(request_id="delete"))
        await drain(service, job["job_id"])
        async with db.session() as s:
            await s.delete(await s.get(DocumentRow, "doc"))
        async with db.session() as s:
            assert not list(await s.scalars(select(Job)))
            assert not list(await s.scalars(select(Result)))
    finally:
        await db.dispose()
    await downgrade_async(url, "0006_json_files")
    await upgrade_async(url)


async def test_classifier_agent_runner_and_invalid_structured_output(env, tmp_path):
    db, blobs, _, _, layout_ref, *_ = env

    class RunnerModel(FakeModel):
        async def chat(self, req, *, task="default"):
            if task == "figure_classification":
                return await super().chat(req, task=task)
            if req.messages[-1].role == "tool":
                return ChatResponse(
                    tool_calls=[
                        ToolCall(
                            id="finish",
                            name="submit_answer",
                            arguments={"answer": "classification persisted", "citations": [], "warnings": []},
                        )
                    ]
                )
            return ChatResponse(
                tool_calls=[
                    ToolCall(
                        id="classify",
                        name="classify_figure",
                        arguments={
                            "request_id": "runner",
                            "block_ref": "blk:0:7",
                            "expected_layout_blob_ref": layout_ref,
                        },
                    )
                ]
            )

    settings = Settings(
        _env_file=None,
        database_url=db.url,
        blob_root=tmp_path / "blobs",
        redis_url="",
        trace_jsonl=False,
        skills_watch_enabled=False,
        runs_dir=tmp_path / "runs",
    )
    services = Services(settings=settings, db=db, store=blobs, model_override=RunnerModel())
    try:
        result = await (await services.runner()).run(
            "figure_classifier", "classify selected region", scope_id="doc"
        )
        assert result.stop_reason == "answered"
        async with db.session() as s:
            assert len(list(await s.scalars(select(Result)))) == 1
    finally:
        await services.aclose()


async def test_partial_failure_and_retry_preserves_success(env):
    db, _, model, service, *_ = env
    job = await service.create("default", "doc", CreateJob(request_id="partial"))
    await service.process_one(user="default", doc="doc", job_id=job["job_id"])
    model.error = True
    assert (await drain(service, job["job_id"]))["status"] == "partial_failed"
    model.error = False
    calls = model.calls
    new = await service.resume("default", "doc", job["job_id"], "retry-partial")
    assert (await drain(service, new["job_id"]))["status"] == "completed"
    assert model.calls == calls + 1
    assert (await service.job("default", "doc", job["job_id"]))["status"] == "partial_failed"


async def test_invalid_model_output_and_uncertain_saved(env):
    _, _, model, service, *_ = env

    async def invalid(req, *, task="default"):
        return ChatResponse(content='{"primary_category":"Other"}', model="invalid")

    model.chat = invalid
    job = await service.create("default", "doc", CreateJob(request_id="invalid"))
    assert (await drain(service, job["job_id"]))["status"] == "failed"

    async def uncertain(req, *, task="default"):
        return ChatResponse(
            content=json.dumps(
                {
                    **OUTPUT,
                    "decision": "uncertain",
                    "primary_category": None,
                    "confidence": 0.3,
                    "ambiguities": ["route unclear"],
                }
            ),
            model="uncertain",
        )

    model.chat = uncertain
    job = await service.create("default", "doc", CreateJob(request_id="uncertain"))
    assert (await drain(service, job["job_id"]))["status"] == "completed"
    page = await service.listing(
        "default", "doc", ListClassifications(decision="uncertain", review_required=True)
    )
    assert len(page["items"]) == 2
    result = await service.inspect("default", "doc", page["items"][0]["classification_id"])
    assert result["review_required"] and result["output"]["primary_category"] is None


async def test_region_lookup_and_detail_use_newest_job_including_single_target(env, tmp_path):
    db, blobs, model, service, layout_ref, *_ = env
    first = await service.create("default", "doc", CreateJob(request_id="region-full"))
    await drain(service, first["job_id"])
    selected = await service.listing("default", "doc", ListClassifications(block_ref="blk:0:9", limit=1))
    assert len(selected["items"]) == 1 and selected["items"][0]["block_ref"] == "blk:0:9"
    old = await service.listing("default", "doc", ListClassifications(block_ref="blk:0:7"))
    old_id = old["items"][0]["classification_id"]
    single = await service.create(
        "default", "doc", CreateJob(request_id="region-single", block_refs=["blk:0:7"], force=True)
    )
    await drain(service, single["job_id"])
    current = await service.listing("default", "doc", ListClassifications(block_ref="blk:0:7"))
    assert current["job_id"] == single["job_id"]
    new_id = current["items"][0]["classification_id"]
    assert new_id != old_id
    assert not (await service.inspect("default", "doc", old_id, job_id=first["job_id"], block_ref="blk:0:7"))[
        "is_current"
    ]
    detail = await service.inspect("default", "doc", new_id, job_id=single["job_id"], block_ref="blk:0:7")
    assert detail["is_current"] and detail["current_sources"][0]["block_ref"] == "blk:0:7"
    assert not (
        await service.inspect("default", "doc", new_id, job_id=single["job_id"], block_ref="blk:0:9")
    )["is_current"]
    assert (await service.listing("default", "doc", ListClassifications()))["job_id"] == first["job_id"]
    settings = Settings(
        _env_file=None,
        database_url=db.url,
        blob_root=tmp_path / "blobs",
        redis_url="",
        trace_jsonl=False,
        skills_watch_enabled=False,
    )
    services = Services(settings=settings, db=db, store=blobs, model_override=model)
    # Use the same policy provider as the jobs above; no model request in these GETs.
    services._figure_classification = service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(services)), base_url="http://test"
    ) as client:
        base = "/api/v1/documents/doc/figure-classifications"
        response = await client.get(base, params={"block_ref": "blk:0:7", "limit": 1})
        assert response.status_code == 200 and response.json()["job_id"] == single["job_id"]
        response = await client.get(
            base + "/results/" + new_id, params={"job_id": single["job_id"], "block_ref": "blk:0:7"}
        )
        assert response.status_code == 200 and response.json()["is_current"]
        assert (
            await client.get(base + "/results/" + new_id, params={"job_id": single["job_id"]})
        ).status_code == 422
        assert (await client.get(base, params={"block_ref": "not-a-region"})).status_code == 422
