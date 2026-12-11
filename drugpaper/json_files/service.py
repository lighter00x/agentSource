"""Immutable JSON snapshots in BlobStore; atomic, scoped version heads in SQL.

Uploads finish before the short SQL transaction. A failed CAS can leave an unreferenced
blob, never a partial logical-file update. No automatic version/object cleanup.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from drugpaper.domain.ids import new_id
from drugpaper.json_files.patch import (
    JsonFileError,
    JsonLimits,
    apply,
    decode,
    encode,
    resolve,
    validate_editable,
)
from drugpaper.json_files.schemas import CreateFile, History, PatchFile, ReadFile, ResetFile
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import (
    AgentSessionRow,
    AgentTaskRow,
    JsonFileRow,
    JsonFileVersionRow,
    utcnow,
)
from drugpaper.storage.base import BlobNotFound, BlobStore, sha256_hex


def receipt(row: JsonFileVersionRow, *, replayed: bool = False) -> dict[str, Any]:
    return {
        "file_id": row.file_id,
        "version_id": row.id,
        "version": row.version,
        "parent_version": row.parent_version,
        "before_sha256": row.base_sha256,
        "after_sha256": row.blob_ref,
        "blob_ref": row.blob_ref,
        "patch_blob_ref": row.patch_blob_ref,
        "bytes": row.byte_count,
        "operation_count": row.operation_count,
        "kind": row.kind,
        "writer_task_id": row.writer_task_id,
        "run_id": row.run_id,
        "request_id": row.request_id,
        "replayed": replayed,
        "committed": True,
        "changed": row.blob_ref != row.base_sha256,
        "created_at": row.created_at.isoformat(),
    }


def _summary(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {"type": "object", "count": len(value)}
    if isinstance(value, list):
        return {"type": "array", "count": len(value)}
    if isinstance(value, str):
        return {"type": "string", "characters": len(value)}
    return {"type": "null" if value is None else "boolean" if isinstance(value, bool) else "number"}


def fragment(value: Any, offset: int, limit: int) -> dict[str, Any]:
    """Never return an incomplete value as if it were complete JSON."""

    def small(item: Any) -> bool:
        # Tree/byte limits were checked when reading the immutable snapshot.

        return len(json.dumps(item, ensure_ascii=False)) <= 4000

    if offset == 0 and small(value):
        return {"value": value, "value_omitted": False, "has_more": False, **_summary(value)}
    entries: list[dict[str, Any]] = []
    if isinstance(value, dict):
        items = list(value.items())
    elif isinstance(value, list):
        items = list(enumerate(value))
    else:
        return {
            "value_omitted": True,
            "has_more": False,
            **_summary(value),
            "notice": "scalar exceeds preview budget; use the snapshot blob for complete content",
        }
    used = 0
    for key, item in items[offset : offset + limit]:
        row: dict[str, Any] = {"key": key, **_summary(item)}
        if len(json.dumps(row, ensure_ascii=False)) > 2000:
            raise JsonFileError("READ_LIMIT", "object key exceeds preview budget; inspect snapshot blob")
        if small(item):
            row["value"] = item
        else:
            row["value_omitted"] = True
        length = len(json.dumps(row, ensure_ascii=False))
        if used + length > 6000:
            if entries:
                break
            # A long key plus a small value may exceed the combined page budget.
            # Return its directory entry without the value so the cursor always advances.
            row.pop("value", None)
            row["value_omitted"] = True
            length = len(json.dumps(row, ensure_ascii=False))
        used += length
        entries.append(row)
    next_offset = offset + len(entries)
    return {
        "value_omitted": True,
        **_summary(value),
        "entries": entries,
        "offset": offset,
        "has_more": next_offset < len(items),
        "next_offset": next_offset if next_offset < len(items) else None,
    }


class JsonFileService:
    def __init__(
        self, db: Database, blobs_for: Callable[[str], BlobStore], limits: JsonLimits | None = None
    ) -> None:
        self.db, self.blobs_for = db, blobs_for
        self.limits = limits or JsonLimits()

    async def _scope(self, user: str, session: str, task: str | None = None) -> None:
        async with self.db.session(user) as sql:
            found = await sql.scalar(
                select(AgentSessionRow.id).where(
                    AgentSessionRow.id == session, AgentSessionRow.user_id == user
                )
            )
            if found is None:
                raise JsonFileError("NOT_FOUND", "session not found", 404)
            if task is not None:
                found = await sql.scalar(
                    select(AgentTaskRow.id).where(
                        AgentTaskRow.id == task,
                        AgentTaskRow.session_id == session,
                        AgentTaskRow.user_id == user,
                    )
                )
                if found is None:
                    raise JsonFileError("NOT_FOUND", "writer task not found in session", 404)

    async def _file(self, user: str, session: str, file_id: str) -> JsonFileRow:
        async with self.db.session(user) as sql:
            row = await sql.scalar(
                select(JsonFileRow).where(
                    JsonFileRow.id == file_id, JsonFileRow.user_id == user, JsonFileRow.session_id == session
                )
            )
            if row is None:
                raise JsonFileError("NOT_FOUND", "JSON file not found", 404)
            return row

    async def _version(self, user: str, session: str, file_id: str, version: int) -> JsonFileVersionRow:
        async with self.db.session(user) as sql:
            row = await sql.scalar(
                select(JsonFileVersionRow).where(
                    JsonFileVersionRow.file_id == file_id,
                    JsonFileVersionRow.user_id == user,
                    JsonFileVersionRow.session_id == session,
                    JsonFileVersionRow.version == version,
                )
            )
            if row is None:
                raise JsonFileError("NOT_FOUND", "JSON version not found", 404)
            return row

    async def _load(self, user: str, ref: str, *, audit: bool = False) -> Any:
        try:
            raw = await self.blobs_for(user).get(ref)
        except BlobNotFound as exc:
            raise JsonFileError("SOURCE_NOT_FOUND", "snapshot blob missing", 404) from exc
        if sha256_hex(raw) != ref:
            raise JsonFileError("CORRUPT_SNAPSHOT", "snapshot hash mismatch", 500)
        return await asyncio.to_thread(
            decode,
            raw,
            JsonLimits(max_bytes=self.limits.max_patch_bytes, max_depth=self.limits.max_depth + 4)
            if audit
            else self.limits,
        )

    async def _put(self, user: str, raw: bytes) -> str:
        ref = await self.blobs_for(user).put(raw, "application/json")
        if ref != sha256_hex(raw):
            raise JsonFileError("PERSIST_FAILED", "BlobStore returned an inconsistent content reference", 500)
        return ref

    async def _audit(self, data: Any) -> bytes:
        return await asyncio.to_thread(
            encode,
            data,
            JsonLimits(max_bytes=self.limits.max_patch_bytes, max_depth=self.limits.max_depth + 4),
        )

    async def create(self, user: str, session: str, body: CreateFile) -> dict[str, Any]:
        await self._scope(user, session, body.writer_task_id)
        initial = await self._load(user, body.initial_blob_ref) if body.initial_blob_ref else body.initial
        await asyncio.to_thread(validate_editable, initial, body.editable_paths)
        raw = await asyncio.to_thread(encode, initial, self.limits)
        audit = {
            "kind": "initialize",
            "initial_sha256": sha256_hex(raw),
            "writer_task_id": body.writer_task_id,
            "editable_paths": body.editable_paths,
        }
        audit_raw = await self._audit(audit)
        fingerprint = sha256_hex(audit_raw)
        async with self.db.session(user) as sql:
            existing = await sql.scalar(
                select(JsonFileRow).where(
                    JsonFileRow.user_id == user,
                    JsonFileRow.session_id == session,
                    JsonFileRow.logical_key == body.logical_key,
                )
            )
        if existing:
            if existing.creation_fingerprint != fingerprint:
                raise JsonFileError(
                    "INITIALIZATION_CONFLICT", "logical key already exists with different initialization", 409
                )
            return receipt(await self._version(user, session, existing.id, 1), replayed=True)
        ref, patch_ref = await self._put(user, raw), await self._put(user, audit_raw)
        file_id = new_id("jfile")
        version = JsonFileVersionRow(
            id=new_id("jver"),
            user_id=user,
            session_id=session,
            file_id=file_id,
            version=1,
            parent_version=None,
            base_sha256=None,
            blob_ref=ref,
            patch_blob_ref=patch_ref,
            byte_count=len(raw),
            operation_count=0,
            kind="initialize",
            request_id="initialize",
            request_fingerprint=fingerprint,
            writer_task_id=body.writer_task_id,
            created_at=utcnow(),
        )
        try:
            async with self.db.session(user) as sql:
                sql.add(
                    JsonFileRow(
                        id=file_id,
                        user_id=user,
                        session_id=session,
                        logical_key=body.logical_key,
                        writer_task_id=body.writer_task_id,
                        editable_paths=body.editable_paths,
                        creation_fingerprint=fingerprint,
                        head_version=1,
                        head_sha256=ref,
                    )
                )
                await sql.flush()
                sql.add(version)
        except IntegrityError:
            # A simultaneous identical initialization is an idempotent replay.
            async with self.db.session(user) as sql:
                existing = await sql.scalar(
                    select(JsonFileRow).where(
                        JsonFileRow.user_id == user,
                        JsonFileRow.session_id == session,
                        JsonFileRow.logical_key == body.logical_key,
                    )
                )
            if existing is None or existing.creation_fingerprint != fingerprint:
                raise JsonFileError(
                    "INITIALIZATION_CONFLICT", "concurrent initialization conflict", 409
                ) from None
            return receipt(await self._version(user, session, existing.id, 1), replayed=True)
        return receipt(version)

    async def read(self, user: str, session: str, args: ReadFile) -> dict[str, Any]:
        file = await self._file(user, session, args.file_id)
        version = await self._version(user, session, file.id, args.version or file.head_version)
        ref = version.blob_ref if args.part == "document" else version.patch_blob_ref
        value = await self._load(user, ref, audit=args.part == "patch")
        view = await asyncio.to_thread(fragment, resolve(value, args.pointer), args.offset, args.limit)
        return {
            **receipt(version),
            "logical_key": file.logical_key,
            "editable_paths": file.editable_paths,
            "head_version_at_read": file.head_version,
            "part": args.part,
            "content_blob_ref": ref,
            "pointer": args.pointer,
            **view,
        }

    async def history(self, user: str, session: str, args: History) -> dict[str, Any]:
        await self._file(user, session, args.file_id)
        async with self.db.session(user) as sql:
            query = select(JsonFileVersionRow).where(
                JsonFileVersionRow.file_id == args.file_id,
                JsonFileVersionRow.user_id == user,
                JsonFileVersionRow.session_id == session,
            )
            if args.before_version is not None:
                query = query.where(JsonFileVersionRow.version < args.before_version)
            rows = list(
                (
                    await sql.scalars(query.order_by(JsonFileVersionRow.version.desc()).limit(args.limit + 1))
                ).all()
            )
        more = len(rows) > args.limit
        rows = rows[: args.limit]
        return {
            "file_id": args.file_id,
            "versions": [receipt(row) for row in rows],
            "has_more": more,
            "next_before_version": rows[-1].version if more else None,
        }

    async def list_files(self, user: str, session: str, after: str = "", limit: int = 10) -> dict[str, Any]:
        await self._scope(user, session)
        async with self.db.session(user) as sql:
            rows = list(
                (
                    await sql.scalars(
                        select(JsonFileRow)
                        .where(
                            JsonFileRow.user_id == user,
                            JsonFileRow.session_id == session,
                            JsonFileRow.id > after,
                        )
                        .order_by(JsonFileRow.id)
                        .limit(limit + 1)
                    )
                ).all()
            )
        more = len(rows) > limit
        rows = rows[:limit]
        return {
            "files": [
                {
                    "file_id": r.id,
                    "logical_key": r.logical_key,
                    "version": r.head_version,
                    "sha256": r.head_sha256,
                    "writer_task_id": r.writer_task_id,
                }
                for r in rows
            ],
            "has_more": more,
            "next_after": rows[-1].id if more else None,
        }

    async def _replay(
        self, user: str, session: str, file_id: str, request: str, fingerprint: str
    ) -> dict[str, Any] | None:
        async with self.db.session(user) as sql:
            prior = await sql.scalar(
                select(JsonFileVersionRow).where(
                    JsonFileVersionRow.file_id == file_id,
                    JsonFileVersionRow.user_id == user,
                    JsonFileVersionRow.session_id == session,
                    JsonFileVersionRow.request_id == request,
                )
            )
        if prior is None:
            return None
        if prior.request_fingerprint != fingerprint:
            raise JsonFileError("IDEMPOTENCY_CONFLICT", "request_id already used for different input", 409)
        return receipt(prior, replayed=True)

    async def _commit(
        self,
        user: str,
        session: str,
        file: JsonFileRow,
        *,
        expected_version: int,
        expected_sha256: str,
        request_id: str,
        fingerprint: str,
        raw: bytes,
        audit_raw: bytes,
        kind: str,
        count: int,
        writer: str,
        run_id: str | None,
    ) -> dict[str, Any]:
        ref, audit_ref = await self._put(user, raw), await self._put(user, audit_raw)
        version = JsonFileVersionRow(
            id=new_id("jver"),
            user_id=user,
            session_id=session,
            file_id=file.id,
            version=expected_version + 1,
            parent_version=expected_version,
            base_sha256=expected_sha256,
            blob_ref=ref,
            patch_blob_ref=audit_ref,
            byte_count=len(raw),
            operation_count=count,
            kind=kind,
            request_id=request_id,
            request_fingerprint=fingerprint,
            writer_task_id=writer,
            run_id=run_id,
            created_at=utcnow(),
        )
        # First SQL statement is UPDATE: SQLite avoids a stale read->write snapshot upgrade.
        async with self.db.session(user) as sql:
            updated = await sql.execute(
                update(JsonFileRow)
                .where(
                    JsonFileRow.id == file.id,
                    JsonFileRow.user_id == user,
                    JsonFileRow.session_id == session,
                    JsonFileRow.writer_task_id == file.writer_task_id,
                    JsonFileRow.head_version == expected_version,
                    JsonFileRow.head_sha256 == expected_sha256,
                )
                .values(
                    head_version=version.version, head_sha256=ref, writer_task_id=writer, updated_at=utcnow()
                )
            )
            if updated.rowcount != 1:  # type: ignore[attr-defined]
                # Recheck after CAS (another request may have just committed the same id).
                prior = await sql.scalar(
                    select(JsonFileVersionRow).where(
                        JsonFileVersionRow.file_id == file.id,
                        JsonFileVersionRow.user_id == user,
                        JsonFileVersionRow.session_id == session,
                        JsonFileVersionRow.request_id == request_id,
                    )
                )
                if prior is not None and prior.request_fingerprint == fingerprint:
                    return receipt(prior, replayed=True)
                if prior is not None:
                    raise JsonFileError("IDEMPOTENCY_CONFLICT", "request_id used for different input", 409)
                raise JsonFileError(
                    "VERSION_CONFLICT", "file advanced; reread latest version before editing", 409
                )
            sql.add(version)
        return receipt(version)

    async def patch(
        self,
        user: str,
        session: str,
        file_id: str,
        writer: str,
        body: PatchFile,
        *,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        file = await self._file(user, session, file_id)
        if file.writer_task_id != writer:
            raise JsonFileError("WRITER_DENIED", "only the assigned writer task may edit this file", 403)
        audit_raw = await self._audit({"kind": "patch", **body.model_dump(by_alias=True)})
        fingerprint = sha256_hex(audit_raw)
        prior = await self._replay(user, session, file_id, body.request_id, fingerprint)
        if prior:
            return prior
        if file.head_version != body.expected_version or file.head_sha256 != body.expected_sha256:
            raise JsonFileError(
                "VERSION_CONFLICT", "file advanced; reread latest version before editing", 409
            )
        document = await self._load(user, file.head_sha256)
        _, raw = await asyncio.to_thread(apply, document, body.operations, file.editable_paths, self.limits)
        return await self._commit(
            user,
            session,
            file,
            expected_version=body.expected_version,
            expected_sha256=body.expected_sha256,
            request_id=body.request_id,
            fingerprint=fingerprint,
            raw=raw,
            audit_raw=audit_raw,
            kind="patch",
            count=len(body.operations),
            writer=writer,
            run_id=run_id,
        )

    async def reset(self, user: str, session: str, file_id: str, body: ResetFile) -> dict[str, Any]:
        """Host-only: start again from the original snapshot, retaining every old revision."""
        file = await self._file(user, session, file_id)
        await self._scope(user, session, body.writer_task_id)
        audit_raw = await self._audit({"kind": "reset", **body.model_dump()})
        fingerprint = sha256_hex(audit_raw)
        prior = await self._replay(user, session, file_id, body.request_id, fingerprint)
        if prior:
            return prior
        if file.head_version != body.expected_version or file.head_sha256 != body.expected_sha256:
            raise JsonFileError("VERSION_CONFLICT", "file advanced; reread before resetting", 409)
        initial = await self._version(user, session, file_id, 1)
        document = await self._load(user, initial.blob_ref)
        raw = await asyncio.to_thread(encode, document, self.limits)
        return await self._commit(
            user,
            session,
            file,
            expected_version=body.expected_version,
            expected_sha256=body.expected_sha256,
            request_id=body.request_id,
            fingerprint=fingerprint,
            raw=raw,
            audit_raw=audit_raw,
            kind="reset",
            count=0,
            writer=body.writer_task_id,
            run_id=None,
        )
