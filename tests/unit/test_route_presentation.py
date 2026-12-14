"""Delivery contracts: local SMILES, full members and immutable source snapshots."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, ValidationError

from drugpaper.documents.route_extraction.presentation import inline_route, inline_route_schema

ROOT = Path(__file__).resolve().parents[2]


def example() -> dict[str, Any]:
    return json.loads((ROOT / "docs/validation/figure2-working-file-v15-2026-12-12.json").read_text())  # type: ignore[no-any-return]


def test_all_members_inline_without_changing_reviewed_route() -> None:
    document = example()
    before = copy.deepcopy(document)
    route = inline_route(document)
    Draft202012Validator(inline_route_schema()).validate(route)
    assert document == before
    assert route["steps"] == document["route"]["steps"]
    assert '"molecule_index"' not in json.dumps(route)
    assert '"catalog_ref"' not in json.dumps(route)
    controls = json.loads((ROOT / "docs/validation/molecule-assembly-controls-2026-12-12.json").read_text())[
        "expected_smiles"
    ]
    groups = [g for n in route["nodes"].values() for g in n.get("groups", [])]
    assert len(groups) == 25
    assert {g["reference"]: g["complete_smiles"] for g in groups} == controls
    assert all(g["assembly_status"] == "resolved" and g["assembly_result_ref"] for g in groups)
    assert "<sep>" in route["nodes"]["n1"]["esmiles"]
    assert "<sep>" not in route["nodes"]["n0"]["smiles"]


def test_nested_supplementary_fragment_and_missing_recognition() -> None:
    document = example()
    node = document["route"]["nodes"]["n1"]
    node["groups"][0]["substituents"]["X"] = {"kind": "molecule", "molecule_index": 0, "catalog_ref": "other"}
    node["variable_definitions"]["domains"]["X"] = [
        {"kind": "molecule", "molecule_index": 0, "catalog_ref": "other"}
    ]
    document["route"]["nodes"]["n0"].update(kind="reference_only", molecule_index=None)
    route = inline_route(document, {"other": {"molecules": [{"index": 0, "smi": "Cl"}]}})
    Draft202012Validator(inline_route_schema()).validate(route)
    assert route["nodes"]["n0"]["smiles"] is None
    assert route["nodes"]["n1"]["groups"][0]["substituents"]["X"] == {"kind": "molecule", "smiles": "Cl"}
    assert route["nodes"]["n1"]["variable_definitions"]["domains"]["X"][0]["smiles"] == "Cl"
    with pytest.raises(ValueError, match="FINAL_CATALOG_MISSING"):
        inline_route(document)


@pytest.mark.parametrize("status", ["pending", "ambiguous", "needs_input", "unsupported", "failed"])
def test_incomplete_member_never_invents_complete_smiles(status: str) -> None:
    document = example()
    entry = document["hydration"]["members"]["n1_member_1"]
    entry.update(status=status, diagnostics=[{"code": "MISSING_SITE", "message": "site unknown"}])
    group = inline_route(document)["nodes"]["n1"]["groups"][0]
    assert group["complete_smiles"] is None
    assert group["assembly_status"] == status
    assert group["assembly_diagnostics"][0]["code"] == "MISSING_SITE"


def test_unverified_member_is_not_published_as_success() -> None:
    route = inline_route(example(), provenance_errors=["n1_member_1: wrong candidate"])
    group = route["nodes"]["n1"]["groups"][0]
    assert group["complete_smiles"] is None and group["assembly_status"] == "failed"


@pytest.mark.parametrize("status,smiles", [("resolved", None), ("failed", "CC")])
def test_schema_rejects_inconsistent_success_status(status: str, smiles: str | None) -> None:
    route = inline_route(example())
    group = route["nodes"]["n1"]["groups"][0]
    group.update(assembly_status=status, complete_smiles=smiles)
    with pytest.raises(ValidationError):
        Draft202012Validator(inline_route_schema()).validate(route)


@pytest.mark.parametrize("value", ["*CC", "CC<sep><a>0:R</a>", ""])
def test_unfinished_scaffold_cannot_become_complete_smiles(value: str) -> None:
    document = example()
    document["hydration"]["members"]["n1_member_1"]["normalized_structure"]["value"] = value
    with pytest.raises(ValueError, match="FINAL_MEMBER_NOT_CONCRETE"):
        inline_route(document)
