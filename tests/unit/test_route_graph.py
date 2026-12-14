"""Structure inspection, input/permission failures and real derived references."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from drugpaper.documents.route_extraction import graph
from drugpaper.gateway.base import ToolCall
from drugpaper.storage.localfs import LocalFsBlobStore
from drugpaper.tools.protocol import ToolContext
from drugpaper.tools.registry import ToolRegistry


@pytest.fixture
def registry(tmp_path: Path) -> tuple[ToolRegistry, LocalFsBlobStore]:
    store = LocalFsBlobStore(tmp_path / "blobs")
    return ToolRegistry([graph.graph_preparation_tool(lambda uid: store)]), store


async def invoke(registry: Any, arguments: dict[str, Any], allowed: bool = True) -> Any:
    return await registry[0].invoke(
        ToolContext(run_id="graph-test", trace_id="trace"),
        ToolCall(id="graph", name="prepare_molecule_graph", arguments=arguments),
        allowed={"prepare_molecule_graph"} if allowed else set(),
        truncate=False,
    )


async def test_graph_atom_maps_and_reference_blobs(registry: Any) -> None:
    result = await invoke(registry, {"esmiles": "CCO<sep>"})
    assert result.ok, result.error
    assert [a["atom_map"] for a in result.data["atoms"]] == [1, 2, 3]
    assert result.data["source_esmiles"] == "CCO<sep>"
    assert result.data["context_image"] is True
    for ref in result.refs:
        assert await registry[1].exists(ref)
    saved = json.loads(await registry[1].get(result.data["graph_ref"]))
    assert saved["derived_graph"] is True and saved["source_mapped_smiles"]


async def test_graph_edits_preserve_original_ids_and_source(registry: Any) -> None:
    result = await invoke(
        registry,
        {
            "esmiles": "CCO",
            "remove_atom_maps": [1],
            "reason": "Reposition an evidence-identified variable branch",
            "evidence_refs": ["source-e1"],
        },
    )
    assert result.ok, result.error
    assert result.data["source_esmiles"] == "CCO"
    assert [a["atom_map"] for a in result.data["atoms"]] == [2, 3]
    assert "source-e1" not in result.refs
    replaced = await invoke(
        registry,
        {
            "esmiles": "*C",
            "replace_atoms": [{"atom_map": 1, "element": "O"}],
            "reason": "Resolve an image placeholder for preparation",
            "evidence_refs": ["source-e1"],
        },
    )
    assert replaced.ok and replaced.data["atoms"][0]["element"] == "O"


async def test_ring_anchor_distances_are_graph_facts_not_paper_labels(registry: Any) -> None:
    result = await invoke(registry, {"esmiles": "Cc1ccccc1"})
    assert result.ok, result.error
    anchor = result.data["ring_anchors"][0]
    assert anchor["anchor_atom_map"] == 2 and anchor["external_neighbors"] == [1]
    assert sorted(anchor["ring_bond_distances"].values()) == [0, 1, 1, 2, 2, 3]


@pytest.mark.parametrize(
    "arguments",
    [{"esmiles": ""}, {"esmiles": "CC", "remove_atom_maps": [1]}, {"esmiles": "CC", "unexpected": True}],
)
async def test_graph_rejects_invalid_parameters(registry: Any, arguments: Any) -> None:
    result = await invoke(registry, arguments)
    assert not result.ok and not result.refs


async def test_graph_denies_unexposed_tool(registry: Any) -> None:
    denied = await invoke(registry, {"esmiles": "CC"}, allowed=False)
    assert not denied.ok
    missing = await ToolRegistry([]).invoke(
        ToolContext(run_id="r", trace_id="t"),
        ToolCall(id="c", name="prepare_molecule_graph", arguments={"esmiles": "CC"}),
        allowed={"prepare_molecule_graph"},
    )
    assert not missing.ok


async def test_graph_implementation_failure_is_explicit(registry: Any, monkeypatch: Any) -> None:
    def fail(args: Any) -> Any:
        raise RuntimeError("synthetic renderer failure")

    monkeypatch.setattr(graph, "inspect_graph", fail)
    result = await invoke(registry, {"esmiles": "CC"})
    assert not result.ok and "synthetic renderer failure" in result.error and not result.refs
