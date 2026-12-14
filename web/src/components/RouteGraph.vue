<script setup lang="ts">
import AssemblyNoteView from "./AssemblyNoteView.vue";
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { edgePath, graphBounds, layoutRouteGraph, memberSummary, type GraphVertex, type Point, type RouteGraph } from "@/lib/routeGraph";

const props = defineProps<{ graph: RouteGraph; resultKey: string }>();
const positions = ref<Record<string, Point>>({});
const selected = ref<string | null>(null);
const full = ref(false);
const panel = ref<HTMLElement | null>(null);
const svg = ref<SVGSVGElement | null>(null);
const zoom = ref(1);
const pan = ref<Point>({ x: 0, y: 0 });
const saveNotice = ref("");
const bounds = ref({ width: 640, height: 310 });
const active = computed(() => props.graph.vertices.find((v) => v.id === selected.value) ?? null);
const activeMemberId = ref<string | null>(null);
const activeMember = computed(() => active.value?.node?.groups?.find((m) => m.variant_id === activeMemberId.value) ?? null);
const markerId = `route-arrow-${Math.random().toString(36).slice(2)}`;
let drag: { id: string | null; pointer: number; start: Point; origin: Point } | null = null;
const storageKey = (): string => `route-graph-layout-v1:${props.resultKey}`;

function save(): void {
  try { localStorage.setItem(storageKey(), JSON.stringify(positions.value)); saveNotice.value = ""; }
  catch { saveNotice.value = "浏览器未能保存布局，本次拖拽仍有效。"; }
}
function reset(): void {
  positions.value = layoutRouteGraph(props.graph);
  bounds.value = graphBounds(props.graph, positions.value);
  pan.value = { x: 0, y: 0 }; zoom.value = 1;
  save();
}
watch(() => [props.graph, props.resultKey] as const, () => {
  endDrag();
  const initial = layoutRouteGraph(props.graph);
  try {
    const raw = localStorage.getItem(storageKey());
    if (raw && raw.length < 100000) {
      const saved: unknown = JSON.parse(raw);
      if (saved && typeof saved === "object" && !Array.isArray(saved)) for (const id of Object.keys(initial)) {
        const p = (saved as Record<string, unknown>)[id];
        if (p && typeof p === "object" && "x" in p && "y" in p && typeof p.x === "number" && typeof p.y === "number"
          && Number.isFinite(p.x) && Number.isFinite(p.y) && Math.abs(p.x) < 100000 && Math.abs(p.y) < 100000) initial[id] = { x: p.x, y: p.y };
      }
    }
  } catch { saveNotice.value = "已使用默认布局。"; }
  positions.value = initial;
  bounds.value = graphBounds(props.graph, initial);
  selected.value = props.graph.vertices.find((v) => v.kind === "molecule")?.id ?? null;
  pan.value = { x: 0, y: 0 }; zoom.value = 1;
}, { immediate: true });
watch(selected, () => { activeMemberId.value = null; });

function point(event: PointerEvent): Point | null {
  const matrix = svg.value?.getScreenCTM();
  if (!matrix) return null;
  const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  return { x: p.x, y: p.y };
}
function startDrag(event: PointerEvent, vertex: GraphVertex | null): void {
  if (event.button !== 0) return;
  const p = point(event);
  if (!p || !svg.value) return;
  if (vertex) selected.value = vertex.id;
  drag = { id: vertex?.id ?? null, pointer: event.pointerId, start: p, origin: { ...(vertex ? positions.value[vertex.id]! : pan.value) } };
  svg.value.setPointerCapture(event.pointerId);
  event.preventDefault();
}
function move(event: PointerEvent): void {
  if (!drag || event.pointerId !== drag.pointer) return;
  const p = point(event);
  if (!p) return;
  const divisor = drag.id === null ? 1 : zoom.value;
  const next = { x: drag.origin.x + (p.x - drag.start.x) / divisor, y: drag.origin.y + (p.y - drag.start.y) / divisor };
  if (drag.id === null) pan.value = next;
  else positions.value[drag.id] = next;
}
function endDrag(): void {
  if (!drag) return;
  if (svg.value?.hasPointerCapture(drag.pointer)) svg.value.releasePointerCapture(drag.pointer);
  if (drag.id !== null) save();
  drag = null;
}
function nudge(event: KeyboardEvent, vertex: GraphVertex): void {
  const directions: Record<string, Point> = { ArrowLeft: { x: -20, y: 0 }, ArrowRight: { x: 20, y: 0 }, ArrowUp: { x: 0, y: -20 }, ArrowDown: { x: 0, y: 20 } };
  const d = directions[event.key];
  if (!d) return;
  event.preventDefault(); event.stopPropagation();
  const p = positions.value[vertex.id]!;
  positions.value[vertex.id] = { x: p.x + d.x, y: p.y + d.y }; save();
}
async function toggleFull(): Promise<void> { full.value = !full.value; await nextTick(); panel.value?.focus(); }
function escape(event: KeyboardEvent): void {
  if (event.key === "Escape" && full.value) { event.stopPropagation(); full.value = false; }
}
function short(text: string, length = 22): string { return text.length > length ? `${text.slice(0, length)}…` : text; }
onBeforeUnmount(endDrag);
</script>

<template>
  <Teleport to="body" :disabled="!full">
    <section ref="panel" class="route-graph" :class="{ 'route-graph-full': full }" :role="full ? 'dialog' : 'region'"
      :aria-modal="full || undefined" aria-label="流程节点图" tabindex="-1" @keydown="escape">
      <div class="route-graph-toolbar">
        <strong>流程节点图</strong>
        <span>{{ graph.vertices.filter(v => v.kind === 'molecule').length }} 个分子 · {{ graph.vertices.filter(v => v.kind === 'step').length }} 个步骤</span>
        <div class="route-graph-actions">
          <button type="button" aria-label="缩小节点图" @click="zoom = Math.max(.25, zoom / 1.25)">−</button>
          <button type="button" aria-label="放大节点图" @click="zoom = Math.min(3, zoom * 1.25)">＋</button>
          <button type="button" @click="reset">重置布局</button>
          <button type="button" @click="toggleFull">{{ full ? '收起节点图' : '展开节点图' }}</button>
        </div>
      </div>
      <p class="route-graph-help">拖拽节点调整位置，拖拽空白平移；悬浮或点击查看详情。布局仅保存在本浏览器。</p>
      <p v-if="saveNotice" class="route-graph-help" role="status">{{ saveNotice }}</p>
      <div class="route-graph-content">
        <svg ref="svg" class="route-graph-canvas" :viewBox="`0 0 ${bounds.width} ${bounds.height}`" aria-label="可拖拽流程图"
          @pointerdown.self="startDrag($event, null)" @pointermove="move" @pointerup="endDrag" @pointercancel="endDrag" @lostpointercapture="endDrag">
          <defs><marker :id="markerId" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" /></marker></defs>
          <g :transform="`translate(${pan.x} ${pan.y}) scale(${zoom})`">
            <path v-for="edge in graph.edges" :key="edge.id" class="route-graph-edge" :class="{ uncertain: edge.direction === 'unknown' }"
              :d="edgePath(edge, graph, positions)" :marker-end="edge.direction === 'unknown' ? undefined : `url(#${markerId})`"
              :marker-start="edge.direction === 'reversible' ? `url(#${markerId})` : undefined" />
            <g v-for="vertex in graph.vertices" :key="vertex.id" class="route-graph-vertex" :class="[vertex.kind, { selected: selected === vertex.id }]"
              :transform="`translate(${positions[vertex.id]?.x ?? 0} ${positions[vertex.id]?.y ?? 0})`"
              role="button" tabindex="0" :aria-label="`${vertex.label}，${vertex.subtitle}`"
              @pointerdown.stop="startDrag($event, vertex)" @pointerenter="selected = vertex.id" @focus="selected = vertex.id"
              @click="selected = vertex.id" @keydown="nudge($event, vertex)">
              <title>{{ vertex.label }} · {{ vertex.subtitle }}</title>
              <rect :x="-vertex.width / 2" :y="-vertex.height / 2" :width="vertex.width" :height="vertex.height" :rx="vertex.kind === 'step' ? 24 : 12" />
              <text text-anchor="middle" y="-5" class="route-graph-label">{{ short(vertex.label) }}</text>
              <text text-anchor="middle" y="17" class="route-graph-subtitle">{{ short(vertex.subtitle, vertex.kind === 'step' ? 16 : 23) }}</text>
            </g>
          </g>
        </svg>
        <aside class="route-node-detail" aria-label="节点详情" aria-live="polite">
          <template v-if="active?.node">
            <strong>{{ active.label }}</strong><small>{{ active.subtitle }} · {{ active.sourceId }}</small>
            <p>{{ active.node.description }}</p>
            <AssemblyNoteView v-if="active.node.assembly_note" :note="active.node.assembly_note" />
            <template v-if="active.node.indexed"><label>结构阶段分子占位</label><code>{{ active.node.molecule_index == null ? '无对应检测框，仅按原文指代' : `分子框 #${active.node.molecule_index}` }}</code><p>尚未交付分子回填结果。</p></template>
            <template v-else><label>{{ active.node.kind === 'generic' ? '通式骨架（含变量）' : '分子 SMILES' }}</label><code>{{ active.node.smiles ?? '没有结构记录' }}</code></template>
            <template v-if="active.node.esmiles"><label>扩展结构</label><code>{{ active.node.esmiles }}</code></template>
            <template v-if="active.node.groups?.length">
              <label>展开成员 · {{ active.node.groups.length }}</label>
              <div class="route-member-list"><button v-for="member in active.node.groups" :key="member.variant_id" type="button"
                :class="{ active: activeMemberId === member.variant_id }" @click="activeMemberId = member.variant_id">{{ member.reference }}</button></div>
              <template v-if="activeMember">
                <AssemblyNoteView v-if="activeMember.assembly_note" :note="activeMember.assembly_note" />
                <strong>成员 {{ activeMember.reference }}</strong><p>{{ memberSummary(activeMember) }}</p>
                <p v-if="Object.keys(activeMember.positions).length">位置：{{ Object.entries(activeMember.positions).map(([k,v]) => `${k}=${v}`).join('；') }}</p>
                <template v-if="activeMember.indexed"><label>成员骨架占位</label><code>{{ activeMember.scaffold.molecule_index == null ? '仅原文指代' : `分子框 #${activeMember.scaffold.molecule_index}` }}</code></template>
                <template v-else><label>完整 SMILES · {{ activeMember.assembly_status }}</label><code>{{ activeMember.complete_smiles ?? '未取得完整结构' }}</code></template>
                <p v-for="(diagnostic, index) in activeMember.assembly_diagnostics" :key="index">{{ diagnostic.code }}：{{ diagnostic.message }}</p>
              </template>
              <p v-else>选择成员查看取代基、位置与完整结构。</p>
            </template>
          </template>
          <template v-else-if="active?.step">
            <strong>{{ active.label }}</strong><small>{{ active.sourceId }} · {{ active.step.label ? '原图步骤编号' : '图中未标步骤编号' }}</small>
            <p>反应物：{{ active.step.reactants.map(id => graph.vertices.find(v => v.kind === 'molecule' && v.sourceId === id)?.label ?? id).join(' ＋ ') }}</p>
            <p>产物：{{ active.step.products.map(id => graph.vertices.find(v => v.kind === 'molecule' && v.sourceId === id)?.label ?? id).join(' ＋ ') }}</p>
            <p>方向：{{ active.step.direction === 'reversible' ? '可逆' : active.step.direction === 'unknown' ? '未知（虚线）' : '正向' }}</p>
            <p>关系：{{ ({ reaction: '反应', optimization: '结构优化', unspecified: '未明确分类' })[active.step.relation_kind] }}</p>
            <label>条件原文</label>
            <p v-for="(condition, index) in active.step.conditions" :key="index">{{ condition.label }} {{ condition.text }}</p>
            <p v-if="!active.step.conditions.length">{{ active.step.conditions_status === 'not_reported' ? '原图未报告条件。' : active.step.conditions_status === 'unreadable' ? '条件不可辨认。' : '结果中没有条件条目。' }}</p>
          </template>
          <p v-else>悬浮或聚焦节点查看解析内容。</p>
        </aside>
      </div>
    </section>
  </Teleport>
</template>
