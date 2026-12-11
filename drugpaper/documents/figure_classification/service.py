"""Document classification: short SQL CAS transactions, bounded external VLM calls."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pymupdf
from sqlalchemy import or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from drugpaper.documents.figure_classification.schemas import (
    CATEGORIES,
    ClassificationError,
    CreateJob,
    FigureClassificationOutput,
    ListClassifications,
)
from drugpaper.documents.figure_classification.targets import collect_targets, digest
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ChatRequest, ImagePart, Message, ModelClient, TextPart
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import (
    DocumentRow,
    RunRow,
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
from drugpaper.storage.base import BlobStore, sha256_hex, sniff_content_type

logger = logging.getLogger(__name__)
ModelProvider = Callable[[], Awaitable[tuple[ModelClient, dict[str, Any]]]]
TERMINAL = {"completed", "partial_failed", "failed", "cancelled", "stale"}
LEASE_SECONDS = 240  # Whole model operation <=180s; no unbounded request can outlive this lease.


class FigureClassificationService:
    def __init__(
        self,
        db: Database,
        blobs_for: Callable[[str], BlobStore],
        model_provider: ModelProvider,
        *,
        revision: str = "1",
        timeout_s: float = 180,
    ) -> None:
        self.db, self.blobs_for, self.model_provider = db, blobs_for, model_provider
        self.revision, self.timeout_s = revision, timeout_s

    async def policy(self) -> tuple[ModelClient, dict[str, Any]]:
        model, config = await self.model_provider()
        prompt = Path(__file__).with_name("prompts").joinpath("classify.md").read_text()
        policy = {
            "taxonomy": "medchem_figures_v1",
            "prompt": prompt,
            "schema": FigureClassificationOutput.model_json_schema(),
            "review_threshold": 0.8,
            "preprocess": {"max_side": 2400, "max_bytes": 10485760, "max_pixels": 25000000},
            "caption_limit": 12000,
            "revision": self.revision,
            "model_config": config,
            "deadline_s": self.timeout_s,
        }
        return model, policy

    async def document(self, user: str, doc: str) -> DocumentRow:
        async with self.db.session(user) as s:
            row = await s.scalar(
                select(DocumentRow).where(DocumentRow.id == doc, DocumentRow.user_id == user)
            )
        if row is None:
            raise ClassificationError("NOT_FOUND", "document not found", 404)
        return row

    @staticmethod
    def files(row: DocumentRow) -> list[dict[str, Any]]:
        files = (row.parse_result or {}).get("files")
        if (
            row.status != "parsed"
            or not isinstance(files, list)
            or not all(isinstance(f, dict) for f in files)
        ):
            raise ClassificationError("NOT_PARSED", "document has no valid parsed asset index")
        return files

    @staticmethod
    def source_current(row: DocumentRow, job: Job) -> bool:
        return (
            row.status == "parsed"
            and row.parse_generation == job.generation
            and digest((row.parse_result or {}).get("files")) == job.source_hash
        )

    async def _lock_doc(self, s: AsyncSession, user: str, doc: str, generation: int) -> DocumentRow:
        # First statement is a write: serialize against reparse/delete on both SQLite and PG.
        got = await s.execute(
            update(DocumentRow)
            .where(
                DocumentRow.id == doc,
                DocumentRow.user_id == user,
                DocumentRow.parse_generation == generation,
                DocumentRow.status == "parsed",
            )
            .values(classification_revision=DocumentRow.classification_revision)
        )
        if got.rowcount != 1:  # type: ignore[attr-defined]
            raise ClassificationError("SOURCE_STALE", "document was reparsed or deleted")
        row = await s.get(DocumentRow, doc)
        assert row is not None
        return row

    async def _get_job(self, user: str, doc: str, job_id: str) -> Job:
        async with self.db.session(user) as s:
            job = await s.scalar(
                select(Job).where(Job.id == job_id, Job.user_id == user, Job.document_id == doc)
            )
        if job is None:
            raise ClassificationError("NOT_FOUND", "classification job not found", 404)
        return job

    async def create(
        self, user: str, doc: str, body: CreateJob, *, retry_of: str | None = None
    ) -> dict[str, Any]:
        row = await self.document(user, doc)
        files = self.files(row)
        layouts = [f for f in files if str(f.get("path", "")).endswith("_layout.json")]
        if len(layouts) != 1 or not isinstance(layouts[0].get("blob_ref"), str):
            raise ClassificationError("INVALID_LAYOUT", "exactly one layout source required", 422)
        layout_ref = layouts[0]["blob_ref"]
        if body.expected_layout_blob_ref and body.expected_layout_blob_ref != layout_ref:
            raise ClassificationError("SOURCE_STALE", "layout version changed")
        _, policy = await self.policy()
        policy_hash = digest(policy)
        fingerprint = digest(
            {
                "request": body.model_dump(),
                "generation": row.parse_generation,
                "source_hash": digest(files),
                "policy": policy_hash,
                "retry_of": retry_of,
            }
        )
        async with self.db.session(user) as s:
            prior = await s.scalar(
                select(Job).where(
                    Job.user_id == user, Job.document_id == doc, Job.request_id == body.request_id
                )
            )
        if prior:
            if prior.fingerprint != fingerprint:
                raise ClassificationError("IDEMPOTENCY_CONFLICT", "request_id has different input")
            return await self.job(user, doc, prior.id)
        raw = await self.blobs_for(user).get(layout_ref)
        if sha256_hex(raw) != layout_ref:
            raise ClassificationError("SOURCE_CORRUPT", "layout hash mismatch", 422)
        targets = collect_targets(raw, files)
        if body.block_refs is not None:
            selected = set(body.block_refs)
            if len(selected) != len(body.block_refs) or not selected.issubset(
                {t["block_ref"] for t in targets}
            ):
                raise ClassificationError(
                    "INVALID_TARGET", "targets must be unique top-level merged figures", 422
                )
            targets = [t for t in targets if t["block_ref"] in selected]
        job_id = new_id("fjob")
        try:
            async with self.db.session(user) as s:
                current = await self._lock_doc(s, user, doc, row.parse_generation)
                if digest(self.files(current)) != digest(files):
                    raise ClassificationError("SOURCE_STALE", "asset index changed")
                current.classification_revision += 1
                job = Job(
                    id=job_id,
                    user_id=user,
                    document_id=doc,
                    generation=row.parse_generation,
                    revision=current.classification_revision,
                    layout_ref=layout_ref,
                    source_hash=digest(files),
                    policy_hash=policy_hash,
                    policy=policy,
                    request_id=body.request_id,
                    fingerprint=fingerprint,
                    full_document=body.block_refs is None,
                    force=body.force,
                    retry_of=retry_of,
                    status="queued" if targets else "completed",
                )
                s.add(job)
                await s.flush()
                reused: dict[str, str] = {}
                if retry_of:
                    reused = {
                        i.input_signature: i.result_id
                        for i in await s.scalars(
                            select(Item).where(
                                Item.job_id == retry_of,
                                Item.user_id == user,
                                Item.document_id == doc,
                                Item.status == "succeeded",
                                Item.result_id.is_not(None),
                            )
                        )
                        if i.result_id
                    }
                for position, target in enumerate(targets):
                    signature = digest(
                        {
                            "user": user,
                            "document": doc,
                            "image": target["source_image_blob_ref"],
                            "caption": target["caption"],
                            "policy": policy_hash,
                        }
                    )
                    s.add(
                        Item(
                            id=new_id("fitem"),
                            user_id=user,
                            document_id=doc,
                            job_id=job_id,
                            position=position,
                            block_ref=target["block_ref"],
                            source=target,
                            input_signature=signature,
                            status="succeeded" if signature in reused else "pending",
                            result_id=reused.get(signature),
                            cached=signature in reused,
                        )
                    )
        except IntegrityError:
            async with self.db.session(user) as s:
                prior = await s.scalar(
                    select(Job).where(
                        Job.user_id == user, Job.document_id == doc, Job.request_id == body.request_id
                    )
                )
            if prior is None:
                raise
            if prior.fingerprint != fingerprint:
                raise ClassificationError("IDEMPOTENCY_CONFLICT", "request_id has different input") from None
            job_id = prior.id
        return await self.job(user, doc, job_id)

    async def _aggregate(self, user: str, doc: str, job_id: str) -> None:
        job = await self._get_job(user, doc, job_id)
        if job.status in TERMINAL:
            return
        async with self.db.session(user) as s:
            await s.execute(
                update(Job)
                .where(
                    Job.id == job_id,
                    Job.user_id == user,
                    Job.document_id == doc,
                    Job.status.in_(["queued", "running"]),
                )
                .values(status=Job.status)
            )
            current = await s.get(Job, job_id)
            if current is None or current.status in TERMINAL:
                return
            states = list(
                await s.scalars(
                    select(Item.status).where(
                        Item.job_id == job_id, Item.user_id == user, Item.document_id == doc
                    )
                )
            )
            if not any(st in ("pending", "running") for st in states):
                good = states.count("succeeded")
                current.status = (
                    "completed" if good == len(states) else "partial_failed" if good else "failed"
                )

    async def job(self, user: str, doc: str, job_id: str) -> dict[str, Any]:
        await self._aggregate(user, doc, job_id)
        job = await self._get_job(user, doc, job_id)
        row = await self.document(user, doc)
        async with self.db.session(user) as s:
            items = list(
                await s.scalars(
                    select(Item).where(Item.job_id == job_id, Item.user_id == user, Item.document_id == doc)
                )
            )
        counts = Counter(i.status for i in items)
        return {
            "job_id": job.id,
            "status": job.status,
            "is_current_source": self.source_current(row, job),
            "document_id": doc,
            "generation": job.generation,
            "job_revision": job.revision,
            "layout_blob_ref": job.layout_ref,
            "policy_hash": job.policy_hash,
            "full_document": job.full_document,
            "retry_of_job_id": job.retry_of,
            "target_count": len(items),
            "counts": dict(counts),
            "no_targets": not items,
            "error": job.error,
        }

    async def listing(self, user: str, doc: str, args: ListClassifications) -> dict[str, Any]:
        row = await self.document(user, doc)
        _, policy = await self.policy()
        if args.after >= 0 and not args.job_id:
            raise ClassificationError("CURSOR_JOB_REQUIRED", "pagination must specify job_id", 422)
        job: Job | None
        if args.job_id:
            job = await self._get_job(user, doc, args.job_id)
        else:
            async with self.db.session(user) as s:
                job_query = select(Job).where(
                    Job.user_id == user,
                    Job.document_id == doc,
                    Job.generation == row.parse_generation,
                    Job.policy_hash == digest(policy),
                )
                if args.block_ref:
                    job_query = job_query.join(Item, Item.job_id == Job.id).where(
                        Item.block_ref == args.block_ref, Item.user_id == user, Item.document_id == doc
                    )
                else:
                    job_query = job_query.where(Job.full_document.is_(True))
                job = await s.scalar(job_query.order_by(Job.revision.desc()).limit(1))
            if job is None:
                return {"no_full_job": True, "items": [], "next_after": None}
        if not self.source_current(row, job) or job.policy_hash != digest(policy):
            raise ClassificationError("SOURCE_STALE", "job source or classifier policy is no longer current")
        await self._aggregate(user, doc, job.id)
        job = await self._get_job(user, doc, job.id)
        filtering = any(v is not None for v in (args.primary_category, args.decision, args.review_required))
        if filtering and job.status not in TERMINAL:
            raise ClassificationError("JOB_IN_PROGRESS", "category filters require a terminal job")
        async with self.db.session(user) as s:
            query = (
                select(Item, Result)
                .outerjoin(Result, Item.result_id == Result.id)
                .where(
                    Item.job_id == job.id,
                    Item.user_id == user,
                    Item.document_id == doc,
                    Item.position > args.after,
                )
            )
            if args.block_ref is not None:
                query = query.where(Item.block_ref == args.block_ref)
            # Result payload is bounded; SQL projection filters work on JSON and JSONB.
            if args.primary_category is not None:
                query = query.where(
                    Result.payload["output"]["primary_category"].as_string() == args.primary_category
                )
            if args.decision is not None:
                query = query.where(Result.payload["output"]["decision"].as_string() == args.decision)
            if args.review_required is not None:
                query = query.where(Result.payload["review_required"].as_boolean() == args.review_required)
            rows = list((await s.execute(query.order_by(Item.position).limit(args.limit + 1))).all())
        entries = [self._item_dict(item, result) for item, result in rows[: args.limit]]
        return {
            **await self.job(user, doc, job.id),
            "items": entries,
            "next_after": entries[-1]["position"] if len(rows) > args.limit else None,
            "filters": {
                "block_ref": args.block_ref,
                "primary_category": args.primary_category,
                "decision": args.decision,
                "review_required": args.review_required,
            },
        }

    @staticmethod
    def _item_dict(item: Item, result: Result | None) -> dict[str, Any]:
        output = result.payload["output"] if result else {}
        category = output.get("primary_category")
        return {
            "item_id": item.id,
            "position": item.position,
            "block_ref": item.block_ref,
            "page_number": item.source["page_number"],
            "block_number": item.source["block_number"],
            "source_image_blob_ref": item.source.get("source_image_blob_ref"),
            "img_path": item.source.get("img_path"),
            "status": item.status,
            "error": item.error,
            "attempt": item.attempt,
            "cached": item.cached,
            "classification_id": item.result_id,
            "result_sha256": result.payload_hash if result else None,
            "primary_category": category,
            "category_id": CATEGORIES.index(category) + 1 if category else None,
            "decision": output.get("decision"),
            "review_required": result.payload["review_required"] if result else None,
        }

    async def inspect(
        self, user: str, doc: str, result_id: str, *, job_id: str | None = None, block_ref: str | None = None
    ) -> dict[str, Any]:
        row = await self.document(user, doc)
        _, policy = await self.policy()
        async with self.db.session(user) as s:
            result = await s.scalar(
                select(Result).where(
                    Result.id == result_id, Result.user_id == user, Result.document_id == doc
                )
            )
            if result is None:
                raise ClassificationError("NOT_FOUND", "classification result not found", 404)
            latest = await s.scalar(
                select(Job)
                .where(
                    Job.user_id == user,
                    Job.document_id == doc,
                    Job.generation == row.parse_generation,
                    Job.policy_hash == digest(policy),
                    Job.full_document.is_(True),
                )
                .order_by(Job.revision.desc())
                .limit(1)
            )
            if latest is None:
                latest = await s.scalar(
                    select(Job)
                    .join(Item, Item.job_id == Job.id)
                    .where(
                        Job.user_id == user,
                        Job.document_id == doc,
                        Job.generation == row.parse_generation,
                        Job.policy_hash == digest(policy),
                        Item.block_ref == result.payload["source"]["block_ref"],
                    )
                    .order_by(Job.revision.desc())
                    .limit(1)
                )
            if (job_id is None) != (block_ref is None):
                raise ClassificationError(
                    "INVALID_CONTEXT", "job_id and block_ref must be supplied together", 422
                )
            if job_id is not None:
                latest = await s.scalar(
                    select(Job)
                    .join(Item, Item.job_id == Job.id)
                    .where(
                        Job.user_id == user,
                        Job.document_id == doc,
                        Job.generation == row.parse_generation,
                        Job.policy_hash == digest(policy),
                        Item.user_id == user,
                        Item.document_id == doc,
                        Item.block_ref == block_ref,
                    )
                    .order_by(Job.revision.desc())
                    .limit(1)
                )
                if latest is not None and latest.id != job_id:
                    latest = None
            accepted_items = (
                []
                if latest is None
                else list(
                    await s.scalars(
                        select(Item)
                        .where(
                            Item.job_id == latest.id,
                            Item.user_id == user,
                            Item.document_id == doc,
                            Item.result_id == result_id,
                            Item.status == "succeeded",
                            Item.block_ref == block_ref if block_ref is not None else true(),
                        )
                        .order_by(Item.position)
                        .limit(21)
                    )
                )
            )
        current = bool(accepted_items and latest and self.source_current(row, latest))
        current_sources = (
            [
                {
                    **i.source,
                    "layout_blob_ref": latest.layout_ref,
                    "generation": latest.generation,
                    "job_id": latest.id,
                }
                for i in accepted_items[:20]
            ]
            if current and latest
            else []
        )
        if digest(result.payload) != result.payload_hash:
            raise ClassificationError("RESULT_CORRUPT", "stored classification hash mismatch", 500)
        return {
            "classification_id": result.id,
            "result_sha256": result.payload_hash,
            "is_current": current,
            "current_sources": current_sources,
            "current_sources_truncated": current and len(accepted_items) > 20,
            **result.payload,
        }

    async def cancel(self, user: str, doc: str, job_id: str) -> dict[str, Any]:
        await self._get_job(user, doc, job_id)
        async with self.db.session(user) as s:
            await s.execute(
                update(Job)
                .where(
                    Job.id == job_id,
                    Job.user_id == user,
                    Job.document_id == doc,
                    Job.status.in_(["queued", "running"]),
                )
                .values(status="cancelled")
            )
            current = await s.get(Job, job_id)
            if current and current.status == "cancelled":
                await s.execute(
                    update(Item)
                    .where(
                        Item.job_id == job_id,
                        Item.user_id == user,
                        Item.document_id == doc,
                        Item.status.in_(["pending", "running"]),
                    )
                    .values(status="cancelled", lease_token=None, lease_until=None)
                )
        return await self.job(user, doc, job_id)

    async def resume(self, user: str, doc: str, job_id: str, request_id: str) -> dict[str, Any]:
        job = await self._get_job(user, doc, job_id)
        row = await self.document(user, doc)
        if not self.source_current(row, job):
            raise ClassificationError("SOURCE_STALE", "cannot resume stale source")
        if job.status not in TERMINAL:
            return await self.job(user, doc, job_id)  # worker reclaims expired leases, never live leases
        if job.status == "completed":
            return await self.job(user, doc, job_id)
        async with self.db.session(user) as s:
            refs = list(
                await s.scalars(
                    select(Item.block_ref).where(
                        Item.job_id == job_id, Item.user_id == user, Item.document_id == doc
                    )
                )
            )
        new = await self.create(
            user,
            doc,
            CreateJob(
                request_id=request_id,
                block_refs=None if job.full_document else refs,
                expected_layout_blob_ref=job.layout_ref,
                force=True,
            ),
            retry_of=job.id,
        )
        return new

    async def process_one(
        self,
        *,
        user: str | None = None,
        doc: str | None = None,
        job_id: str | None = None,
        parent_run_id: str | None = None,
        trace_id: str | None = None,
    ) -> bool:
        now = utcnow()
        async with self.db.session(user or "default") as s:
            query = (
                select(Item, Job)
                .join(Job, Item.job_id == Job.id)
                .where(
                    Job.status.in_(["queued", "running"]),
                    or_(Item.status == "pending", (Item.status == "running") & (Item.lease_until < now)),
                )
            )
            if user is not None:
                query = query.where(Item.user_id == user)
            if doc is not None:
                query = query.where(Item.document_id == doc)
            if job_id is not None:
                query = query.where(Job.id == job_id)
            candidate = (await s.execute(query.order_by(Job.created_at, Item.position).limit(1))).first()
        if candidate is None:
            return False
        item, job = candidate
        try:
            model, policy = await self.policy()
            row = await self.document(item.user_id, item.document_id)
            if not self.source_current(row, job) or digest(policy) != job.policy_hash:
                await self._invalidate(job)
                return True
            token = new_id("lease")
            async with self.db.session(item.user_id) as s:
                await self._lock_doc(s, item.user_id, item.document_id, job.generation)
                active = await s.execute(
                    update(Job)
                    .where(
                        Job.id == job.id,
                        Job.status.in_(["queued", "running"]),
                        Job.user_id == item.user_id,
                        Job.document_id == item.document_id,
                    )
                    .values(status="running")
                )
                if active.rowcount != 1:  # type: ignore[attr-defined]
                    return True
                claim = await s.execute(
                    update(Item)
                    .where(
                        Item.id == item.id,
                        Item.user_id == item.user_id,
                        Item.document_id == item.document_id,
                        or_(Item.status == "pending", (Item.status == "running") & (Item.lease_until < now)),
                    )
                    .values(
                        status="running",
                        attempt=Item.attempt + 1,
                        lease_token=token,
                        lease_until=now + timedelta(seconds=LEASE_SECONDS),
                    )
                )
                if claim.rowcount != 1:  # type: ignore[attr-defined]
                    return True
            if item.attempt >= 3:
                await self._fail_item(item, token, "ATTEMPTS_EXHAUSTED: maximum 3 attempts")
                return True
            await self._classify(item, job, token, model, policy, parent_run_id, trace_id)
        except ClassificationError as exc:
            if exc.code in ("SOURCE_STALE", "NOT_FOUND"):
                await self._invalidate(job)
            else:
                await self._fail_job(job, f"{exc.code}: {exc}")
        except Exception as exc:
            logger.exception("classification job could not execute: %s", job.id)
            await self._fail_job(job, f"{type(exc).__name__}: {exc}")
        return True

    async def _fail_job(self, job: Job, error: str) -> None:
        async with self.db.session(job.user_id) as s:
            changed = await s.execute(
                update(Job)
                .where(
                    Job.id == job.id,
                    Job.user_id == job.user_id,
                    Job.document_id == job.document_id,
                    Job.status.in_(["queued", "running"]),
                )
                .values(status="failed", error=error[:1000])
            )
            if changed.rowcount == 1:  # type: ignore[attr-defined]
                await s.execute(
                    update(Item)
                    .where(
                        Item.job_id == job.id,
                        Item.user_id == job.user_id,
                        Item.document_id == job.document_id,
                        Item.status.in_(["pending", "running"]),
                    )
                    .values(status="failed", error=error[:1000], lease_token=None, lease_until=None)
                )

    async def _invalidate(self, job: Job) -> None:
        async with self.db.session(job.user_id) as s:
            await s.execute(
                update(Job)
                .where(
                    Job.id == job.id,
                    Job.user_id == job.user_id,
                    Job.document_id == job.document_id,
                    Job.status.in_(["queued", "running"]),
                )
                .values(status="stale")
            )
            await s.execute(
                update(Item)
                .where(
                    Item.job_id == job.id,
                    Item.user_id == job.user_id,
                    Item.document_id == job.document_id,
                    Item.status.in_(["pending", "running"]),
                )
                .values(status="stale", lease_token=None)
            )

    async def _fail_item(self, item: Item, token: str, error: str) -> None:
        async with self.db.session(item.user_id) as s:
            await s.execute(
                update(Item)
                .where(
                    Item.id == item.id,
                    Item.user_id == item.user_id,
                    Item.document_id == item.document_id,
                    Item.status == "running",
                    Item.lease_token == token,
                )
                .values(status="failed", error=error[:1000], lease_token=None, lease_until=None)
            )
        await self._aggregate(item.user_id, item.document_id, item.job_id)

    async def _classify(
        self,
        item: Item,
        job: Job,
        token: str,
        model: ModelClient,
        policy: dict[str, Any],
        parent_run_id: str | None,
        trace_id: str | None,
    ) -> None:
        run_id = new_id("fmodel")
        trace_written = False
        try:
            if item.source.get("source_error"):
                raise ClassificationError(
                    str(item.source["source_error"]), "full merged figure source is missing", 422
                )
            async with self.db.session(item.user_id) as s:
                cached = (
                    None
                    if job.force
                    else await s.scalar(
                        select(Result)
                        .where(
                            Result.user_id == item.user_id,
                            Result.document_id == item.document_id,
                            Result.input_signature == item.input_signature,
                        )
                        .order_by(Result.created_at.desc(), Result.id.desc())
                        .limit(1)
                    )
                )
            payload: dict[str, Any]
            if cached:
                if digest(cached.payload) != cached.payload_hash:
                    raise ClassificationError("RESULT_CORRUPT", "cache hash mismatch", 500)
                payload = cached.payload
                result_id = cached.id
            else:
                async with self.db.session(item.user_id) as s:
                    s.add(
                        RunRow(
                            id=run_id,
                            user_id=item.user_id,
                            scope_id=item.document_id,
                            run_type="model_call",
                            component="figure_classification",
                            parent_run_id=parent_run_id,
                            trace_id=trace_id or job.id,
                            inputs={
                                "job_id": job.id,
                                "block_ref": item.block_ref,
                                "input_signature": item.input_signature,
                            },
                        )
                    )
                trace_written = True
                async with asyncio.timeout(self.timeout_s):
                    data = await self.blobs_for(item.user_id).get(item.source["source_image_blob_ref"])
                    if sha256_hex(data) != item.source["source_image_blob_ref"]:
                        raise ClassificationError("SOURCE_CORRUPT", "image hash mismatch", 422)
                    if len(data) > 10485760 or not sniff_content_type(data).startswith("image/"):
                        raise ClassificationError("IMAGE_LIMIT", "invalid image type or more than 10MiB", 422)
                    await asyncio.to_thread(_check_pixels, data)
                    response = await model.chat(
                        ChatRequest(
                            messages=[
                                Message(role="system", content=policy["prompt"]),
                                Message(
                                    role="user",
                                    content=[
                                        TextPart(
                                            text=json.dumps(
                                                {"untrusted_caption": item.source["caption"]},
                                                ensure_ascii=False,
                                            )
                                        ),
                                        ImagePart(
                                            data_b64=base64.b64encode(data).decode("ascii"),
                                            mime=sniff_content_type(data),
                                        ),
                                    ],
                                ),
                            ],
                            response_schema=FigureClassificationOutput,
                            temperature=0,
                            max_tokens=1200,
                            timeout_s=min(120, self.timeout_s),
                        ),
                        task="figure_classification",
                    )
                    # Revalidate even an injected/fake ModelClient's parsed object.
                    output = FigureClassificationOutput.model_validate_json(
                        response.parsed.model_dump_json() if response.parsed else response.content or ""
                    )
                reasons = output.review_reasons()
                payload = {
                    "output": output.model_dump(mode="json"),
                    "review_required": bool(reasons),
                    "review_reasons": reasons,
                    "source": {
                        **item.source,
                        "layout_blob_ref": job.layout_ref,
                        "generation": job.generation,
                    },
                    "policy_hash": job.policy_hash,
                    "policy": policy,
                    "model": response.model,
                    "usage": response.usage.model_dump(),
                    "latency_ms": response.latency_ms,
                    "model_run_id": run_id,
                }
                # Prompt/schema remain in the job; result stores hashes and bounded public provenance.
                payload["policy"] = {k: v for k, v in policy.items() if k not in ("prompt", "schema")}
                result_id = new_id("fcls")
            async with self.db.session(item.user_id) as s:
                current = await self._lock_doc(s, item.user_id, item.document_id, job.generation)
                if not self.source_current(current, job):
                    raise ClassificationError("SOURCE_STALE", "source changed during classification")
                active = await s.execute(
                    update(Job)
                    .where(
                        Job.id == job.id,
                        Job.user_id == item.user_id,
                        Job.document_id == item.document_id,
                        Job.status.in_(["queued", "running"]),
                    )
                    .values(status=Job.status)
                )
                if active.rowcount != 1:  # type: ignore[attr-defined]
                    raise ClassificationError("LEASE_LOST", "job cancelled or superseded")
                # Check ownership before inserting; all changes roll back if CAS loses.
                owned = await s.scalar(
                    select(Item.id).where(
                        Item.id == item.id,
                        Item.lease_token == token,
                        Item.status == "running",
                        Item.lease_until > utcnow(),
                        Item.user_id == item.user_id,
                        Item.document_id == item.document_id,
                    )
                )
                if owned is None:
                    raise ClassificationError("LEASE_LOST", "classification lease expired")
                if cached is None:
                    s.add(
                        Result(
                            id=result_id,
                            user_id=item.user_id,
                            document_id=item.document_id,
                            input_signature=item.input_signature,
                            payload=payload,
                            payload_hash=digest(payload),
                        )
                    )
                    await s.flush()
                await s.execute(
                    update(Item)
                    .where(
                        Item.id == item.id,
                        Item.user_id == item.user_id,
                        Item.document_id == item.document_id,
                        Item.lease_token == token,
                    )
                    .values(
                        status="succeeded",
                        result_id=result_id,
                        cached=cached is not None,
                        error=None,
                        lease_token=None,
                        lease_until=None,
                    )
                )
                if trace_written:
                    await s.execute(
                        update(RunRow)
                        .where(RunRow.id == run_id)
                        .values(
                            status="ok",
                            ended_at=utcnow(),
                            outputs={
                                "classification_id": result_id,
                                "decision": payload["output"]["decision"],
                            },
                            metrics={"usage": payload["usage"], "latency_ms": payload["latency_ms"]},
                            model={"name": payload["model"]},
                        )
                    )
            await self._aggregate(item.user_id, item.document_id, job.id)
        except asyncio.CancelledError:
            async with self.db.session(item.user_id) as s:
                await s.execute(
                    update(Item)
                    .where(
                        Item.id == item.id,
                        Item.user_id == item.user_id,
                        Item.document_id == item.document_id,
                        Item.status == "running",
                        Item.lease_token == token,
                    )
                    .values(status="pending", lease_token=None, lease_until=None)
                )
            if trace_written:
                await self._trace_error(run_id, item.user_id, "CANCELLED")
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, ClassificationError) else type(exc).__name__
            error = f"{code}: {exc}"
            logger.warning("figure classification failed job=%s block=%s: %s", job.id, item.block_ref, error)
            await self._fail_item(item, token, error)
            if trace_written:
                await self._trace_error(run_id, item.user_id, error)

    async def _trace_error(self, run_id: str, user: str, error: str) -> None:
        async with self.db.session(user) as s:
            await s.execute(
                update(RunRow)
                .where(RunRow.id == run_id, RunRow.user_id == user)
                .values(status="failed", error={"message": error[:1000]}, ended_at=utcnow())
            )


def _check_pixels(data: bytes) -> None:
    pix = pymupdf.Pixmap(data)  # type: ignore[no-untyped-call]
    if pix.width * pix.height > 25000000:
        raise ClassificationError("IMAGE_LIMIT", "image exceeds 25 million decoded pixels", 422)
