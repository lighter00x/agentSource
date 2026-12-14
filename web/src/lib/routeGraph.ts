import type { RouteMember, RouteNode, RouteResultPage, RouteStep, RouteValue } from "@/types";

export interface Point { x: number; y: number }
export interface GraphVertex {
  id: string;
  sourceId: string;
  kind: "molecule" | "step";
  label: string;
  subtitle: string;
  width: number;
  height: number;
  node?: RouteNode;
  step?: RouteStep;
}
export interface GraphEdge { id: string; from: string; to: string; direction: "forward" | "reversible" | "unknown" }
export interface RouteGraph { vertices: GraphVertex[]; edges: GraphEdge[] }
const nodeKey = (id: string): string => `node:${id}`;
const stepKey = (id: string): string => `step:${id}`;

export function routeGraphUrl(artifactId: string): string {
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(artifactId)) throw new Error("产物编号不合法。");
  return `/graphs/routes/${encodeURIComponent(artifactId)}`;
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
const texts = (value: unknown): value is string[] => Array.isArray(value) && value.every((v) => typeof v === "string");
const nullableText = (value: unknown): boolean => value === null || typeof value === "string";
function validValue(value: unknown): boolean {
  return record(value) && (value.kind === "text" ? typeof value.text === "string"
    : value.kind === "molecule" ? nullableText(value.smiles) && (value.esmiles === undefined || typeof value.esmiles === "string")
      : value.kind === "unresolved" && typeof value.reason === "string");
}
function validNote(value: unknown): boolean {
  return value === undefined || (record(value) && Object.keys(value).sort().join(',') === 'evidence_refs,issue,reason'
    && typeof value.issue === 'string' && value.issue.trim().length > 0
    && typeof value.reason === 'string' && value.reason.trim().length > 0
    && texts(value.evidence_refs));
}
function validMember(value: unknown): boolean {
  return record(value) && typeof value.variant_id === "string" && typeof value.reference === "string"
    && record(value.scaffold) && nullableText(value.scaffold.smiles)
    && record(value.substituents) && Object.values(value.substituents).every(validValue)
    && record(value.positions) && Object.values(value.positions).every((p) => typeof p === "string")
    && validNote(value.assembly_note) && nullableText(value.complete_smiles) && typeof value.assembly_status === "string";
}

/** Indexed view adapter: placeholders come only from persisted indices. */
export function buildIndexedRouteGraph(value: unknown): RouteGraph {
  if (!record(value) || !record(value.nodes) || !record(value.steps)) throw new Error("工作JSON缺少节点或步骤。");
  function link(raw: unknown): Record<string, unknown> {
    if (!record(raw) || !(raw.molecule_index === null || (Number.isInteger(raw.molecule_index) && Number(raw.molecule_index) >= 0))) throw new Error("工作JSON分子index无效。");
    if (raw.catalog_ref !== undefined && raw.catalog_ref !== null && typeof raw.catalog_ref !== "string") throw new Error("分子目录引用无效。");
    return { ...raw, smiles: null };
  }
  const nodes = Object.fromEntries(Object.entries(value.nodes).map(([id, raw]) => {
    const node = link(raw);
    if (node.groups !== undefined) {
      if (!Array.isArray(node.groups)) throw new Error("工作JSON成员列表无效。");
      node.groups = node.groups.map((member: unknown) => {
        if (!record(member) || !record(member.substituents)) throw new Error("工作JSON成员无效。");
        return { ...member, indexed: true, scaffold: link(member.scaffold),
          substituents: Object.fromEntries(Object.entries(member.substituents).map(([key,v]) => [key, record(v) && v.kind === "molecule" ? link(v) : v])),
          complete_smiles: null, assembly_status: "not_delivered", assembly_diagnostics: [], assembly_result_ref: null };
      });
    }
    return [id, { ...node, indexed: true }];
  }));
  return buildRouteGraph({ ...value, nodes });
}

/** Validate the delivered route before drawing; no lookup in raw recognition data. */
export function buildRouteGraph(value: unknown): RouteGraph {
  if (!record(value) || !record(value.nodes) || !record(value.steps)) throw new Error("解析JSON缺少节点或步骤。");
  const nodes = Object.entries(value.nodes);
  const steps = Object.entries(value.steps);
  if (!nodes.length) throw new Error("解析结果没有节点。");
  if (nodes.length + steps.length > 500) throw new Error("节点与步骤超过500项，请分段查看结果。");
  const vertices: GraphVertex[] = nodes.map(([id, raw]) => {
    if (!record(raw) || !validNote(raw.assembly_note) || !texts(raw.references) || typeof raw.description !== "string" || !nullableText(raw.smiles)
      || !["concrete", "generic", "reference_only", "unresolved"].includes(String(raw.kind))
      || (raw.esmiles !== undefined && typeof raw.esmiles !== "string")
      || (raw.groups !== undefined && (!Array.isArray(raw.groups) || !raw.groups.every(validMember)))) {
      throw new Error(`节点 ${id} 不符合最终解析格式。`);
    }
    const node = raw as unknown as RouteNode;
    return {
      id: nodeKey(id), sourceId: id, kind: "molecule", label: node.references.join(" / ") || (node.indexed && node.molecule_index != null ? `分子框 #${node.molecule_index}` : "未编号分子"),
      subtitle: node.kind === "generic" ? `通式 · ${node.groups?.length ?? 0} 个成员`
        : node.kind === "reference_only" ? "仅指代节点" : node.kind === "unresolved" ? "待确认分子" : "分子节点",
      width: 166, height: 76, node,
    };
  });
  const edges: GraphEdge[] = [];
  for (const [id, raw] of steps) {
    if (!record(raw) || !texts(raw.reactants) || !texts(raw.products) || !raw.reactants.length || !raw.products.length
      || [...raw.reactants, ...raw.products].some((n) => !Object.hasOwn(value.nodes as object, n))
      || !nullableText(raw.label) || !Number.isInteger(raw.display_order)
      || !Array.isArray(raw.conditions) || !raw.conditions.every((c) => record(c) && nullableText(c.label) && typeof c.text === "string")
      || !["reported", "not_reported", "unreadable"].includes(String(raw.conditions_status))
      || !["reaction", "optimization", "unspecified"].includes(String(raw.relation_kind))
      || (raw.direction !== undefined && !["forward", "reversible", "unknown"].includes(String(raw.direction)))) {
      throw new Error(`步骤 ${id} 存在无效端点、方向或条件。`);
    }
    const step = raw as unknown as RouteStep;
    const direction = step.direction ?? "forward";
    const conditions = step.conditions.map((c) => `${c.label ? `${c.label} ` : ""}${c.text}`).join("；");
    vertices.push({
      id: stepKey(id), sourceId: id, kind: "step", step, width: 140, height: 58,
      label: step.label || `步骤 ${step.display_order + 1}`,
      subtitle: conditions || (step.conditions_status === "unreadable" ? "条件不可辨认"
        : step.conditions_status === "not_reported" ? "未报告条件" : "条件记录为空"),
    });
    step.reactants.forEach((n, i) => edges.push({ id: `${stepKey(id)}:in:${i}`, from: nodeKey(n), to: stepKey(id), direction }));
    step.products.forEach((n, i) => edges.push({ id: `${stepKey(id)}:out:${i}`, from: stepKey(id), to: nodeKey(n), direction }));
    if (edges.length > 2000) throw new Error("连接数量超过2000条，请分段查看结果。");
  }
  return { vertices, edges };
}

/** Layout is presentation only. Cycles and isolated nodes remain visible. */
export function layoutRouteGraph(graph: RouteGraph): Record<string, Point> {
  const incoming = new Map(graph.vertices.map((n) => [n.id, 0]));
  const outgoing = new Map(graph.vertices.map((n) => [n.id, [] as string[]]));
  for (const e of graph.edges) {
    incoming.set(e.to, incoming.get(e.to)! + 1);
    outgoing.get(e.from)!.push(e.to);
  }
  const ranks = new Map<string, number>();
  const queue = graph.vertices.filter((n) => !incoming.get(n.id)).map((n) => n.id);
  queue.forEach((id) => ranks.set(id, 0));
  for (let i = 0; i < queue.length; i++) {
    const id = queue[i]!;
    for (const next of outgoing.get(id)!) {
      ranks.set(next, Math.max(ranks.get(next) ?? 0, ranks.get(id)! + 1));
      incoming.set(next, incoming.get(next)! - 1);
      if (!incoming.get(next)) queue.push(next);
    }
  }
  const visited = new Set(queue);
  let cyclic = 0;
  for (const n of graph.vertices) if (!visited.has(n.id)) ranks.set(n.id, (cyclic++) % 4);
  const rows = new Map<number, number>();
  return Object.fromEntries(graph.vertices.map((n) => {
    const rank = ranks.get(n.id) ?? 0;
    const row = rows.get(rank) ?? 0;
    rows.set(rank, row + 1);
    return [n.id, { x: 130 + rank * 205, y: 100 + row * 130 }];
  }));
}

export function graphBounds(graph: RouteGraph, points: Record<string, Point>): { width: number; height: number } {
  return {
    width: Math.max(640, ...graph.vertices.map((n) => (points[n.id]?.x ?? 0) + n.width / 2 + 60)),
    height: Math.max(310, ...graph.vertices.map((n) => (points[n.id]?.y ?? 0) + n.height / 2 + 60)),
  };
}

export function edgePath(edge: GraphEdge, graph: RouteGraph, positions: Record<string, Point>): string {
  const a = positions[edge.from], b = positions[edge.to];
  const source = graph.vertices.find((n) => n.id === edge.from)!;
  const target = graph.vertices.find((n) => n.id === edge.to)!;
  const dx = b.x - a.x, dy = b.y - a.y;
  if (Math.hypot(dx, dy) < 1) return `M ${a.x} ${a.y} C ${a.x + 100} ${a.y - 100} ${b.x - 100} ${b.y - 100} ${b.x} ${b.y}`;
  const start = 1 / Math.max(Math.abs(dx) / (source.width / 2 + 3), Math.abs(dy) / (source.height / 2 + 3));
  const end = 1 / Math.max(Math.abs(dx) / (target.width / 2 + 8), Math.abs(dy) / (target.height / 2 + 8));
  const x1 = a.x + dx * Math.min(start, .45), y1 = a.y + dy * Math.min(start, .45);
  const x2 = b.x - dx * Math.min(end, .45), y2 = b.y - dy * Math.min(end, .45);
  const bend = dx < 0 ? 38 : -12;
  return `M ${x1} ${y1} Q ${(x1 + x2) / 2 - dy / Math.hypot(dx, dy) * bend} ${(y1 + y2) / 2 + dx / Math.hypot(dx, dy) * bend} ${x2} ${y2}`;
}

export function matchingRouteResult(page: RouteResultPage, documentId: string, layout: string, block: string, image: string): boolean {
  return page.source.document_id === documentId && page.source.layout_blob_ref === layout
    && page.source.block_ref === block && page.source.source_image_blob_ref === image;
}

export function valueLabel(value: RouteValue): string {
  return value.kind === "text" ? value.text : value.kind === "molecule" ? (value.molecule_index !== undefined ? `分子框 #${value.molecule_index ?? "未知"}` : value.smiles ?? "结构缺失") : value.reason;
}
export function memberSummary(member: RouteMember): string {
  return Object.entries(member.substituents).map(([k, v]) => `${k}=${valueLabel(v)}`).join("；");
}
