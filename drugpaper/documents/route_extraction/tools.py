"""Host-owned preparation and material snapshots, through ToolRegistry."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from typing import Any

from pydantic import Field, model_validator
from sqlalchemy import select

from drugpaper.agent.runner import AgentDefinition
from drugpaper.agent.state import Budget
from drugpaper.documents.route_extraction.contracts import Strict
from drugpaper.domain.ids import new_id
from drugpaper.gateway.base import ToolCall
from drugpaper.json_files.schemas import CreateFile
from drugpaper.json_files.service import JsonFileService
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import DocumentRow
from drugpaper.storage.base import BlobStore, sha256_hex
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool
from drugpaper.tools.registry import ToolRegistry


class PrepareInput(Strict):
    block_ref: str = Field(pattern=r"^blk:\d+:\d+$")
    classification_id: str = Field(min_length=1, max_length=64)
    request_id: str = Field(min_length=1, max_length=70)


def extractor_definition() -> AgentDefinition:
    return AgentDefinition(
        name="route_extractor",
        description="按已核实分类解析单张流程图，保存可审查的结构化结果。需要session_id/task_id及文档scope。",
        system_prompt=(
            "只处理宿主指定的一张图。先list/inspect_figure_classification核对当前分类；支持Synthetic_Scheme_Single和Synthetic_Scheme_Multi，保留真实分类。图中所有独立路线、分支和共享中间体均在同一route中表达，不能只取一条。"
            "调用prepare_route_extraction创建来源冻结的工作文件，再显式调用single_route_extract。准备结果skill_call给出绑定正确的调用模板，保留目标并补充执行模式等选项。必须使用准备工具返回的file_id同时填写target_ref和inputs.file_id；target_ref不能填block_ref或图像引用。调用形态为{target_ref:返回的file_id,inputs:{file_id:同一个file_id,mode:执行模式,...}}。"
            "默认structure_only；with_hydration必须由调用方给出format_check_limit。"
            "回填前节点、通式骨架及图像型取代基只用molecule_index占位，跨图或新目录必须带catalog_ref；node id不是检测index。"
            "不得在第一阶段写入SMILES/eSMILES或让模型重新生成、手抄已有结构。"
            "结构批准后由宿主按冻结目录和index读取已保存结构，完整成员SMILES只取真实拼接工具结果；缺失保留缺口。"
            "Skill内部自主补证/Patch，不要每次修改就调用审查。只报告真实文件版本、产物状态和缺口。"
            "用户要求可视化已有结果时，按真实artifact_id调用show_route_graph，并将返回url作为Markdown链接给用户；"
            "已有artifact_id则先展示，不重新提取。新解析需先成功保存产物，再请求展示，不自行重建图数据。"
        ),
        tools=[],
        scope_tools=[
            "list_figure_classifications",
            "inspect_figure_classification",
            "prepare_route_extraction",
            "single_route_extract",
            "show_route_graph",
            "read_json",
            "list_json_versions",
        ],
        include_skills=False,
        budget=Budget(max_steps=8, max_model_calls=8, max_tool_calls=12, max_wall_time_s=3600),
    )


def preparation_tool(
    db: Database,
    files: JsonFileService,
    blobs_for: Callable[[str], BlobStore],
    registry: ToolRegistry,
) -> Tool:
    @tool(
        "prepare_route_extraction",
        "冻结当前单路线或多路线图分类、标注图与分子目录，创建会话JSON工作文件；需要宿主分配session/task。写Blob与JSON历史。",
        side_effect="write_fact",
        timeout_s=60,
        max_output_chars=5000,
    )
    async def prepare(ctx: ToolContext, args: PrepareInput) -> ToolResult:
        if not ctx.session_id or not ctx.task_id or not ctx.scope_id:
            return ToolResult(ok=False, error="SESSION_TASK_DOCUMENT_REQUIRED")

        async def invoke(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            result = await registry.invoke(
                ctx,
                ToolCall(id=new_id("call"), name=name, arguments=arguments),
                allowed={name},
                truncate=False,
            )
            if not result.ok or result.data is None:
                raise ValueError(f"{name}: {result.error}")
            return result.data

        try:
            classification = await invoke(
                "inspect_figure_classification", {"classification_id": args.classification_id}
            )
            output = classification["output"]
            source = classification["source"]
            if (
                not classification["is_current"]
                or classification["review_required"]
                or output["decision"] != "classified"
                or output["primary_category"] not in {"Synthetic_Scheme_Single", "Synthetic_Scheme_Multi"}
            ):
                raise ValueError("CLASSIFICATION_NOT_ELIGIBLE")
            if source["block_ref"] != args.block_ref:
                raise ValueError("CLASSIFICATION_TARGET_MISMATCH")
            material = await invoke("inspect_layout_block", {"block_ref": args.block_ref})
            if (
                material["source_blob_ref"] != source["source_image_blob_ref"]
                or material["layout_blob_ref"] != source["layout_blob_ref"]
            ):
                raise ValueError("SOURCE_STALE")
            async with db.session(ctx.user_id) as sql:
                row = await sql.scalar(
                    select(DocumentRow).where(
                        DocumentRow.id == ctx.scope_id, DocumentRow.user_id == ctx.user_id
                    )
                )
                if row is None:
                    raise ValueError("DOCUMENT_NOT_FOUND")
                molecular = row.molecular_result or {}
                generation = row.parse_generation
            figures = [
                f
                for f in molecular.get("figures", [])
                if f.get("blob_ref") == material["source_blob_ref"]
                and f.get("img_path") == material["img_path"]
            ]
            if len(figures) > 1:
                raise ValueError("AMBIGUOUS_MOLECULAR_CATALOG")
            catalog = (
                figures[0]
                if figures
                else {"blob_ref": material["source_blob_ref"], "molecules": [], "status": "missing"}
            )
            initial: dict[str, Any] = {
                "identity": {
                    "schema_version": "route-draft-1",
                    "session_id": ctx.session_id,
                    "task_id": ctx.task_id,
                },
                "source": {
                    "document_id": ctx.scope_id,
                    "parse_generation": generation,
                    "block_ref": args.block_ref,
                    "classification_id": args.classification_id,
                    "layout_blob_ref": material["layout_blob_ref"],
                    "source_image_blob_ref": material["source_blob_ref"],
                    "annotated_image": material["image"],
                },
                "molecule_catalog": catalog,
                "route": {"nodes": {}, "steps": {}, "catalog_roles": {}, "evidence": {}, "unresolved": []},
                "hydration": {"nodes": {}, "members": {}, "unresolved": []},
            }
            raw = json.dumps(initial, ensure_ascii=False).encode()
            initial_ref = await blobs_for(ctx.user_id).put(raw, "application/json")
            receipt = await files.create(
                ctx.user_id,
                ctx.session_id,
                CreateFile(
                    logical_key=f"route:{args.request_id}",
                    writer_task_id=ctx.task_id,
                    editable_paths=["/route", "/hydration"],
                    initial_blob_ref=initial_ref,
                ),
            )
            return ToolResult(
                ok=True,
                data={
                    **receipt,
                    "source_bundle_ref": initial_ref,
                    "source_sha256": sha256_hex(raw),
                    "skill_call": {
                        "name": "single_route_extract",
                        "arguments": {
                            "target_ref": receipt["file_id"],
                            "inputs": {"file_id": receipt["file_id"]},
                        },
                    },
                },
                refs=[receipt["file_id"], receipt["blob_ref"], initial_ref],
            )
        except (ValueError, KeyError) as exc:
            return ToolResult(ok=False, error=str(exc))

    return prepare


class AssemblyToolInput(Strict):
    request: dict[str, Any] | None = None
    report_blob_ref: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=10, ge=1, le=20)
    file_id: str | None = Field(default=None, min_length=1, max_length=64)
    node_id: str | None = Field(default=None, min_length=1, max_length=100)
    member_ids: list[str] | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def exactly_one(self) -> AssemblyToolInput:
        if self.request is None and self.report_blob_ref is None:
            raise ValueError(
                "REQUEST_OR_REPORT_REQUIRED: provide request={} when using file_id + node_id "
                "to read approved members automatically; include request.adaptation when a plan "
                "is needed. To read a saved report instead, provide report_blob_ref only."
            )
        if self.request is not None and self.report_blob_ref is not None:
            raise ValueError("REQUEST_REPORT_CONFLICT: provide request or report_blob_ref, not both")
        if bool(self.file_id) != bool(self.node_id) or (self.report_blob_ref and self.file_id):
            raise ValueError("file_id + node_id only bind an assembly request")
        if self.member_ids is not None and (not self.file_id or (self.request and "members" in self.request)):
            raise ValueError("member_ids selects automatic members from a bound node; omit request.members")
        return self


def assembly_tool(
    package_root: Any, blobs_for: Callable[[str], BlobStore], files: JsonFileService | None = None
) -> Tool:
    """Deterministic worker invocation; never invokes SkillRuntime recursively."""
    import os
    import sys
    from pathlib import Path

    from jsonschema import Draft202012Validator

    package = Path(package_root).resolve()

    @tool(
        "assemble_route_molecules",
        "执行可信molecule_assemble包的确定性拼接worker，不调用模型或递归Skill；保存完整报告Blob。仅接收声明式操作计划。绑定自动成员调用仍必须显式给request={}，有位点计划时放request.adaptation；读取报告仅给report_blob_ref。",
        side_effect="compute",
        timeout_s=55,
        max_output_chars=12000,
    )
    async def assemble(ctx: ToolContext, args: AssemblyToolInput) -> ToolResult:
        async def report(out: bytes) -> ToolResult:
            payload = json.loads(out)
            Draft202012Validator(json.loads((package / "schemas/output.json").read_text())).validate(payload)
            ref = await blobs_for(ctx.user_id).put(out, "application/json")
            members = payload["members"]
            more = len(members) > args.offset + args.limit
            failed = payload["status"] == "failed" and args.report_blob_ref is None
            return ToolResult(
                ok=not failed,
                error=f"ASSEMBLY_FAILED: read saved diagnostics using report_blob_ref={ref}"
                if failed
                else None,
                data={
                    "report_blob_ref": ref,
                    "source_esmiles_sha256": payload.get("adaptation", {}).get("source_esmiles_sha256")
                    if isinstance(payload.get("adaptation"), dict)
                    else None,
                    "status": payload["status"],
                    "adaptation": payload.get("adaptation"),
                    "page": {
                        "offset": args.offset,
                        "limit": args.limit,
                        "returned": len(members[args.offset : args.offset + args.limit]),
                    },
                    "diagnostic_codes": sorted(
                        {d["code"] for member in members for d in member.get("diagnostics", [])}
                    ),
                    "members": members[args.offset : args.offset + args.limit],
                    "total": len(members),
                    "has_more": more,
                    "next_offset": args.offset + args.limit if more else None,
                },
                refs=[ref],
            )

        try:
            if args.report_blob_ref:
                return await report(await blobs_for(ctx.user_id).get(args.report_blob_ref))
            request = copy.deepcopy(args.request)
            if args.file_id and args.node_id:
                from drugpaper.documents.route_extraction.graph import bound_structure

                if files is None:
                    raise ValueError("BOUND_SOURCE_UNAVAILABLE")
                value, binding = await bound_structure(
                    files, blobs_for(ctx.user_id), ctx, args.file_id, args.node_id
                )
                assert request is not None
                if "scaffold_esmiles" in request and request["scaffold_esmiles"] != value:
                    raise ValueError("BOUND_SCAFFOLD_MISMATCH")
                request["scaffold_esmiles"] = value
                if "members" not in request:
                    source = json.loads(await blobs_for(ctx.user_id).get(binding["file_sha256"]))
                    groups = source["route"]["nodes"][args.node_id].get("groups", [])
                    selected = (
                        set(args.member_ids)
                        if args.member_ids is not None
                        else {g["variant_id"] for g in groups}
                    )
                    if (
                        not selected
                        or not selected <= {g["variant_id"] for g in groups}
                        or (args.member_ids is not None and len(selected) != len(args.member_ids))
                    ):
                        raise ValueError("UNKNOWN_OR_DUPLICATE_MEMBER_IDS")
                    members = []
                    for group in groups:
                        if group["variant_id"] not in selected:
                            continue
                        if any(v["kind"] != "text" for v in group["substituents"].values()):
                            raise ValueError(
                                "SOURCE_FRAGMENT_REQUIRES_EXPLICIT_MEMBERS: provide resolved fragment references"
                            )
                        members.append(
                            {
                                "member_id": group["variant_id"],
                                "definitions": {key: v["text"] for key, v in group["substituents"].items()},
                                "positions": group["positions"],
                                "evidence_refs": group["evidence"],
                            }
                        )
                    request["members"] = members
            if (
                isinstance(request, dict)
                and isinstance(request.get("adaptation"), dict)
                and isinstance(request.get("scaffold_esmiles"), str)
            ):
                request["adaptation"].setdefault(
                    "source_esmiles_sha256", sha256_hex(request["scaffold_esmiles"].encode())
                )
            validator = Draft202012Validator(json.loads((package / "schemas/input.json").read_text()))

            def details(error: Any) -> list[str]:
                if error.context:
                    return [message for child in error.context for message in details(child)]
                if error.validator == "type" and error.validator_value == "null":
                    return []
                pointer = "/" + "/".join(str(part) for part in error.absolute_path)
                return [f"{pointer}: {error.message}"]

            errors = [message for error in validator.iter_errors(request) for message in details(error)]
            if errors:
                raise ValueError("ASSEMBLY_INPUT_SCHEMA: " + "; ".join(errors[:12]))
            raw = json.dumps(request).encode()
            if len(raw) > 256 * 1024:
                raise ValueError("ASSEMBLY_INPUT_LIMIT")
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-c",
                "import sys;sys.path.insert(0,sys.argv[1]);from scripts.worker import main;main()",
                str(package),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={"PATH": os.defpath, "PYTHONIOENCODING": "utf-8"},
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(raw), 45)
            except BaseException:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
                raise
            if proc.returncode or len(out) > 4 * 1024 * 1024:
                raise ValueError(f"ASSEMBLY_WORKER_FAILED: {err.decode(errors='replace')[-1500:]}")
            return await report(out)
        except Exception as exc:
            return ToolResult(ok=False, error=f"ASSEMBLY_FAILED: {exc}")

    schema_path = package / "schemas/input.json"
    if schema_path.is_file():
        worker_schema = json.loads(schema_path.read_text())
        parameters = AssemblyToolInput.model_json_schema()
        parameters.setdefault("$defs", {}).update(worker_schema.pop("$defs", {}))
        worker_schema.pop("$schema", None)
        # A bound node supplies the exact frozen source; otherwise worker validation still requires it.
        worker_schema["required"] = [
            key for key in worker_schema.get("required", []) if key not in {"scaffold_esmiles", "members"}
        ]
        parameters["properties"]["request"] = {"anyOf": [worker_schema, {"type": "null"}]}

        def allow_host_hash(value: Any) -> None:
            if isinstance(value, dict):
                if "source_esmiles_sha256" in value.get("properties", {}):
                    value["required"] = [
                        key for key in value.get("required", []) if key != "source_esmiles_sha256"
                    ]
                for child in value.values():
                    allow_host_hash(child)
            elif isinstance(value, list):
                for child in value:
                    allow_host_hash(child)

        allow_host_hash(parameters)
        Draft202012Validator.check_schema(parameters)
        assemble.spec.parameters_schema = parameters
    return assemble


class StateInput(Strict):
    file_id: str = Field(min_length=1, max_length=64)
    expected_revision: int | None = Field(default=None, ge=1)
    state: dict[str, Any] | None = None


def state_tool(db: Database, files: JsonFileService) -> Tool:
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError

    from drugpaper.json_files.schemas import ReadFile
    from drugpaper.persistence.models import RouteExtractionRow

    @tool(
        "route_execution_state",
        "宿主内部保存/读取解析控制器检查点。只由可信Skill控制代码使用，不向解析模型开放；CAS保护并发及计数恢复。",
        side_effect="write_fact",
        timeout_s=30,
        max_output_chars=4000,
    )
    async def state(ctx: ToolContext, args: StateInput) -> ToolResult:
        if not ctx.capability_state.get("_trusted_skill_tool_call"):
            return ToolResult(ok=False, error="SKILL_CONTROLLER_ONLY")
        if not ctx.session_id or not ctx.task_id:
            return ToolResult(ok=False, error="SESSION_TASK_REQUIRED")
        receipt = await files.read(ctx.user_id, ctx.session_id, ReadFile(file_id=args.file_id))
        if receipt["writer_task_id"] != ctx.task_id:
            return ToolResult(ok=False, error="WRITER_MISMATCH")
        predicate = (
            RouteExtractionRow.id == args.file_id,
            RouteExtractionRow.user_id == ctx.user_id,
            RouteExtractionRow.session_id == ctx.session_id,
            RouteExtractionRow.task_id == ctx.task_id,
        )
        try:
            async with db.session(ctx.user_id) as sql:
                row = await sql.scalar(select(RouteExtractionRow).where(*predicate))
                if row is None:
                    if args.expected_revision is not None or args.state is not None:
                        return ToolResult(ok=False, error="STATE_NOT_INITIALIZED")
                    sql.add(
                        RouteExtractionRow(
                            id=args.file_id,
                            user_id=ctx.user_id,
                            session_id=ctx.session_id,
                            task_id=ctx.task_id,
                            owner_run_id=ctx.run_id,
                            revision=1,
                            state={},
                        )
                    )
                    return ToolResult(ok=True, data={"revision": 1, "state": {}})
                if row.owner_run_id != ctx.run_id:
                    return ToolResult(
                        ok=False, error="EXECUTION_OWNED_BY_OTHER_RUN: explicit recovery required"
                    )
                if args.state is None:
                    return ToolResult(ok=True, data={"revision": row.revision, "state": row.state})
                if args.expected_revision != row.revision:
                    return ToolResult(ok=False, error="STATE_VERSION_CONFLICT")
                if len(json.dumps(args.state)) > 1024 * 1024:
                    return ToolResult(ok=False, error="STATE_SIZE_LIMIT")
                next_revision = row.revision + 1
                result = await sql.scalar(
                    update(RouteExtractionRow)
                    .where(*predicate, RouteExtractionRow.revision == args.expected_revision)
                    .values(revision=next_revision, state=args.state)
                    .returning(RouteExtractionRow.id)
                )
                if result != args.file_id:
                    return ToolResult(ok=False, error="STATE_VERSION_CONFLICT")
                return ToolResult(ok=True, data={"revision": next_revision, "state": args.state})
        except IntegrityError:
            return ToolResult(ok=False, error="EXECUTION_CONFLICT")

    return state


class ImageMaterialInput(Strict):
    block_ref: str = Field(pattern=r"^blk:\d+:\d+$")
    recompute: bool = False
    recognize: bool = True
    catalog_ref: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=5, ge=1, le=5)


def image_material_tool(db: Database, registry: ToolRegistry, blobs_for: Callable[[str], BlobStore]) -> Tool:
    from drugpaper.documents.tools import _molecule_regions
    from drugpaper.tools.image_regions import annotate_image_regions

    @tool(
        "prepare_route_image",
        "读取单图标注材料与完整分子目录；recompute=true时仅按缺失环节调用远端检测/识别，生成任务内新目录和标注图，不覆盖文档结果。",
        side_effect="external_model",
        timeout_s=600,
        max_output_chars=24000,
    )
    async def prepare(ctx: ToolContext, args: ImageMaterialInput) -> ToolResult:
        async def invoke(name: str, values: dict[str, Any]) -> dict[str, Any]:
            result = await registry.invoke(
                ctx, ToolCall(id=new_id("call"), name=name, arguments=values), allowed={name}, truncate=False
            )
            if not result.ok or result.data is None:
                raise ValueError(f"{name}: {result.error}")
            return result.data

        try:
            material = await invoke("inspect_layout_block", {"block_ref": args.block_ref})
            async with db.session(ctx.user_id) as sql:
                row = await sql.scalar(
                    select(DocumentRow).where(
                        DocumentRow.id == ctx.scope_id, DocumentRow.user_id == ctx.user_id
                    )
                )
                if row is None:
                    raise ValueError("DOCUMENT_NOT_FOUND")
                figures = (row.molecular_result or {}).get("figures", [])
            matches = [
                f
                for f in figures
                if f.get("blob_ref") == material["source_blob_ref"]
                and f.get("img_path") == material["img_path"]
            ]
            if len(matches) > 1:
                raise ValueError("AMBIGUOUS_CATALOG")
            catalog = copy.deepcopy(matches[0]) if matches else None
            blobs = blobs_for(ctx.user_id)
            frozen: dict[str, Any] | None = None
            if args.catalog_ref:
                frozen = json.loads(await blobs.get(args.catalog_ref))
                if (
                    frozen.get("document_id") != ctx.scope_id
                    or frozen.get("block_ref", material["block_ref"]) != material["block_ref"]
                    or frozen.get("source_blob_ref") != material["source_blob_ref"]
                    or frozen.get("layout_blob_ref") != material["layout_blob_ref"]
                ):
                    raise ValueError("CATALOG_SOURCE_MISMATCH")
                catalog = frozen["catalog"]
                material["image"] = frozen["image"]
            if args.recompute:
                processing_errors: list[str] = []
                if catalog is None or not catalog.get("molecules"):
                    detected = await invoke("detect_molecules", {"blob_ref": material["source_blob_ref"]})
                    catalog = {
                        "blob_ref": material["source_blob_ref"],
                        "width": detected["width"],
                        "height": detected["height"],
                        "molecules": [
                            {"index": i, "bbox": d["bbox_xyxy"], "status": "detect_only"}
                            for i, d in enumerate(detected["detections"])
                        ],
                    }
                if len(catalog["molecules"]) > 128:
                    raise ValueError("MOLECULE_BUDGET_EXCEEDED")
                missing_crop = [m for m in catalog["molecules"] if not m.get("crop_blob_ref")]
                for start in range(0, len(missing_crop), 32):
                    crop_batch = missing_crop[start : start + 32]
                    try:
                        crops = await invoke(
                            "crop_image_regions",
                            {
                                "blob_ref": material["source_blob_ref"],
                                "regions": [{"bbox": m["bbox"]} for m in crop_batch],
                            },
                        )
                        if len(crops["regions"]) != len(crop_batch):
                            raise ValueError("CROP_ALIGNMENT_ERROR")
                        for mol, crop in zip(crop_batch, crops["regions"], strict=True):
                            mol["crop_blob_ref"] = crop["blob_ref"]
                    except ValueError as exc:
                        processing_errors.append(str(exc))
                        for mol in crop_batch:
                            mol.update(status="failed", error=str(exc))
                if args.recognize:
                    missing_structure = [
                        m
                        for m in catalog["molecules"]
                        if (m.get("status") != "recognized" or not (m.get("smi") or m.get("esmi")))
                        and m.get("crop_blob_ref")
                    ]
                    for start in range(0, len(missing_structure), 16):
                        batch = missing_structure[start : start + 16]
                        try:
                            result = await invoke(
                                "recognize_molecules",
                                {"blob_refs": [m["crop_blob_ref"] for m in batch], "rec_only": True},
                            )
                        except ValueError as exc:
                            processing_errors.append(str(exc))
                            for mol in batch:
                                mol.update(status="detect_only", error=str(exc))
                            continue
                        mapping = {r["input_index"]: r for r in result["results"]}
                        for i, mol in enumerate(batch):
                            if i not in mapping:
                                mol.update(status="failed", error="recognizer omitted input")
                                processing_errors.append(f"recognizer omitted index {mol['index']}")
                            else:
                                entry = mapping[i]
                                mol.update(
                                    status="recognized",
                                    recognition=entry,
                                    smi=entry.get("smi"),
                                    esmi=entry.get("esmi"),
                                    markush=entry.get("markush"),
                                    groups=entry.get("groups"),
                                )
                catalog["processing_errors"] = processing_errors
                catalog["processing_status"] = "partial" if processing_errors else "completed"
                width, height, regions = _molecule_regions(catalog, material["block_number"])
                annotated = await asyncio.to_thread(
                    annotate_image_regions,
                    await blobs.get(material["source_blob_ref"]),
                    width,
                    height,
                    regions,
                )
                image_ref = await blobs.put(annotated, "image/png")
                material["image"] = {"blob_ref": image_ref, "mime": "image/png"}
            raw = json.dumps(
                {
                    "document_id": ctx.scope_id,
                    "block_ref": material["block_ref"],
                    "img_path": material["img_path"],
                    "based_on_catalog_ref": args.catalog_ref if args.recompute else None,
                    "layout_blob_ref": material["layout_blob_ref"],
                    "source_blob_ref": material["source_blob_ref"],
                    "image": material["image"],
                    "catalog": catalog,
                },
                ensure_ascii=False,
            ).encode()
            catalog_ref = (
                args.catalog_ref
                if args.catalog_ref and not args.recompute
                else await blobs.put(raw, "application/json")
            )
            # Full catalog remains retrievable; truncation must be explicit.
            visible = catalog if len(raw) <= 18000 else None
            return ToolResult(
                ok=True,
                data={
                    "context_image": True,
                    "block_ref": material["block_ref"],
                    "image": material["image"],
                    "source_blob_ref": material["source_blob_ref"],
                    "catalog_ref": catalog_ref,
                    "catalog": visible,
                    "catalog_truncated": visible is None and catalog is not None,
                    "molecule_count": len(catalog["molecules"]) if catalog else None,
                    "processing_status": catalog.get("processing_status", "reused") if catalog else "missing",
                    "processing_errors": catalog.get("processing_errors", []) if catalog else [],
                    "molecules": catalog["molecules"][args.offset : args.offset + args.limit]
                    if catalog
                    else [],
                    "has_more": bool(catalog and len(catalog["molecules"]) > args.offset + args.limit),
                    "next_offset": args.offset + args.limit
                    if catalog and len(catalog["molecules"]) > args.offset + args.limit
                    else None,
                },
                refs=[material["image"]["blob_ref"], material["source_blob_ref"], catalog_ref],
            )
        except Exception as exc:
            return ToolResult(ok=False, error=f"IMAGE_MATERIAL_FAILED: {exc}")

    return prepare


class ReadMaterialInput(Strict):
    file_id: str = Field(min_length=1, max_length=64)
    result_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    pointer: str = Field(default="", max_length=2048)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=10, ge=1, le=20)


def material_reader_tool(db: Database, blobs_for: Callable[[str], BlobStore]) -> Tool:
    from drugpaper.json_files.patch import JsonFileError, resolve
    from drugpaper.persistence.models import RouteExtractionRow

    @tool(
        "read_route_material",
        "按固定result_ref及JSON Pointer读取本解析任务已有的原始工具证据；目录不是事实，读取内容后再引用。只读且有界。",
        max_output_chars=22000,
    )
    async def read(ctx: ToolContext, args: ReadMaterialInput) -> ToolResult:
        async with db.session(ctx.user_id) as sql:
            row = await sql.scalar(
                select(RouteExtractionRow).where(
                    RouteExtractionRow.id == args.file_id,
                    RouteExtractionRow.user_id == ctx.user_id,
                    RouteExtractionRow.session_id == ctx.session_id,
                    RouteExtractionRow.task_id == ctx.task_id,
                )
            )
        if row is None or not any(
            m["result_ref"] == args.result_ref for m in row.state.get("tool_materials", [])
        ):
            return ToolResult(ok=False, error="MATERIAL_NOT_IN_TASK")
        try:
            raw = await blobs_for(ctx.user_id).get(args.result_ref)
            if sha256_hex(raw) != args.result_ref:
                raise ValueError("MATERIAL_HASH_MISMATCH")
            value = resolve(json.loads(raw), args.pointer)
            total = len(value) if isinstance(value, (list, dict, str)) else 1
            if isinstance(value, list):
                fragment: Any = value[args.offset : args.offset + args.limit]
                consumed = len(fragment)
            elif isinstance(value, dict):
                fragment = dict(list(value.items())[args.offset : args.offset + args.limit])
                consumed = len(fragment)
            elif isinstance(value, str):
                fragment = value[args.offset : args.offset + 8000]
                consumed = len(fragment)
            else:
                fragment, consumed = value, 1
            data = {
                "result_ref": args.result_ref,
                "source_payload_sha256": args.result_ref,
                "pointer": args.pointer,
                "offset": args.offset,
                "total": total,
                "value": fragment,
                "has_more": args.offset + consumed < total,
                "next_offset": args.offset + consumed if args.offset + consumed < total else None,
            }
            if len(json.dumps(data, ensure_ascii=False)) > 20000:
                data.pop("value")
                data.update(
                    truncated=True,
                    keys=list(value)[:20] if isinstance(value, dict) else [],
                    notice="narrow pointer or limit; value omitted",
                )
            return ToolResult(ok=True, data=data, refs=[args.result_ref])
        except (JsonFileError, ValueError, KeyError) as exc:
            return ToolResult(ok=False, error=f"MATERIAL_READ_FAILED: {exc}")

    return read
