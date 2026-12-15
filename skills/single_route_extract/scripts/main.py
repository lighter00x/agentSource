"""Bounded autonomous parser with explicit, separately counted submissions."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from drugpaper.documents.route_extraction.context_projection import (
    hydration_focus,
    project_route_context,
    scope_hydration_turn,
)
from drugpaper.documents.route_extraction.contracts import (
    ConsistentReview as Review,
)
from drugpaper.documents.route_extraction.contracts import (
    ExtractionInput,
    IssueResponses,
    Route,
    has_required_members,
    route_gate,
)
from drugpaper.documents.route_extraction.fallback import (
    BeginFallback,
    InferAssembly,
    authorize_fallback,
    has_inference,
    inference_arguments,
    inferred_record,
)
from drugpaper.documents.route_extraction.fallback import FallbackAction as Action
from drugpaper.documents.route_extraction.fallback import FallbackHydration as Hydration
from drugpaper.documents.route_extraction.presentation_v21 import inline_route
from drugpaper.documents.route_extraction.review_consistency import (
    active_requirements,
    consistency_errors,
    digest,
    evidence_binding,
    matches,
    renamed_substituent_pointer,
    review_ledger,
)
from drugpaper.gateway.base import ChatRequest, ContentPart, ImagePart, Message, SchemaViolation, TextPart
from drugpaper.json_files.patch import JsonFileError, JsonLimits, Operation, apply, resolve
from drugpaper.skills.protocol import ArtifactDraft, SkillContext, SkillQuality, SkillResult
from drugpaper.storage.base import sniff_content_type

ROOT = Path(__file__).resolve().parents[1]
STRUCTURE_REVIEW_LIMIT = 5
VISIBLE_TOOLS = {
    "read_json",
    "search_document",
    "search_layout",
    "list_figures",
    "inspect_layout_block",
    "render_pages",
    "load_image",
    "explore_document",
    "assemble_route_molecules",
    "prepare_route_image",
    "read_route_material",
    "prepare_molecule_graph",
}


def schema_wire(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: schema_wire(item)
            for key, item in value.items()
            if key not in {"description", "title", "examples", "default"}
        }
    if isinstance(value, list):
        return [schema_wire(item) for item in value]
    return value


def leaf_changes(before: Any, after: Any, pointer: str) -> list[dict[str, Any]]:
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        ops = [
            {"op": "remove", "path": pointer + "/" + k.replace("~", "~0").replace("/", "~1")}
            for k in before.keys() - after.keys()
        ]
        for key, value in after.items():
            path = pointer + "/" + key.replace("~", "~0").replace("/", "~1")
            ops.extend(
                leaf_changes(before[key], value, path)
                if key in before
                else [{"op": "add", "path": path, "value": value}]
            )
        return ops
    if isinstance(before, list) and isinstance(after, list):
        ops = []
        for index in range(min(len(before), len(after))):
            ops.extend(leaf_changes(before[index], after[index], pointer + f"/{index}"))
        ops.extend(
            {"op": "remove", "path": pointer + f"/{index}"}
            for index in reversed(range(len(after), len(before)))
        )
        ops.extend({"op": "add", "path": pointer + "/-", "value": value} for value in after[len(before) :])
        return ops
    return [{"op": "replace", "path": pointer, "value": after}]


class Controller:
    def __init__(self, request: ExtractionInput, ctx: SkillContext) -> None:
        self.request, self.ctx = request, ctx
        self.state: dict[str, Any] = {}
        self.revision = 0
        self.document: dict[str, Any] = {}
        self.receipt: dict[str, Any] = {}
        self.prompts = {
            name: (ROOT / "prompts" / f"{name}.md").read_text() for name in ("parser", "assembly", "review")
        }

    async def checkpoint(self) -> None:
        self.state["model_observations"] = list(self.ctx.budget.observations)
        self.state["model_usage"] = self.ctx.budget.usage.model_dump()
        result = await self.ctx.tools.call(
            "route_execution_state",
            file_id=self.request.file_id,
            expected_revision=self.revision,
            state=self.state,
        )
        self.revision = result["revision"]

    async def read(self) -> None:
        if self.ctx.target_ref != self.request.file_id:
            raise ValueError(
                "TARGET_FILE_MISMATCH: target_ref must equal inputs.file_id from prepare_route_extraction"
            )
        result = await self.ctx.tools.call("read_json", file_id=self.request.file_id)
        if self.ctx.blobs is None:
            raise ValueError("BLOB_STORE_REQUIRED")
        raw = await self.ctx.blobs.get(result["blob_ref"])
        if hashlib.sha256(raw).hexdigest() != result["blob_ref"]:
            raise ValueError("WORKING_FILE_HASH_MISMATCH")
        if len(raw) > 512 * 1024:
            raise ValueError("ROUTE_DOCUMENT_TOO_LARGE")
        self.document = json.loads(raw)
        if self.document["identity"]["schema_version"] != "route-draft-1":
            raise ValueError("UNSUPPORTED_ROUTE_SCHEMA")
        if self.ctx.scope_id != self.document["source"]["document_id"]:
            raise ValueError("DOCUMENT_SCOPE_MISMATCH")
        self.receipt = result

    async def check_source(self) -> None:
        data = await self.ctx.tools.call(
            "inspect_figure_classification", classification_id=self.document["source"]["classification_id"]
        )
        source = self.document["source"]
        if (
            not data["is_current"]
            or data["output"]["decision"] != "classified"
            or data["output"]["primary_category"] not in {"Synthetic_Scheme_Single", "Synthetic_Scheme_Multi"}
            or data["source"]["source_image_blob_ref"] != source["source_image_blob_ref"]
            or data["source"]["layout_blob_ref"] != source["layout_blob_ref"]
            or data["review_required"]
        ):
            raise ValueError("SOURCE_STALE")

    async def catalogs(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        assert self.ctx.blobs is not None
        for material in self.state["tool_materials"]:
            if material["tool"] != "prepare_route_image":
                continue
            ref = material["data"]["catalog_ref"]
            raw = await self.ctx.blobs.get(ref)
            if hashlib.sha256(raw).hexdigest() != ref:
                raise ValueError("CATALOG_HASH_MISMATCH")
            snapshot = json.loads(raw)
            if snapshot["document_id"] != self.ctx.scope_id:
                raise ValueError("CATALOG_SCOPE_MISMATCH")
            if snapshot["catalog"] is not None:
                result[ref] = snapshot["catalog"]
        return result

    def focused_node(self) -> str | None:
        if self.state["phase"] != "hydration":
            return None
        focus = hydration_focus(self.document, self.state["history"], prioritize_pending=True)
        return focus or next(
            (
                key
                for key, node in self.document["hydration"]["nodes"].items()
                if node["status"] != "resolved"
            ),
            None,
        )

    async def visual_messages(self, *, review: bool = False) -> list[Message]:
        focus = self.focused_node()

        def graph_scope(material: dict[str, Any]) -> tuple[str | None, str | None]:
            data = material["data"]
            return (data.get("source_binding") or {}).get("node_id"), data.get("source_esmiles_sha256")

        graph_materials = [m for m in self.state["tool_materials"] if m["tool"] == "prepare_molecule_graph"]
        latest_graphs = {graph_scope(m): m["result_ref"] for m in graph_materials}
        recent_ref = self.state["feedback"].get("result_ref")
        focused_source = self.document["hydration"]["nodes"].get(focus, {}).get("raw_structure")
        focused_hash = (
            hashlib.sha256(focused_source["value"].encode()).hexdigest() if focused_source else None
        )
        all_graph_images = {m["data"]["image"]["blob_ref"] for m in graph_materials if m["data"].get("image")}
        current_graph_images = {
            m["data"]["image"]["blob_ref"]
            for m in graph_materials
            if m["data"].get("image")
            and (
                self.state["phase"] != "hydration"
                or m["result_ref"] == recent_ref
                or (focus is not None and graph_scope(m)[0] == focus)
                or (focused_hash is not None and graph_scope(m) == (None, focused_hash))
            )
            and latest_graphs[graph_scope(m)] == m["result_ref"]
        }
        original_ref = self.document["source"]["source_image_blob_ref"]
        annotated_ref = self.document["source"]["annotated_image"]["blob_ref"]
        focused = not review and focus is not None and focus in self.document["route"]["nodes"]
        focused_evidence_images: set[str] = set()
        if focused:
            node = self.document["route"]["nodes"][focus]
            evidence_ids = {
                key for item in [node, *node.get("groups", [])] for key in item.get("evidence", [])
            }
            for key in evidence_ids:
                evidence = self.document["route"]["evidence"].get(key, {})
                if (
                    evidence.get("kind") == "image_region"
                    and evidence["source_image_blob_ref"] != annotated_ref
                ):
                    focused_evidence_images.add(evidence["source_image_blob_ref"])
            for record in self.state["tool_materials"]:
                if record.get("focus_node_id") == focus or record["result_ref"] == recent_ref:
                    data = record["data"]
                    for ref in (data.get("source_blob_ref"), (data.get("image") or {}).get("blob_ref")):
                        if isinstance(ref, str):
                            focused_evidence_images.add(ref)
        refs = [
            original_ref,
            *([] if focused else [annotated_ref]),
            *[
                ref
                for ref in self.state["image_refs"]
                if (ref not in all_graph_images and (not focused or ref in focused_evidence_images))
                or (not review and ref in current_graph_images)
            ],
        ]
        prefix: list[ContentPart] = []
        parts: list[ContentPart] = []
        assert self.ctx.blobs is not None
        image_bytes = 0
        for ref in dict.fromkeys(refs):
            raw = await self.ctx.blobs.get(ref)
            image_bytes += len(raw)
            if image_bytes > 20 * 1024 * 1024:
                raise ValueError("IMAGE_INPUT_BUDGET_EXHAUSTED")
            mime = sniff_content_type(raw)
            if not mime.startswith("image/"):
                raise ValueError("INVALID_IMAGE_MATERIAL")
            target = prefix if ref == original_ref else parts
            target.extend(
                [
                    TextPart(text=f"image_blob_ref={ref}"),
                    ImagePart(data_b64=base64.b64encode(raw).decode(), mime=mime),
                ]
            )
        text_sources = {
            e["source_ref"] for e in self.document["route"]["evidence"].values() if e.get("kind") == "text"
        }
        tool_materials = []
        seen_materials: set[tuple[str, str]] = set()
        for item in self.state["tool_materials"]:
            material_key = (
                item["tool"],
                item["data"]["report_blob_ref"]
                if item["tool"] == "assemble_route_molecules"
                else item["result_ref"],
            )
            if material_key in seen_materials:
                continue
            seen_materials.add(material_key)
            if (
                item["tool"] == "prepare_molecule_graph"
                and latest_graphs[graph_scope(item)] != item["result_ref"]
            ):
                tool_materials.append(
                    {
                        "tool": item["tool"],
                        "result_ref": item["result_ref"],
                        "discovery_only": True,
                        "read_with": "read_route_material",
                    }
                )
                continue
            if review and item["tool"] in {
                "assemble_route_molecules",
                "explore_document",
                "prepare_molecule_graph",
            }:
                continue
            if item["tool"] == "assemble_route_molecules":
                tool_materials.append(
                    {
                        "tool": item["tool"],
                        "result_ref": item["result_ref"],
                        "data": {key: value for key, value in item["data"].items() if key != "members"},
                        "read_with": "assemble_route_molecules(report_blob_ref, offset, limit); saved report, no worker rerun",
                    }
                )
                continue
            if (
                item["tool"] in {"search_document", "search_layout", "list_figures"}
                and item["result_ref"] not in text_sources
            ):
                tool_materials.append(
                    {
                        "tool": item["tool"],
                        "result_ref": item["result_ref"],
                        "discovery_only": True,
                        "read_with": "read_route_material",
                    }
                )
            else:
                tool_materials.append(item)
        material = {
            "phase": self.state["phase"],
            "working_file": {
                "file_id": self.request.file_id,
                "version": self.receipt["version"],
                "sha256": self.receipt["blob_ref"],
            },
            "execution": {
                "mode": self.request.mode,
                "format_check_limit": self.request.format_check_limit,
                "actions_used": self.state["actions"],
                "max_actions": self.request.max_actions,
            },
            "review_snapshot": {
                "file_version": self.receipt["version"],
                "file_sha256": self.receipt["blob_ref"],
                "route_digest": digest(self.document["route"]),
                "target_scope": "Only the target source image defines graph nodes and arrows; supplementary sources fill missing identities/member mappings, not extra routes.",
            },
            "document": {
                key: value for key, value in self.document.items() if not (review and key == "hydration")
            },
            "tool_materials": tool_materials,
        }
        if not review and self.state["phase"] == "hydration":
            material["document"] = copy.deepcopy(material["document"])
            omitted = []
            for variant, member in material["document"]["hydration"]["members"].items():
                if member["status"] == "resolved":
                    for field in ("candidates", "normalized_structure", "diagnostics", "raw_structure"):
                        member.pop(field, None)
                    omitted.append("/hydration/members/" + variant.replace("~", "~0").replace("/", "~1"))
            material["resolved_details_omitted"] = {
                "pointers": omitted,
                "read_with": "read_json on working_file.file_id; context projection only, authoritative JSON retains all structures/candidates",
            }
        if review:
            material["prior_review_requirements"] = review_ledger(self.state["reports"])
            invalid = next(
                (r for r in reversed(self.state["reports"]) if r["kind"] == "invalid_structure_review"), None
            )
            if invalid and invalid["route_digest"] == digest(self.document["route"]):
                material["review_validation_errors"] = invalid["errors"]
        if not review:
            route = Route.model_validate(self.document["route"])
            feedback = self.state["feedback"]
            ref = feedback.get("result_ref")
            if (
                ref
                and "tool_result" in feedback
                and any(
                    item["result_ref"] == ref and item.get("data") == feedback["tool_result"]
                    for item in tool_materials[-2:]
                )
            ):
                feedback = {key: value for key, value in feedback.items() if key != "tool_result"}
                feedback["result_in_tool_materials"] = ref
            indices = {m["index"] for m in self.document["molecule_catalog"]["molecules"]}
            catalog_indices = {
                ref: {m["index"] for m in catalog["molecules"]}
                for ref, catalog in (await self.catalogs()).items()
            }
            material.update(
                {
                    "self_check": {
                        "structure_gaps": route_gate(route, indices, catalog_indices),
                        "generic_members": [
                            {"node_id": key, "count": len(node.groups), "references": node.references}
                            for key, node in route.nodes.items()
                            if node.kind == "generic"
                        ],
                    },
                    "feedback": feedback,
                    "last_structure_review": next(
                        (
                            report
                            for report in reversed(self.state["reports"])
                            if report["kind"] == "structure_review"
                        ),
                        None,
                    ),
                    "last_format_check": next(
                        (
                            report
                            for report in reversed(self.state["reports"])
                            if report["kind"] == "format_check"
                        ),
                        None,
                    ),
                    "history": [
                        {"action": a["action"], "reason": a["reason"]} for a in self.state["history"][-8:]
                    ],
                    "last_action": self.state["history"][-1]
                    if self.state["history"] and "action_error" in self.state["feedback"]
                    else None,
                    "tool_schemas": {
                        name: schema_wire(schema["parameters"])
                        for name, schema in self.ctx.extras.get("tool_schemas", {}).items()
                        if name in VISIBLE_TOOLS
                        and (
                            name not in {"assemble_route_molecules", "prepare_molecule_graph"}
                            or self.state["phase"] == "hydration"
                        )
                    },
                    "structure_reviews_used": self.state["structure_reviews"],
                    "structure_review_limit": STRUCTURE_REVIEW_LIMIT,
                    "review_pointer_rebindings": [
                        report
                        for report in self.state["reports"]
                        if report["kind"] == "issue_pointer_rebinding"
                    ],
                    "format_checks_used": self.state["format_checks"],
                    "hydration_submission_gaps": self.hydration_submission_errors()
                    if self.state["phase"] == "hydration"
                    else [],
                    "assembly_fallback": self.state.get("assembly_fallback"),
                    "issue_responses": self.state.get("issue_responses", {}),
                    "issue_response_schema": schema_wire(IssueResponses.model_json_schema()),
                }
            )
        material = project_route_context(material, focus_node_id=focus if not review else None, compact=True)
        if focused and focus is not None:
            topology, material = scope_hydration_turn(material, focus)
            prefix.insert(0, TextPart(text=json.dumps(topology, ensure_ascii=False, separators=(",", ":"))))
        schemas = material.pop("tool_schemas", None)
        text = json.dumps(material, ensure_ascii=False, separators=(",", ":"))
        parts.insert(0, TextPart(text=text))
        prompt = self.prompts["review" if review else "parser"]
        if not review:
            if self.state["phase"] == "structure":
                prompt += "\n当前正在执行第一阶段流程结构识别。route为空是正常初始输入；你的职责是依据实际图像创建节点、步骤、证据和成员草稿，然后自主补证修订。不要以缺少已批准route为由停止，不执行第二阶段。"
            else:
                prompt = prompt.split("\n第一阶段输出", 1)[0]
                prompt += "\n当前是第二阶段，route已审查通过且只读；自主准备与回填hydration。"
                prompt += "\n" + self.prompts["assembly"]
        if schemas:
            prompt += "\n工具参数契约：" + json.dumps(schemas, ensure_ascii=False, separators=(",", ":"))
        return [
            Message(role="system", content=prompt),
            Message(role="user", content=prefix),
            Message(role="user", content=parts),
        ]

    async def patch(
        self, operations: list[dict[str, Any]], *, suffix: str = "", internal: bool = False
    ) -> None:
        parsed = TypeAdapter(list[Operation]).validate_python(operations)
        allowed = "/route/" if self.state["phase"] == "structure" else "/hydration/"
        for op in parsed:
            if not op.path.startswith(allowed) or (
                hasattr(op, "from_path") and not op.from_path.startswith(allowed)
            ):
                raise ValueError("PATCH_PHASE_VIOLATION")
        candidate, encoded = apply(self.document, parsed, [allowed[:-1]], JsonLimits())
        if not internal:
            for section in ("nodes", "members"):
                for key, entry in candidate["hydration"][section].items():
                    previous = self.document["hydration"][section].get(key, {})
                    if entry.get("assembly_note") != previous.get("assembly_note"):
                        raise ValueError("ASSEMBLY_NOTE_CONTROLLER_ONLY")
                    if (
                        self.state.get("assembly_fallback", {}).get("targets", {}).get(section + ":" + key)
                        and entry != previous
                    ):
                        raise ValueError("FALLBACK_TARGET_USE_INFER_ASSEMBLY")
        if self.state["phase"] == "hydration" and not internal:
            for key, previous in self.document["hydration"]["nodes"].items():
                current = candidate["hydration"]["nodes"].get(key, {})
                if any(
                    current.get(field) != previous.get(field)
                    for field in ("source_molecule", "raw_structure")
                ):
                    raise ValueError(
                        "RAW_MOLECULAR_SOURCE_READONLY: use normalized_structure or request_structure_revision"
                    )
        Route.model_validate(candidate["route"])
        Hydration.model_validate(candidate["hydration"])
        request = {
            "file_id": self.request.file_id,
            "request_id": f"route-{self.ctx.run_id}-{self.state['actions']}{suffix}",
            "expected_version": self.receipt["version"],
            "expected_sha256": self.receipt["blob_ref"],
            "operations": operations,
        }
        self.state["pending_patch"] = {
            "request": request,
            "after_sha256": hashlib.sha256(encoded).hexdigest(),
        }
        await self.checkpoint()
        result = await self.ctx.tools.call("patch_json", **request)
        if result["blob_ref"] != self.state["pending_patch"]["after_sha256"]:
            raise RuntimeError("PATCH_RESULT_HASH_MISMATCH")
        self.state["pending_patch"] = None
        self.receipt = result
        self.document = candidate
        self.state["feedback"] = {"patch_saved": result}

    async def initial_hydration(self) -> None:
        previous = self.state.get("hydration_route_digest")
        current = self.state["approved_route_digest"]
        if previous and previous != current:
            removals: list[dict[str, Any]] = []
            for section in ("nodes", "members"):
                for key in self.document["hydration"][section]:
                    escaped = key.replace("~", "~0").replace("/", "~1")
                    removals.append({"op": "remove", "path": f"/hydration/{section}/{escaped}"})
            for index in reversed(range(len(self.document["hydration"]["unresolved"]))):
                removals.append({"op": "remove", "path": f"/hydration/unresolved/{index}"})
            if removals:
                await self.patch(removals, suffix="-invalidate-hydration", internal=True)
        catalog = {m["index"]: m for m in self.document["molecule_catalog"]["molecules"]}
        extra_catalogs = await self.catalogs()
        operations: list[dict[str, Any]] = []
        for node_id, node in self.document["route"]["nodes"].items():
            if node_id in self.document["hydration"]["nodes"]:
                continue
            catalog_ref = node.get("catalog_ref")
            selected = (
                {m["index"]: m for m in extra_catalogs.get(catalog_ref, {}).get("molecules", [])}
                if catalog_ref
                else catalog
            )
            molecule = selected.get(node["molecule_index"], {})
            value = molecule.get("esmi") or molecule.get("smi")
            entry = {
                "status": "resolved" if value else "needs_input",
                "source_molecule": {"molecule_index": node["molecule_index"], "catalog_ref": catalog_ref},
                "raw_structure": {"format": "esmiles" if molecule.get("esmi") else "smiles", "value": value}
                if value
                else None,
                "evidence": node["evidence"],
            }
            escaped = node_id.replace("~", "~0").replace("/", "~1")
            operations.append({"op": "add", "path": f"/hydration/nodes/{escaped}", "value": entry})
        for node_id, node in self.document["route"]["nodes"].items():
            escaped_node = node_id.replace("~", "~0").replace("/", "~1")
            for index, member in enumerate(node.get("groups", [])):
                variant = member["variant_id"]
                if variant in self.document["hydration"]["members"]:
                    continue
                escaped_variant = variant.replace("~", "~0").replace("/", "~1")
                operations.append(
                    {
                        "op": "add",
                        "path": f"/hydration/members/{escaped_variant}",
                        "value": {
                            "status": "pending",
                            "node_id": node_id,
                            "reference": member["reference"],
                            "source_route_pointer": f"/route/nodes/{escaped_node}/groups/{index}",
                            "source_route_sha256": current,
                            "evidence": member["evidence"],
                        },
                    }
                )
        if operations:
            await self.patch(operations, suffix="-initial-hydration")
        self.state["hydration_route_digest"] = current
        feedback = self.state["feedback"]
        imported = []
        seen: set[str] = set()
        for material in self.state["tool_materials"]:
            if material["tool"] != "assemble_route_molecules":
                continue
            ref = material["data"]["report_blob_ref"]
            if material.get("inference") or self.state.get("assembly_fallback"):
                continue
            if ref not in seen:
                seen.add(ref)
                imported.extend(await self.merge_assembly_report(ref, only_resolved=True))
        if imported:
            self.state["feedback"] = {
                **feedback,
                "reconciled_worker_members": imported,
                "saved_version": self.receipt["version"],
            }

        await self.recover_inferences()

    async def merge_assembly_report(self, ref: str, *, only_resolved: bool = False) -> list[str]:
        assert self.ctx.blobs is not None
        raw = await self.ctx.blobs.get(ref)
        if hashlib.sha256(raw).hexdigest() != ref:
            raise ValueError("ASSEMBLY_REPORT_HASH_MISMATCH")
        report = json.loads(raw)
        expected = {
            m["variant_id"]: (node_id, m)
            for node_id, node in self.document["route"]["nodes"].items()
            for m in node.get("groups", [])
        }
        ops: list[dict[str, Any]] = []
        imported = []
        for result in report["members"]:
            variant = result["member_id"]
            if variant not in expected:
                continue
            node_id, member = expected[variant]
            source = self.document["hydration"]["nodes"].get(node_id, {}).get("raw_structure")
            if not source or source["value"] != report["scaffold_esmiles"]:
                continue
            previous = self.document["hydration"]["members"].get(variant)
            if previous is None:
                continue
            if result["status"] != "resolved" and (only_resolved or previous["status"] == "resolved"):
                continue
            candidates = result.get("candidates", [])
            if result["status"] == "resolved" and (
                len(candidates) != 1 or not candidates[0].get("is_concrete", False)
            ):
                continue
            rendered = [
                {
                    "candidate_id": f"{variant}:{i}",
                    "structure": {
                        "format": "smiles" if c.get("smiles") else "esmiles",
                        "value": c.get("smiles") or c["esmiles"],
                    },
                    "operation_trace_ref": ref,
                }
                for i, c in enumerate(candidates)
            ]
            updated = {
                **previous,
                "status": result["status"],
                "node_id": node_id,
                "reference": member["reference"],
                "assembly_result_ref": ref,
                "candidates": rendered,
                "normalized_structure": rendered[0]["structure"] if result["status"] == "resolved" else None,
                "diagnostics": [
                    {"code": d["code"], "message": d["message"]} for d in result.get("diagnostics", [])
                ],
                "evidence": member["evidence"],
            }
            path = "/hydration/members/" + variant.replace("~", "~0").replace("/", "~1")
            changes = leaf_changes(previous, updated, path)
            if changes:
                imported.append(variant)
                ops.extend(changes)
        # Keep every registry patch within the operation budget, without whole-container replacements.
        for index in range(0, len(ops), 100):
            await self.patch(ops[index : index + 100], suffix=f"-worker-{ref[:10]}-{index}", internal=True)
        return imported

    async def tool(self, args: dict[str, Any], *, inference: InferAssembly | None = None) -> None:
        name = args["name"]
        if (
            name == "assemble_route_molecules"
            and not args.get("arguments", {}).get("report_blob_ref")
            and self.state.get("assembly_fallback")
            and inference is None
        ):
            raise ValueError("FALLBACK_PHASE_USE_INFER_ASSEMBLY")
        if name not in VISIBLE_TOOLS:
            raise ValueError("PARSER_TOOL_NOT_ALLOWED")
        if name == "read_json" and args.get("arguments", {}).get("file_id") != self.request.file_id:
            raise ValueError("READ_JSON_ONLY_CURRENT_WORKFILE")
        if name in {"assemble_route_molecules", "prepare_molecule_graph"} and (
            self.state["phase"] != "hydration"
            or digest(self.document["route"]) != self.state["approved_route_digest"]
        ):
            raise ValueError("ASSEMBLY_REQUIRES_APPROVED_STRUCTURE")
        if name == "assemble_route_molecules" and args.get("arguments", {}).get("report_blob_ref"):
            fingerprint = digest(args)
            previous = self.state.get("last_report_read", {})
            count = previous.get("count", 0) + 1 if previous.get("fingerprint") == fingerprint else 1
            self.state["last_report_read"] = {"fingerprint": fingerprint, "count": count}
            if count >= 2:
                self.state["feedback"] = {
                    "repeat_rejected": "This exact report page was already supplied in full. ADAPTATION_REQUIRED is a complete diagnosis, not a missing report. Next prepare_molecule_graph, build an adaptation, or document the exact unresolved mapping.",
                    "already_loaded_result": self.state.get("last_report_data"),
                }
                if count >= 3:
                    self.state["status"] = "needs_review"
                    self.state["feedback"]["blocked"] = "Repeated identical report reads without progress"
                return
        else:
            self.state.pop("last_report_read", None)
        values = dict(args.get("arguments", {}))
        if (
            name == "assemble_route_molecules"
            and inference is None
            and not values.get("report_blob_ref")
            and values.get("file_id") == self.request.file_id
            and isinstance(node_id := values.get("node_id"), str)
            and (node := self.document["route"]["nodes"].get(node_id))
            and node.get("groups")
        ):
            values.setdefault("request", {})
            request = values["request"]
            if isinstance(request, dict) and "members" not in request and "member_ids" not in values:
                unfinished = self.document["hydration"]["members"]
                compatible = [
                    member["variant_id"]
                    for member in node["groups"]
                    if unfinished.get(member["variant_id"], {}).get("status") != "resolved"
                    and all(value["kind"] == "text" for value in member["substituents"].values())
                ]
                if compatible:
                    values["member_ids"] = compatible[:32]
                else:
                    raise ValueError(
                        "NO_AUTOMATIC_MEMBERS: identify an unresolved target with explicit fragment bindings"
                    )
        result = await self.ctx.tools.call(name, **values)
        if name == "assemble_route_molecules":
            self.state["last_report_data"] = result
        if self.ctx.blobs is None:
            raise ValueError("BLOB_STORE_REQUIRED")
        raw = json.dumps(result, ensure_ascii=False).encode()
        if len(raw) > 64000:
            raise ValueError("TOOL_MATERIAL_TOO_LARGE: narrow or paginate the request")
        ref = await self.ctx.blobs.put(raw, "application/json")
        material = {"tool": name, "result_ref": ref, "data": result}
        if self.state["phase"] == "hydration" and name in {
            "inspect_layout_block",
            "load_image",
            "prepare_route_image",
            "render_pages",
        }:
            material["focus_node_id"] = self.focused_node()
        if name == "assemble_route_molecules":
            material["binding"] = {"file_id": values.get("file_id"), "node_id": values.get("node_id")}
        if inference is not None:
            material["inference"] = inference.model_dump()
        self.state["tool_materials"].append(material)
        if inference is not None:
            # Persist the real report and intended note before the atomic result Patch.
            await self.checkpoint()
        imported = (
            await self.merge_assembly_report(result["report_blob_ref"])
            if name == "assemble_route_molecules"
            and inference is None
            and not self.state.get("assembly_fallback")
            else []
        )
        self.state["feedback"] = {"tool_result": result, "result_ref": ref}
        if imported:
            self.state["feedback"]["worker_members_saved"] = imported
            self.state["feedback"]["saved_version"] = self.receipt["version"]
        if result.get("context_image"):
            self.state["image_refs"].append(result["image"]["blob_ref"])
        if isinstance(result.get("source_blob_ref"), str):
            self.state["image_refs"].append(result["source_blob_ref"])
        # A loaded image or prepared material is explicitly added; no string-only vision.
        if name == "load_image" and isinstance(result.get("image"), dict):
            self.state["image_refs"].append(result["image"]["blob_ref"])

    async def prepare_active_graph(self) -> None:
        if self.state["phase"] != "hydration" or "prepare_molecule_graph" not in self.ctx.extras.get(
            "tool_schemas", {}
        ):
            return
        focus = hydration_focus(self.document, self.state["history"], prioritize_pending=True)
        if focus is None or not self.document["hydration"]["nodes"].get(focus, {}).get("raw_structure"):
            return
        members = self.document["route"]["nodes"][focus].get("groups", [])
        if not any(member["positions"] for member in members):
            return
        attempts = self.state.setdefault("automatic_graph_attempts", {})
        key = digest([self.state["approved_route_digest"], focus])
        if key in attempts:
            return
        feedback = self.state["feedback"]
        try:
            await self.tool(
                {
                    "name": "prepare_molecule_graph",
                    "arguments": {"file_id": self.request.file_id, "node_id": focus},
                }
            )
        except (ValueError, RuntimeError) as exc:
            attempts[key] = {"error": str(exc)[:1500]}
            self.state["feedback"] = {**feedback, "automatic_graph_error": attempts[key]}
        else:
            ref = self.state["feedback"]["result_ref"]
            attempts[key] = {"result_ref": ref}
            self.state["feedback"] = {**feedback, "automatic_graph_ref": ref}
        await self.checkpoint()

    async def saved_reports(self) -> dict[str, dict[str, Any]]:
        assert self.ctx.blobs is not None
        reports = {}
        for material in self.state["tool_materials"]:
            if material["tool"] == "assemble_route_molecules":
                ref = material["data"]["report_blob_ref"]
                raw = await self.ctx.blobs.get(ref)
                if hashlib.sha256(raw).hexdigest() != ref:
                    raise ValueError("ASSEMBLY_REPORT_HASH_MISMATCH")
                reports[ref] = json.loads(raw)
        return reports

    async def begin_fallback(self, arguments: dict[str, Any]) -> None:
        if (
            self.state["phase"] != "hydration"
            or digest(self.document["route"]) != self.state["approved_route_digest"]
        ):
            raise ValueError("FALLBACK_REQUIRES_APPROVED_HYDRATION")
        if self.state.get("assembly_fallback"):
            raise ValueError("FALLBACK_ALREADY_STARTED")
        targets = authorize_fallback(
            self.document,
            self.state["tool_materials"],
            await self.saved_reports(),
            BeginFallback.model_validate(arguments),
            self.request.file_id,
        )
        self.state["assembly_fallback"] = {
            "targets": targets,
            "approved_route_digest": self.state["approved_route_digest"],
            "entry_file_version": self.receipt["version"],
            "adopted": {},
        }
        self.state["feedback"] = {"fallback_authorized": list(targets), "review_required": True}

    async def infer_assembly(self, arguments: dict[str, Any]) -> None:
        action = InferAssembly.model_validate(arguments)
        fallback = self.state.get("assembly_fallback", {})
        if self.state["phase"] != "hydration" or action.key not in fallback.get("targets", {}):
            raise ValueError("INFERENCE_NOT_AUTHORIZED")
        if digest(self.document["route"]) != fallback["approved_route_digest"]:
            raise ValueError("APPROVED_ROUTE_CHANGED")
        if self.document["hydration"][action.section][action.target_id]["status"] == "resolved":
            raise ValueError("INFERENCE_TARGET_ALREADY_RESOLVED")
        known = set(self.document["route"]["evidence"]) | {
            m["result_ref"]
            for m in self.state["tool_materials"]
            if m["tool"]
            in {
                "load_image",
                "inspect_layout_block",
                "render_pages",
                "search_document",
                "search_layout",
                "prepare_route_image",
            }
        }
        if not set(action.assembly_note.evidence_refs) <= known:
            raise ValueError("INFERENCE_UNKNOWN_EVIDENCE")
        await self.tool(
            {
                "name": "assemble_route_molecules",
                "arguments": inference_arguments(self.document, action, self.request.file_id),
            },
            inference=action,
        )
        await self.recover_inferences()

    async def recover_inferences(self) -> None:
        reports = None
        for material in self.state["tool_materials"]:
            if not material.get("inference") or material.get("inference_invalidated"):
                continue
            action = InferAssembly.model_validate(material["inference"])
            fallback = self.state.get("assembly_fallback", {})
            if action.key not in fallback.get("targets", {}):
                raise ValueError("INFERENCE_RECOVERY_NOT_AUTHORIZED")
            if digest(self.document["route"]) != fallback["approved_route_digest"]:
                raise ValueError("INFERENCE_RECOVERY_STALE_ROUTE")
            ref = material["data"]["report_blob_ref"]
            if fallback.get("adopted", {}).get(action.key) == ref:
                continue
            if reports is None:
                reports = await self.saved_reports()
            updated = inferred_record(self.document, action, reports[ref], ref)
            previous = self.document["hydration"][action.section][action.target_id]
            # Old failed inference attempts never downgrade an adopted successful result.
            if previous["status"] == "resolved" and updated["status"] != "resolved":
                continue
            pointer = (
                "/hydration/" + action.section + "/" + action.target_id.replace("~", "~0").replace("/", "~1")
            )
            operations = leaf_changes(previous, updated, pointer)
            if operations:
                await self.patch(operations, suffix="-inference-" + ref[:10], internal=True)
            if updated["status"] == "resolved":
                fallback["adopted"][action.key] = ref
        # checkpoint following this method records adoption; replay is idempotent.

    async def structure_review(self) -> None:
        route = Route.model_validate(self.document["route"])
        indices = {m["index"] for m in self.document["molecule_catalog"]["molecules"]}
        catalog_indices = {
            ref: {m["index"] for m in catalog["molecules"]}
            for ref, catalog in (await self.catalogs()).items()
        }
        errors = route_gate(route, indices, catalog_indices)
        allowed_images = {
            self.document["source"]["source_image_blob_ref"],
            self.document["source"]["annotated_image"]["blob_ref"],
            *self.state["image_refs"],
        }
        for ev in route.evidence.values():
            if ev.kind == "image_region" and ev.source_image_blob_ref not in allowed_images:
                errors.append("image evidence was not actually loaded")
            elif ev.kind == "text":
                refs = {
                    m["result_ref"]
                    for m in self.state["tool_materials"]
                    if m["tool"] in {"search_document", "search_layout", "inspect_layout_block"}
                } | {self.document["source"]["layout_blob_ref"]}
                if ev.source_ref not in refs or ev.source_payload_sha256 != ev.source_ref:
                    errors.append(
                        "text evidence requires an original document/layout result and actual hash; exploration summaries are discovery only"
                    )
                else:
                    assert self.ctx.blobs is not None
                    raw = await self.ctx.blobs.get(ev.source_ref)
                    try:
                        value = resolve(json.loads(raw), ev.source_pointer)
                        if not isinstance(value, str) or ev.text not in value:
                            errors.append("text evidence excerpt does not match its source pointer")
                    except (ValueError, JsonFileError):
                        errors.append("text evidence pointer cannot be resolved")
        if errors:
            self.state["feedback"] = {"submission_rejected": errors}
            return
        current_digest = digest(self.document["route"])
        if any(
            r["kind"] == "structure_review" and r["route_digest"] == current_digest
            for r in self.state["reports"]
        ):
            self.state["feedback"] = {
                "submission_rejected": [
                    "UNCHANGED_REVIEW_SNAPSHOT: this route was already formally reviewed; address issues and save substantive corrections or new source evidence before resubmitting. No review call or count consumed."
                ]
            }
            return
        previous = self.last_review()
        if previous and previous["result"]["verdict"] == "revise":
            errors = self.issue_response_errors(previous)
            if errors:
                self.state["feedback"] = {"submission_rejected": errors}
                return
        if self.state["structure_reviews"] >= STRUCTURE_REVIEW_LIMIT:
            self.state["status"] = "needs_review"
            return
        record: dict[str, Any] = {
            "kind": "invalid_structure_review",
            "file_version": self.receipt["version"],
            "file_sha256": self.receipt["blob_ref"],
            "route_digest": current_digest,
        }
        try:
            response = await self.ctx.model.chat(
                ChatRequest(
                    messages=await self.visual_messages(review=True),
                    response_schema=Review,
                    max_tokens=4096,
                    timeout_s=120,
                ),
                task="route_review",
            )
            record["usage"] = response.usage.model_dump()
            record["raw_content"] = (response.content or "")[:24000]
            review = (
                Review.model_validate_json(response.content or "")
                if response.parsed is None
                else Review.model_validate(response.parsed.model_dump())
            )
            record["result"] = review.model_dump()
            errors = []
            for issue in review.issues:
                try:
                    if digest(resolve(self.document, issue.pointer)) != digest(issue.current_value):
                        errors.append(
                            f"{issue.issue_id}: current_value does not match the reviewed JSON pointer"
                        )
                except (ValueError, JsonFileError):
                    errors.append(
                        f"{issue.issue_id}: pointer does not resolve; cite an existing parent for missing items"
                    )
                if any(e not in route.evidence for e in issue.evidence):
                    errors.append(f"{issue.issue_id}: evidence must cite existing, loaded route evidence IDs")
            errors.extend(consistency_errors(self.document, review.model_dump(), self.state["reports"]))
            if errors:
                record["errors"] = errors
        except (ValidationError, SchemaViolation) as exc:
            record["errors"] = [str(exc)[:6000]]
        if "errors" in record:
            self.state["reports"].append(record)
            self.state["feedback"] = {
                "invalid_review": record,
                "instruction": "This is not a valid formal verdict and consumes no formal review count. Correct the evidence/snapshot mismatch or request a fresh review; do not pretend a content issue was fixed.",
            }
            return
        self.state["structure_reviews"] += 1
        record = {
            "kind": "structure_review",
            "round": self.state["structure_reviews"],
            "file_version": self.receipt["version"],
            "file_sha256": self.receipt["blob_ref"],
            "route_digest": digest(self.document["route"]),
            "result": review.model_dump(),
            "usage": response.usage.model_dump(),
            "evidence_bindings": {
                key: evidence_binding(value) for key, value in self.document["route"]["evidence"].items()
            },
        }
        self.state["reports"].append(record)
        self.state["issue_responses"] = {"review_round": record["round"], "responses": {}}
        self.state["feedback"] = record
        if review.verdict == "pass":
            self.state["approved_route_digest"] = digest(self.document["route"])
            if self.request.mode == "structure_only":
                self.state["status"] = "structure_completed"
            else:
                self.state["phase"] = "hydration"
                await self.checkpoint()
                await self.initial_hydration()
        elif self.state["structure_reviews"] >= STRUCTURE_REVIEW_LIMIT:
            self.state["status"] = "needs_review"

    def last_review(self) -> dict[str, Any] | None:
        return next((r for r in reversed(self.state["reports"]) if r["kind"] == "structure_review"), None)

    def effective_issues(self, review: dict[str, Any]) -> dict[str, dict[str, Any]]:
        active = active_requirements(self.state["reports"])
        return {
            issue["issue_id"]: active.get(f"{review['round']}:{issue['issue_id']}", (review, issue))[1]
            for issue in review["result"]["issues"]
        }

    async def rebind_review_pointer(self) -> None:
        review = self.last_review()
        if self.state["phase"] != "structure" or not review or review["result"]["verdict"] != "revise":
            return
        issues = [
            issue
            for issue in self.effective_issues(review).values()
            if not issue.get("removed_pointer") and "/substituents/" in issue["pointer"]
        ]
        if not issues or self.receipt["blob_ref"] == review["file_sha256"]:
            return
        assert self.ctx.blobs is not None
        raw = await self.ctx.blobs.get(review["file_sha256"])
        if hashlib.sha256(raw).hexdigest() != review["file_sha256"]:
            raise ValueError("REVIEWED_SNAPSHOT_HASH_MISMATCH")
        original = json.loads(raw)
        for issue in issues:
            if replacement := renamed_substituent_pointer(original, self.document, issue):
                self.state["reports"].append(
                    {
                        "kind": "issue_pointer_rebinding",
                        "issue_key": f"{review['round']}:{issue['issue_id']}",
                        "original_pointer": issue["pointer"],
                        "replacement_pointer": replacement,
                        "file_version": self.receipt["version"],
                    }
                )

    def response_errors(
        self, issue: dict[str, Any], response: dict[str, Any], review: dict[str, Any]
    ) -> list[str]:
        key = issue["issue_id"]
        evidence = self.document["route"]["evidence"]
        if any(e not in evidence for e in response["evidence"]):
            return [f"{key}: response must cite existing route evidence"]
        if response["disposition"] == "blocked":
            return [f"{key}: issue remains blocked; supplement sources or report_blocked"]
        if response["disposition"] == "corrected":
            if "expected_value" in issue and not matches(self.document, issue):
                return [
                    f"{key}: corrected claim does not meet the explicit expected_value (or reverted to the reviewed value; no change at the reviewed pointer)"
                ]
            try:
                if digest(resolve(self.document, issue["pointer"])) == digest(issue["current_value"]):
                    return [f"{key}: corrected claim has no change at the reviewed pointer"]
            except (ValueError, JsonFileError):
                # Removing an erroneous field/item is also a real correction.
                return []
        elif not any(
            evidence_binding(evidence[e]) not in set(review.get("evidence_bindings", {}).values())
            for e in response["evidence"]
        ):
            return [
                f"{key}: dispute requires new source evidence saved in route.evidence; unchanged evidence is not grounds for another review"
            ]
        return []

    def issue_response_errors(self, review: dict[str, Any]) -> list[str]:
        saved = self.state.get("issue_responses", {})
        responses = saved.get("responses", {}) if saved.get("review_round") == review["round"] else {}
        errors: list[str] = []
        for issue in self.effective_issues(review).values():
            if issue["issue_id"] not in responses:
                errors.append(f"{issue['issue_id']}: explicit address_review_issues response required")
            else:
                errors.extend(self.response_errors(issue, responses[issue["issue_id"]], review))
        return errors

    def address_review_issues(self, arguments: dict[str, Any]) -> None:
        if self.state["phase"] != "structure":
            raise ValueError("ISSUE_RESPONSE_WRONG_PHASE")
        args = IssueResponses.model_validate(arguments)
        review = self.last_review()
        if not review or review["round"] != args.review_round or review["result"]["verdict"] != "revise":
            raise ValueError("ISSUE_RESPONSE_REVIEW_MISMATCH")
        issues = self.effective_issues(review)
        for response in args.responses:
            if response.issue_id not in issues:
                raise ValueError("ISSUE_RESPONSE_UNKNOWN_ID")
            if any(e not in self.document["route"]["evidence"] for e in response.evidence):
                raise ValueError("ISSUE_RESPONSE_UNKNOWN_EVIDENCE")
            errors = self.response_errors(issues[response.issue_id], response.model_dump(), review)
            if errors and response.disposition != "blocked":
                raise ValueError("; ".join(errors))
        saved = self.state.setdefault("issue_responses", {"review_round": args.review_round, "responses": {}})
        for response in args.responses:
            saved["responses"][response.issue_id] = response.model_dump()
        record = {
            "kind": "issue_response",
            "review_round": args.review_round,
            "file_version": self.receipt["version"],
            "route_digest": digest(self.document["route"]),
            "responses": [r.model_dump() for r in args.responses],
        }
        self.state["reports"].append(record)
        self.state["feedback"] = record

    def hydration_submission_errors(self) -> list[str]:
        hydration = self.document["hydration"]
        expected = {
            "nodes": set(self.document["route"]["nodes"]),
            "members": {
                m["variant_id"] for n in self.document["route"]["nodes"].values() for m in n.get("groups", [])
            },
        }
        errors: list[str] = []
        fallback = self.state.get("assembly_fallback", {})
        attempted = {
            InferAssembly.model_validate(m["inference"]).key
            for m in self.state["tool_materials"]
            if m.get("inference") and not m.get("inference_invalidated")
        }
        if set(fallback.get("targets", {})) - attempted:
            errors.append(
                "FALLBACK_TARGETS_UNATTEMPTED: execute authorized inference plans before format check"
            )
        for key, target in fallback.get("targets", {}).items():
            entry = hydration[target["section"]][target["target_id"]]
            if entry["status"] == "resolved" and (
                not entry.get("assembly_note")
                or fallback.get("adopted", {}).get(key) != entry.get("assembly_result_ref")
            ):
                errors.append(
                    "INFERENCE_ADOPTION_REQUIRED: resolved fallback targets require atomic note/report adoption"
                )
        for section, keys in expected.items():
            actual = hydration[section]
            if set(actual) != keys:
                errors.append(
                    f"{section}: hydrate exactly the approved targets; missing={sorted(keys - set(actual))[:10]}, extra={sorted(set(actual) - keys)[:10]}"
                )
            pending = [key for key, value in actual.items() if value.get("status") == "pending"]
            if pending:
                errors.append(
                    f"{section}: pending targets remain: {pending[:10]}; prepare and call assembly or record a specific supported gap, not a blanket refusal"
                )
            undocumented = [
                key
                for key, value in actual.items()
                if value.get("status") != "resolved" and not value.get("diagnostics")
            ]
            if undocumented:
                errors.append(
                    f"{section}: unresolved targets require concrete diagnostics: {undocumented[:10]}"
                )
            actionable = [
                key
                for key, value in actual.items()
                if value.get("status") != "resolved"
                and value.get("diagnostics")
                and all(
                    d["code"] in {"ADAPTATION_REQUIRED", "UNUSED_DEFINITIONS", "UNUSED_POSITIONS"}
                    for d in value["diagnostics"]
                )
            ]
            if actionable:
                errors.append(
                    f"{section}: fix caller plan validation for {actionable[:10]}; these diagnostics do not establish missing source information or unsupported chemistry"
                )
        return errors

    async def assembly_provenance_errors(self) -> list[str]:
        known = {
            m["data"]["report_blob_ref"]
            for m in self.state["tool_materials"]
            if m["tool"] == "assemble_route_molecules"
        }
        reports: dict[str, Any] = {}
        errors: list[str] = []
        assert self.ctx.blobs is not None
        for variant, entry in self.document["hydration"]["members"].items():
            if entry["status"] != "resolved":
                continue
            ref = entry.get("assembly_result_ref")
            if ref not in known:
                errors.append(f"{variant}: resolved requires an actual assembly report from this task")
                continue
            if ref not in reports:
                raw = await self.ctx.blobs.get(ref)
                if hashlib.sha256(raw).hexdigest() != ref:
                    raise ValueError("ASSEMBLY_REPORT_HASH_MISMATCH")
                reports[ref] = json.loads(raw)
            report = reports[ref]
            member = next((m for m in report["members"] if m["member_id"] == variant), None)
            if member is None or member["status"] != "resolved":
                errors.append(f"{variant}: report must confirm this exact member is resolved")
                continue
            normalized = entry.get("normalized_structure")
            allowed = {
                (fmt, c[key])
                for c in member["candidates"]
                for fmt, key in (("smiles", "smiles"), ("esmiles", "esmiles"))
                if c.get(key)
            }
            if not normalized or (normalized["format"], normalized["value"]) not in allowed:
                errors.append(f"{variant}: normalized_structure must copy an actual worker candidate")
            node_id = entry.get("node_id")
            source = self.document["hydration"]["nodes"].get(node_id, {}).get("raw_structure")
            if not source or report["scaffold_esmiles"] != source["value"]:
                errors.append(f"{variant}: assembly must bind the node's frozen raw scaffold")
        for node_id, entry in self.document["hydration"]["nodes"].items():
            if entry.get("assembly_note"):
                ref = entry.get("assembly_result_ref")
                material = next(
                    (
                        m
                        for m in self.state["tool_materials"]
                        if m.get("inference", {}).get("section") == "nodes"
                        and m.get("inference", {}).get("target_id") == node_id
                        and m["data"].get("report_blob_ref") == ref
                    ),
                    None,
                )
                if material is None:
                    errors.append(f"{node_id}: inference requires its actual bound report")
        for section in ("nodes", "members"):
            for key, entry in self.document["hydration"][section].items():
                if entry.get("assembly_note") and not self.state.get("assembly_fallback", {}).get(
                    "adopted", {}
                ).get(section + ":" + key):
                    errors.append(f"{key}: inference note requires controller adoption")
        return errors

    async def format_check(self) -> None:
        if self.state["phase"] != "hydration":
            raise ValueError("FORMAT_CHECK_WRONG_PHASE")
        if digest(self.document["route"]) != self.state["approved_route_digest"]:
            raise ValueError("APPROVED_ROUTE_CHANGED")
        submission_errors = self.hydration_submission_errors()
        if not submission_errors:
            submission_errors = await self.assembly_provenance_errors()
        if submission_errors:
            self.state["feedback"] = {
                "submission_rejected": submission_errors,
                "format_count_consumed": False,
            }
            return
        assert self.request.format_check_limit is not None
        if self.state["format_checks"] >= self.request.format_check_limit:
            self.state["status"] = "needs_review"
            return
        self.state["format_checks"] += 1
        errors: list[dict[str, Any]] = []
        try:
            hydration = Hydration.model_validate(self.document["hydration"])
        except ValidationError as exc:
            errors = [dict(e) for e in exc.errors(include_url=False, include_context=False)]
            hydration = None
        self.state["reports"].append(
            {
                "kind": "format_check",
                "round": self.state["format_checks"],
                "file_version": self.receipt["version"],
                "errors": errors,
                "content_reviewed": False,
            }
        )
        self.state["feedback"] = self.state["reports"][-1]
        if not errors and hydration is not None:
            expected_nodes = set(self.document["route"]["nodes"])
            expected_members = {
                m["variant_id"] for n in self.document["route"]["nodes"].values() for m in n.get("groups", [])
            }
            records = [*hydration.nodes.values(), *hydration.members.values()]
            complete = (
                set(hydration.nodes) == expected_nodes
                and set(hydration.members) == expected_members
                and bool(records)
                and all(v.status == "resolved" for v in records)
                and not hydration.unresolved
                and all(
                    has_required_members(n)
                    for n in Route.model_validate(self.document["route"]).nodes.values()
                )
            )
            self.state["status"] = (
                "needs_review" if has_inference(self.document) else ("completed" if complete else "partial")
            )
        elif self.state["format_checks"] >= self.request.format_check_limit:
            self.state["status"] = "needs_review"

    async def finalize_resolved_hydration(self) -> None:
        hydration = self.document["hydration"]
        if (
            self.state["phase"] == "hydration"
            and not self.state.get("assembly_fallback")
            and self.state.get("auto_format_sha256") != self.receipt["blob_ref"]
            and not hydration["unresolved"]
            and all(
                entry["status"] == "resolved"
                for section in ("nodes", "members")
                for entry in hydration[section].values()
            )
            and not self.hydration_submission_errors()
        ):
            self.state["auto_format_sha256"] = self.receipt["blob_ref"]
            await self.format_check()
            await self.checkpoint()

    async def execute(self) -> SkillResult:
        await self.read()
        await self.check_source()
        saved = await self.ctx.tools.call("route_execution_state", file_id=self.request.file_id)
        self.revision = saved["revision"]
        self.state = saved["state"] or {
            "input": self.request.model_dump(),
            "skill_id": self.ctx.skill_id,
            "status": "running",
            "phase": "structure",
            "actions": 0,
            "structure_reviews": 0,
            "format_checks": 0,
            "approved_route_digest": None,
            "reports": [],
            "history": [],
            "tool_materials": [],
            "image_refs": [],
            "feedback": {},
        }
        if self.state["input"] != self.request.model_dump():
            raise ValueError("EXECUTION_INPUT_CONFLICT")
        if self.state.get("skill_id", self.ctx.skill_id) != self.ctx.skill_id:
            raise ValueError("FROZEN_SKILL_CHANGED: explicit version migration required")
        if self.state["status"] == "interrupted":
            self.state["status"] = "running"
        pending = self.state.get("pending_patch")
        if pending:
            replay = await self.ctx.tools.call("patch_json", **pending["request"])
            if replay["blob_ref"] != pending["after_sha256"]:
                raise RuntimeError("PATCH_REPLAY_HASH_MISMATCH")
            self.state["pending_patch"] = None
            await self.read()
        await self.checkpoint()
        if self.state["phase"] == "hydration" and self.state["status"] == "running":
            await self.initial_hydration()
        while self.state["status"] == "running":
            await self.rebind_review_pointer()
            await self.finalize_resolved_hydration()
            if self.state["status"] != "running" or self.state["actions"] >= self.request.max_actions:
                break
            self.state["actions"] += 1
            await self.checkpoint()
            await self.check_source()
            await self.prepare_active_graph()
            try:
                response = await self.ctx.model.chat(
                    ChatRequest(
                        messages=await self.visual_messages(),
                        response_schema=Action,
                        thinking=self.state["phase"] == "hydration",
                        max_tokens=8192,
                        timeout_s=120,
                    ),
                    task="route_extract",
                )
            except SchemaViolation as exc:
                self.state["feedback"] = {"model_schema_errors": exc.errors[:10]}
                self.state.setdefault("action_errors", []).append(
                    {"action_number": self.state["actions"], "errors": exc.errors[:10]}
                )
                await self.checkpoint()
                continue
            action: Action | None = None
            try:
                action = (
                    Action.model_validate_json(response.content or "")
                    if response.parsed is None
                    else Action.model_validate(response.parsed.model_dump())
                )
                self.state["history"].append(action.model_dump())
                if action.action == "patch":
                    submit_for_review = action.arguments.get("submit_for_review", False)
                    if not isinstance(submit_for_review, bool):
                        raise ValueError("SUBMIT_FOR_REVIEW_MUST_BE_BOOLEAN")
                    if submit_for_review and self.state["phase"] != "structure":
                        raise ValueError("STRUCTURE_REVIEW_WRONG_PHASE")
                    await self.patch(action.arguments["operations"])
                    if submit_for_review:
                        await self.checkpoint()
                        await self.structure_review()
                elif action.action == "tool":
                    await self.tool(action.arguments)
                elif action.action == "begin_assembly_fallback":
                    await self.begin_fallback(action.arguments)
                elif action.action == "infer_assembly":
                    await self.infer_assembly(action.arguments)
                elif action.action == "request_structure_review":
                    if self.state["phase"] != "structure":
                        raise ValueError("STRUCTURE_REVIEW_WRONG_PHASE")
                    await self.structure_review()
                elif action.action == "request_format_check":
                    await self.format_check()
                elif action.action == "address_review_issues":
                    self.address_review_issues(action.arguments)
                elif action.action == "request_structure_revision":
                    if self.state["phase"] != "hydration":
                        raise ValueError("STRUCTURE_REVISION_WRONG_PHASE")
                    self.state["approved_route_digest"] = None
                    self.state.pop("assembly_fallback", None)
                    for material in self.state["tool_materials"]:
                        if material.get("inference"):
                            material["inference_invalidated"] = True
                    self.state["phase"] = "structure"
                    self.state["feedback"] = {"structure_revision_required": action.reason}
                    if self.state["structure_reviews"] >= STRUCTURE_REVIEW_LIMIT:
                        self.state["status"] = "needs_review"
                else:
                    self.state["status"] = "needs_review"
                    self.state["feedback"] = {"blocked": action.reason}
            except (ValueError, KeyError, RuntimeError, JsonFileError, SchemaViolation) as exc:
                self.state["feedback"] = {"action_error": str(exc)[:3000]}
                self.state.setdefault("action_errors", []).append(
                    {"action_number": self.state["actions"], "error": str(exc)[:3000]}
                )
                failed_action = (
                    action.model_dump(exclude={"reason"})
                    if action is not None
                    else {
                        "invalid_action": response.parsed.model_dump()
                        if response.parsed is not None
                        else response.content
                    }
                )
                fingerprint = digest({"action": failed_action, "error": str(exc)})
                previous = self.state.get("last_action_failure", {})
                count = previous.get("count", 0) + 1 if previous.get("fingerprint") == fingerprint else 1
                self.state["last_action_failure"] = {"fingerprint": fingerprint, "count": count}
                if count >= 3:
                    self.state["status"] = "needs_review"
                    self.state["feedback"]["blocked"] = (
                        "REPEATED_ACTION_FAILURE: same action and arguments failed three times; "
                        "saved work requires correction before continuation"
                    )
            else:
                self.state.pop("last_action_failure", None)
            await self.checkpoint()
        if self.state["status"] == "running":
            self.state["status"] = "needs_review"
            self.state["feedback"] = {"blocked": "action budget exhausted"}
            await self.checkpoint()
        await self.read()
        await self.check_source()
        if (
            self.state["approved_route_digest"]
            and digest(self.document["route"]) != self.state["approved_route_digest"]
        ):
            raise ValueError("APPROVED_ROUTE_CHANGED")
        payload = {
            "schema_version": "2.1",
            "representation": "inline_smiles" if self.request.mode == "with_hydration" else "indexed",
            "route": inline_route(
                self.document,
                await self.catalogs(),
                provenance_errors=await self.assembly_provenance_errors(),
                include_notes=True,
            )
            if self.request.mode == "with_hydration"
            else copy.deepcopy(self.document["route"]),
            "status": self.state["status"],
            "file_id": self.request.file_id,
            "file_version": self.receipt["version"],
            "file_sha256": self.receipt["blob_ref"],
            "structure_reviews": self.state["structure_reviews"],
            "format_checks": self.state["format_checks"],
            "format_check_limit": self.request.format_check_limit,
            "approved_route_digest": self.state["approved_route_digest"],
            "reports": self.state["reports"],
            "feedback": self.state["feedback"],
            "chemical_content_reviewed": False,
        }
        complete = self.state["status"] in {"completed", "structure_completed"}
        return SkillResult(
            artifacts=[
                ArtifactDraft(
                    artifact_type="single_route_extraction",
                    payload=payload,
                    schema_name="single_route_extraction",
                    schema_version="2.1",
                    status="completed" if complete else "needs_review",
                    upstreams=[self.receipt["blob_ref"]],
                )
            ],
            quality=SkillQuality(status="ok" if complete else "needs_review"),
        )


async def run(inputs: dict[str, Any], ctx: SkillContext) -> SkillResult:
    controller = Controller(ExtractionInput.model_validate(inputs), ctx)
    try:
        return await controller.execute()
    except BaseException as exc:
        if controller.state and controller.revision:
            controller.state["status"] = "interrupted"
            controller.state["feedback"] = {"interrupted": f"{type(exc).__name__}: {exc}"[:2000]}
            await asyncio.shield(controller.checkpoint())
        raise
