"""Persist one bounded assembly delivery through the standard SkillRuntime."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillQuality, SkillResult

from .contracts import AssemblyInput, AssemblyOutput

ARTIFACT_TYPE = "molecule_assembly"
SKILL_ROOT = Path(__file__).resolve().parents[1]


async def execute_worker(inputs: AssemblyInput) -> AssemblyOutput:
    raw = inputs.model_dump_json().encode()
    if len(raw) > 256 * 1024:
        raise ValueError("ASSEMBLY_INPUT_LIMIT: request exceeds 256 KiB")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        "import sys; sys.path.insert(0,sys.argv[1]); from scripts.worker import main; main()",
        str(SKILL_ROOT),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.defpath, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(raw), timeout=45)
    except TimeoutError as exc:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise TimeoutError("ASSEMBLY_TIMEOUT: worker exceeded 45 seconds") from exc
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode != 0:
        details = stderr.decode("utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"ASSEMBLY_WORKER_FAILED: {details}")
    if len(stdout) > 4 * 1024 * 1024:
        raise ValueError("ASSEMBLY_OUTPUT_LIMIT: worker report exceeds 4 MiB")
    return AssemblyOutput.model_validate_json(stdout)


async def run(inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    request = AssemblyInput.model_validate(inputs)
    report = await execute_worker(request)
    payload = report.model_dump(mode="json")
    if report.status == "failed":
        report_ref = None
        if ctx.blobs is not None:
            report_ref = await ctx.blobs.put(
                json.dumps(payload, ensure_ascii=False).encode(), "application/json"
            )
        details = [f"{m.member_id}: {d.code}: {d.message}" for m in report.members for d in m.diagnostics]
        raise ValueError(f"ASSEMBLY_FAILED: {'; '.join(details)[:1500]}; report_blob_ref={report_ref}")
    needs_review = report.status != "resolved"
    return SkillResult(
        artifacts=[
            ArtifactDraft(
                artifact_type=ARTIFACT_TYPE,
                payload=payload,
                schema_name=ARTIFACT_TYPE,
                schema_version=report.schema_version,
                status="needs_review" if needs_review else "completed",
            )
        ],
        quality=SkillQuality(
            status="needs_review" if needs_review else "ok",
            warnings=[
                "Graph validation does not prove chemical identity, stereochemistry or source correctness."
            ],
        ),
    )
