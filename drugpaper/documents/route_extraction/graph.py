"""Deterministic graph inspection for evidence-guided structure preparation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from pydantic import Field, model_validator

from drugpaper.documents.route_extraction.contracts import Strict
from drugpaper.json_files.schemas import ReadFile
from drugpaper.json_files.service import JsonFileService
from drugpaper.storage.base import BlobStore, sha256_hex
from drugpaper.tools.protocol import Tool, ToolContext, ToolResult, tool


class AtomReplacement(Strict):
    atom_map: int = Field(ge=1, le=128)
    element: str = Field(pattern=r"^[A-Z][a-z]?$")


class GraphInput(Strict):
    esmiles: str | None = Field(default=None, min_length=1, max_length=8192)
    file_id: str | None = Field(default=None, min_length=1, max_length=64)
    node_id: str | None = Field(default=None, min_length=1, max_length=100)
    remove_atom_maps: list[int] = Field(default_factory=list, max_length=64)
    replace_atoms: list[AtomReplacement] = Field(default_factory=list, max_length=16)
    reason: str = Field(default="", max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def removal_reason(self) -> GraphInput:
        if bool(self.file_id) != bool(self.node_id) or bool(self.esmiles) == bool(self.file_id):
            raise ValueError("provide esmiles OR file_id + node_id")
        if (self.remove_atom_maps or self.replace_atoms) and (
            not self.reason.strip() or not self.evidence_refs
        ):
            raise ValueError(
                "editing a prepared graph requires an explicit reason and source evidence references"
            )
        if len(set(self.remove_atom_maps)) != len(self.remove_atom_maps):
            raise ValueError("duplicate removed atom-map")
        replacement_maps = {r.atom_map for r in self.replace_atoms}
        if len(replacement_maps) != len(self.replace_atoms) or replacement_maps & set(self.remove_atom_maps):
            raise ValueError("duplicate or removed replacement atom-map")
        return self


async def bound_structure(
    files: JsonFileService, blobs: BlobStore, ctx: ToolContext, file_id: str, node_id: str
) -> tuple[str, dict[str, Any]]:
    if not ctx.session_id or not ctx.task_id:
        raise ValueError("SESSION_TASK_REQUIRED")
    receipt = await files.read(ctx.user_id, ctx.session_id, ReadFile(file_id=file_id))
    if receipt["writer_task_id"] != ctx.task_id:
        raise ValueError("WRITER_MISMATCH")
    raw = await blobs.get(receipt["blob_ref"])
    if sha256_hex(raw) != receipt["blob_ref"]:
        raise ValueError("SOURCE_HASH_MISMATCH")
    document = json.loads(raw)
    if document["source"]["document_id"] != ctx.scope_id:
        raise ValueError("DOCUMENT_SCOPE_MISMATCH")
    source = document["hydration"]["nodes"].get(node_id, {}).get("raw_structure")
    if not source:
        raise ValueError("NODE_RAW_STRUCTURE_NOT_HYDRATED")
    return source["value"], {"file_id": file_id, "node_id": node_id, "file_sha256": receipt["blob_ref"]}


def inspect_graph(args: GraphInput) -> tuple[dict[str, Any], bytes]:
    # Optional dependency: keep the generic framework importable without chemistry extras.
    from rdkit import Chem
    from rdkit.Chem.Draw import rdMolDraw2D

    if args.esmiles is None:
        raise ValueError("BOUND_SOURCE_NOT_RESOLVED")
    source, _, annotations = args.esmiles.partition("<sep>")
    if any(c.isspace() for c in source):
        raise ValueError("INVALID_STRUCTURE: SMILES cannot contain names or whitespace")
    mol = Chem.MolFromSmiles(source)
    if mol is None or not mol.GetNumAtoms():
        raise ValueError("INVALID_STRUCTURE")
    if mol.GetNumAtoms() > 128:
        raise ValueError("GRAPH_ATOM_BUDGET: maximum 128 atoms")
    if any(atom.GetAtomMapNum() for atom in mol.GetAtoms()):
        raise ValueError("SOURCE_ALREADY_MAPPED: provide the frozen recognition string without invented maps")
    for index, atom in enumerate(mol.GetAtoms()):
        atom.SetAtomMapNum(index + 1)
    source_mapped = Chem.MolToSmiles(mol)
    if not set(args.remove_atom_maps) <= set(range(1, mol.GetNumAtoms() + 1)):
        raise ValueError("UNKNOWN_ATOM_MAP")
    editable = Chem.RWMol(mol)
    for replacement in args.replace_atoms:
        if replacement.atom_map > mol.GetNumAtoms():
            raise ValueError("UNKNOWN_ATOM_MAP")
        number = Chem.GetPeriodicTable().GetAtomicNumber(replacement.element)
        if not number:
            raise ValueError("UNKNOWN_ELEMENT")
        atom = editable.GetAtomWithIdx(replacement.atom_map - 1)
        atom.SetAtomicNum(number)
        atom.SetNoImplicit(False)
        atom.SetNumExplicitHs(0)
    for index in sorted((m - 1 for m in args.remove_atom_maps), reverse=True):
        editable.RemoveAtom(index)
    base = editable.GetMol()
    if not base.GetNumAtoms():
        raise ValueError("EMPTY_PREPARED_GRAPH")
    base.UpdatePropertyCache(strict=False)
    Chem.SanitizeMol(base)
    atoms = [
        {
            "atom_index": atom.GetIdx(),
            "atom_map": atom.GetAtomMapNum(),
            "element": atom.GetSymbol(),
            "aromatic": atom.GetIsAromatic(),
            "hydrogens": atom.GetTotalNumHs(),
            "charge": atom.GetFormalCharge(),
            "neighbors": [n.GetAtomMapNum() for n in atom.GetNeighbors()],
        }
        for atom in base.GetAtoms()
    ]
    ring_anchors = []
    for ring in base.GetRingInfo().AtomRings():
        indices = set(ring)
        for anchor in ring:
            external = [
                n.GetAtomMapNum()
                for n in base.GetAtomWithIdx(anchor).GetNeighbors()
                if n.GetIdx() not in indices
            ]
            if not external:
                continue
            distances = {anchor: 0}
            queue = [anchor]
            for current in queue:
                for neighbor in base.GetAtomWithIdx(current).GetNeighbors():
                    idx = neighbor.GetIdx()
                    if idx in indices and idx not in distances:
                        distances[idx] = distances[current] + 1
                        queue.append(idx)
            ring_anchors.append(
                {
                    "anchor_atom_map": base.GetAtomWithIdx(anchor).GetAtomMapNum(),
                    "external_neighbors": external,
                    "ring_bond_distances": {
                        str(base.GetAtomWithIdx(idx).GetAtomMapNum()): distance
                        for idx, distance in distances.items()
                    },
                }
            )
    drawer = rdMolDraw2D.MolDraw2DCairo(1100, 650)
    rdMolDraw2D.PrepareAndDrawMolecule(
        drawer, base, legend="Derived graph: labels are atom-maps, not paper locants or detection indices"
    )
    drawer.FinishDrawing()
    return {
        "source_esmiles_sha256": sha256_hex(args.esmiles.encode()),
        "source_esmiles": args.esmiles,
        "source_annotations": annotations,
        "source_mapped_smiles": source_mapped,
        "base_mapped_smiles": Chem.MolToSmiles(base),
        "atoms": atoms,
        "rings": [
            [base.GetAtomWithIdx(i).GetAtomMapNum() for i in ring] for ring in base.GetRingInfo().AtomRings()
        ],
        "ring_anchors": ring_anchors,
        "removed_atom_maps": args.remove_atom_maps,
        "replaced_atoms": [r.model_dump() for r in args.replace_atoms],
        "reason": args.reason,
        "evidence_refs": args.evidence_refs,
        "derived_graph": True,
        "note": "Maps initially equal recognition SMILES atom index + 1 and stay stable after removal. This is NOT a paper position_map; compare the source image before choosing locants. Source annotations are not silently migrated.",
    }, drawer.GetDrawingText()


def graph_preparation_tool(
    blobs_for: Callable[[str], BlobStore], files: JsonFileService | None = None
) -> Tool:
    @tool(
        "prepare_molecule_graph",
        "检查原始E-SMILES，返回稳定atom-map骨架、原子/环/邻接信息及映射标注图；可按显式map移除需重新定位的变量支链。只做结构准备，不推断论文位点或生成成员答案；写入派生Blob，不覆盖识别记录。",
        input_model=GraphInput,
        side_effect="compute",
        timeout_s=30,
        max_output_chars=30000,
    )
    async def prepare(ctx: ToolContext, args: GraphInput) -> ToolResult:
        try:
            source_binding = None
            if args.file_id and args.node_id:
                if files is None:
                    raise ValueError("BOUND_SOURCE_UNAVAILABLE")
                value, source_binding = await bound_structure(
                    files, blobs_for(ctx.user_id), ctx, args.file_id, args.node_id
                )
                args = args.model_copy(update={"esmiles": value, "file_id": None, "node_id": None})
            data, png = await asyncio.to_thread(inspect_graph, args)
            data["source_binding"] = source_binding
            store = blobs_for(ctx.user_id)
            graph_ref = await store.put(json.dumps(data, ensure_ascii=False).encode(), "application/json")
            image_ref = await store.put(png, "image/png")
            return ToolResult(
                ok=True,
                data={
                    **data,
                    "graph_ref": graph_ref,
                    "context_image": True,
                    "image": {"blob_ref": image_ref, "mime": "image/png"},
                },
                refs=[graph_ref, image_ref],
            )
        except Exception as exc:
            return ToolResult(ok=False, error=f"GRAPH_PREPARATION_FAILED: {exc}")

    return prepare
