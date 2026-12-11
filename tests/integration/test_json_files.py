"""Actual PostgreSQL transactions, process races and restart visibility (isolated TEST_DATABASE_URL only)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from drugpaper.collaboration.service import CollaborationService
from drugpaper.domain.ids import new_id
from drugpaper.json_files.patch import JsonFileError
from drugpaper.json_files.schemas import CreateFile, History, PatchFile, ReadFile
from drugpaper.json_files.service import JsonFileService
from drugpaper.persistence.db import Database
from drugpaper.persistence.migrate import upgrade_async
from drugpaper.storage.localfs import LocalFsBlobStore

pytestmark = pytest.mark.integration
URL = os.environ.get("TEST_DATABASE_URL", "")
if not URL:
    pytest.skip("TEST_DATABASE_URL 未设置", allow_module_level=True)

WORKER = r"""
import asyncio,json,os
from pathlib import Path
from drugpaper.json_files.service import JsonFileService
from drugpaper.json_files.schemas import PatchFile
from drugpaper.json_files.patch import JsonFileError
from drugpaper.persistence.db import Database
from drugpaper.storage.localfs import LocalFsBlobStore
async def main():
    spec=json.loads(os.environ['JSON_RACE_SPEC']);db=Database(os.environ['TEST_DATABASE_URL'])
    class Writer(JsonFileService):
        async def _commit(self,*args,**kwargs):
            Path(spec['ready']).write_text('ready')
            for _ in range(1000):
                if Path(spec['gate']).exists():break
                await asyncio.sleep(.01)
            else:raise RuntimeError('gate timeout')
            return await super()._commit(*args,**kwargs)
    service=Writer(db,lambda user:LocalFsBlobStore(spec['blob_root'],user_id=user))
    try:
        out=await service.patch(spec['user'],spec['session'],spec['file'],spec['task'],PatchFile.model_validate(spec['body']))
        print(json.dumps({'ok':True,'receipt':out}),flush=True)
    except JsonFileError as exc:print(json.dumps({'ok':False,'code':exc.code}),flush=True)
    finally:await db.dispose()
asyncio.run(main())
"""


@pytest.mark.parametrize("same_request", [False, True])
async def test_postgres_multiprocess_json_cas(tmp_path: Path, same_request: bool) -> None:
    await upgrade_async(URL)
    db = Database(URL)
    user = new_id("json_test")
    blobs = lambda uid: LocalFsBlobStore(tmp_path / "blobs", user_id=uid)  # noqa: E731
    service = JsonFileService(db, blobs)
    collaboration = CollaborationService(db)
    session = await collaboration.create_session(goal={"test": "JSON CAS"}, user_id=user)
    task = await collaboration.create_task(
        session_id=session, agent_name="json_editor", description="edit", output_schema={}, user_id=user
    )
    initial = await service.create(
        user,
        session,
        CreateFile(
            logical_key="image",
            writer_task_id=task,
            editable_paths=["/data"],
            initial={"base": {"id": "fixed"}, "data": {"items": []}},
        ),
    )
    gate = tmp_path / "gate"
    processes: list[Any] = []
    try:
        for i in range(2):
            body = PatchFile(
                request_id="same" if same_request else f"request-{i}",
                expected_version=1,
                expected_sha256=initial["blob_ref"],
                operations=[{"op": "add", "path": "/data/items/-", "value": "x"}],
            )
            spec = {
                "ready": str(tmp_path / f"ready-{i}"),
                "gate": str(gate),
                "blob_root": str(tmp_path / "blobs"),
                "user": user,
                "session": session,
                "task": task,
                "file": initial["file_id"],
                "body": body.model_dump(by_alias=True),
            }
            env = {**os.environ, "JSON_RACE_SPEC": json.dumps(spec)}
            processes.append(
                await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    WORKER,
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            )
        for _ in range(1000):
            if all((tmp_path / f"ready-{i}").exists() for i in range(2)):
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("workers did not reach commit barrier")
        gate.write_text("commit")
        outcomes = []
        for process in processes:
            stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, stderr.decode()
            outcomes.append(json.loads(stdout))
        if same_request:
            assert all(o["ok"] for o in outcomes)
            assert outcomes[0]["receipt"]["version_id"] == outcomes[1]["receipt"]["version_id"]
        else:
            assert sum(o["ok"] for o in outcomes) == 1
            assert next(o for o in outcomes if not o["ok"])["code"] == "VERSION_CONFLICT"
        restarted = JsonFileService(Database(URL), blobs)
        try:
            read = await restarted.read(user, session, ReadFile(file_id=initial["file_id"]))
            assert read["version"] == 2 and read["value"]["data"]["items"] == ["x"]
            assert (
                len((await restarted.history(user, session, History(file_id=initial["file_id"])))["versions"])
                == 2
            )
            with pytest.raises(JsonFileError):
                await restarted.read("other-user", session, ReadFile(file_id=initial["file_id"]))
        finally:
            await restarted.db.dispose()
    finally:
        for process in processes:
            if process.returncode is None:
                process.kill()
                await process.wait()
        await db.dispose()
