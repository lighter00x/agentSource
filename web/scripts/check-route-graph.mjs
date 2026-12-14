import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/routeGraph.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { buildRouteGraph, buildIndexedRouteGraph, layoutRouteGraph, edgePath, matchingRouteResult, routeGraphUrl } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
const delivery = JSON.parse(await readFile(new URL("../../docs/validation/figure2-route-and-molecules-2026-12-12.json", import.meta.url), "utf8"));
const before = JSON.stringify(delivery);
const graph = buildRouteGraph(delivery.route);
assert.equal(graph.vertices.filter(v => v.kind === "molecule").length, 5);
assert.equal(graph.vertices.filter(v => v.kind === "step").length, 4);
assert.equal(graph.edges.length, 8);
assert.equal(graph.vertices.find(v => v.sourceId === "n1").node.groups.length, 10);
assert.equal(graph.vertices.find(v => v.sourceId === "n3").node.groups.length, 15);
assert.ok(graph.vertices.filter(v => v.kind === "step").every(v => v.subtitle === "未报告条件"));
const positions = layoutRouteGraph(graph);
positions["node:n0"] = { x: -50, y: 380 };
for (const edge of graph.edges) assert.doesNotMatch(edgePath(edge, graph, positions), /NaN|Infinity|undefined/);
assert.equal(JSON.stringify(delivery), before, "layout/drag must never edit the final JSON");

const branch = structuredClone(delivery.route);
branch.steps = { s0: { ...branch.steps.s0, reactants: ["n0", "n1"], products: ["n2", "n3"], direction: "reversible", conditions_status: "reported", conditions: [{ label: "i)", text: "80 °C, 2 h" }] } };
const hypergraph = buildRouteGraph(branch);
assert.equal(hypergraph.vertices.filter(v => v.kind === "step").length, 1);
assert.equal(hypergraph.edges.length, 4, "one step must not become four independent reactions");
assert.ok(hypergraph.edges.every(e => e.direction === "reversible"));
assert.match(hypergraph.vertices.find(v => v.kind === "step").subtitle, /i\) 80 °C, 2 h/);
branch.steps.s0.direction = "unknown";
assert.ok(buildRouteGraph(branch).edges.every(e => e.direction === "unknown"));

const cyclic = structuredClone(delivery.route);
cyclic.steps.s1.products = ["n0"];
const cyclicGraph = buildRouteGraph(cyclic);
const cyclicLayout = layoutRouteGraph(cyclicGraph);
assert.equal(Object.keys(cyclicLayout).length, cyclicGraph.vertices.length, "cycles and isolated nodes must remain visible");
for (const e of cyclicGraph.edges) assert.doesNotMatch(edgePath(e, cyclicGraph, cyclicLayout), /NaN|undefined/);

const bad = structuredClone(delivery.route);
bad.steps.s0.products = ["invented"];
assert.throws(() => buildRouteGraph(bad), /端点/);
bad.steps.s0.products = ["n1"];
bad.nodes.n0.smiles = 123;
assert.throws(() => buildRouteGraph(bad), /节点/);
assert.throws(() => buildRouteGraph({}), /缺少/);

const page = { source: delivery.source };
const args = [delivery.source.document_id, delivery.source.layout_blob_ref, delivery.source.block_ref, delivery.source.source_image_blob_ref];
assert.equal(matchingRouteResult(page, ...args), true);
for (let i = 0; i < args.length; i++) {
  const changed = [...args]; changed[i] = "stale";
  assert.equal(matchingRouteResult(page, ...changed), false);
}
console.log("route graph: actual 5/4/25 delivery, hyperedges, direction/conditions, cycles, immutable layout and source isolation passed");

const other = {
  nodes: Object.fromEntries(["alpha-source", "beta-product", "gamma-branch"].map(id => [id, { kind: "concrete", references: [id], description: "independent fixture", smiles: "C", groups: [] }])),
  steps: { arbitrary_step: { reactants: ["alpha-source"], products: ["beta-product", "gamma-branch"], label: "b", display_order: 7, relation_kind: "reaction", conditions_status: "reported", conditions: [{ label: null, text: "80 °C" }], direction: "reversible" } }
};
const otherGraph = buildRouteGraph(other);
assert.equal(otherGraph.vertices.length, 4);
assert.equal(otherGraph.edges.length, 3);
assert.deepEqual(otherGraph.vertices.filter(v => v.kind === "molecule").map(v => v.sourceId), Object.keys(other.nodes));
assert.ok(otherGraph.edges.every(e => e.direction === "reversible"));
assert.equal(routeGraphUrl("art_other-result"), "/graphs/routes/art_other-result");
for (const id of ["../private", "<script>", "", "a".repeat(65)]) assert.throws(() => routeGraphUrl(id));
console.log("artifact URLs and independent graph IDs/branch topology passed");

const working = JSON.parse(await readFile(new URL("../../docs/validation/scheme1-route-contract-affinity-v17-2026-12-13.json", import.meta.url), "utf8"));
const indexedBefore = JSON.stringify(working.working_file.route);
const preview = buildIndexedRouteGraph(working.working_file.route);
assert.equal(preview.vertices.filter(v => v.kind === "molecule").length, 11);
assert.equal(preview.vertices.filter(v => v.kind === "step").length, 5);
assert.ok(preview.vertices.filter(v => v.node).every(v => v.node.indexed && v.node.smiles === null));
assert.equal(JSON.stringify(working.working_file.route), indexedBefore);
const invalidIndex = structuredClone(working.working_file.route);
Object.values(invalidIndex.nodes)[0].molecule_index = -1;
assert.throws(() => buildIndexedRouteGraph(invalidIndex), /index/);
console.log("indexed previews: persisted multi-route JSON, placeholders, immutable source and invalid indices passed");

// Review notes must follow the selected molecule/member and survive display-only layout.
const inferred = structuredClone(delivery.route);
const note = { issue: "Two possible sites", reason: "Image and chemical knowledge select this candidate", evidence_refs: ["ev_source"] };
inferred.nodes.n0.assembly_note = note;
inferred.nodes.n1.groups[0].assembly_note = { ...note, reason: "Member-specific hypothesis" };
const inferredBefore = JSON.stringify(inferred);
const inferredGraph = buildRouteGraph(inferred);
assert.equal(inferredGraph.vertices.find(v => v.sourceId === "n0").node.assembly_note.issue, note.issue);
assert.equal(inferredGraph.vertices.find(v => v.sourceId === "n1").node.groups[0].assembly_note.reason, "Member-specific hypothesis");
assert.equal(inferredGraph.vertices.find(v => v.sourceId === "n1").node.groups[1].assembly_note, undefined);
layoutRouteGraph(inferredGraph);
assert.equal(JSON.stringify(inferred), inferredBefore);
inferred.nodes.n0.assembly_note = { ...note, method: "unapproved-extra" };
assert.throws(() => buildRouteGraph(inferred), /节点/);
console.log("inference notes: exact three-field contract, node/member isolation and immutable layout passed");
