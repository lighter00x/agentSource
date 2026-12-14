<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { getRouteArtifact, getRouteResult } from "@/api/client";
import { buildRouteGraph, buildIndexedRouteGraph, matchingRouteResult, routeGraphUrl, type RouteGraph as Graph } from "@/lib/routeGraph";
import type { RouteResultPage } from "@/types";
import RouteGraph from "./RouteGraph.vue";

const props = defineProps<{
  artifactId?: string;
  documentId?: string | null; layoutRef?: string | null; blockRef?: string; imageRef?: string | null; stale?: boolean;
}>();
const page = ref<RouteResultPage | null>(null);
const graph = ref<Graph | null>(null);
const notice = ref("");
const loading = ref(false);
const refresh = ref(0);
const display = computed(() => page.value?.result ?? page.value?.preview ?? null);
const progressLabel = computed(() => {
  const p = page.value?.progress;
  if (!p) return "";
  const phase = p.phase === "hydration" ? "分子回填" : "结构提取";
  const status = ({ running: "处理中", interrupted: "已中断", needs_review: "待复核", structure_completed: "结构完成", prepared: "已准备" } as Record<string, string>)[p.status] ?? p.status;
  return `${phase} · ${status} · ${p.structure_approved ? '结构已审查' : '结构尚未批准'}`;
});
const labels: Record<RouteResultPage["status"], string> = {
  ready: "", working: "已保存流程结构，以下为结构预览，分子以检测index占位。", invalid_structure: "工作结构尚不完整，暂不能绘制连接。", not_found: "尚无已保存的流程结构。保存后将自动读取。",
  not_ready: "解析结果尚未就绪。", stale: "解析来源或工作版本已更新，当前结果已过期。",
  structure_only: "已完成流程结构提取，等待分子回填完成后显示节点图。",
  needs_review: "最近一次解析仍需复核或未完整完成，暂不作为最终节点图展示。",
  unsupported: "该结果使用旧版交付格式，请更新解析产物后查看。",
};
watch(() => [props.artifactId, props.documentId, props.layoutRef, props.blockRef, props.imageRef, props.stale, refresh.value] as const,
  async ([artifactId, documentId, layoutRef, blockRef, imageRef, stale], _old, onCleanup) => {
    const controller = new AbortController();
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    onCleanup(() => { active = false; controller.abort(); clearTimeout(timer); });
    graph.value = null; page.value = null; notice.value = ""; loading.value = false;
    if (stale) { notice.value = "文档已更新，请重新打开后查看流程图。"; return; }
    if (!artifactId && (!documentId || !layoutRef || !blockRef || !imageRef)) { notice.value = "图像来源尚未就绪。"; return; }
    loading.value = true;
    try {
      if (artifactId) routeGraphUrl(artifactId);
      const result = artifactId ? await getRouteArtifact(artifactId, controller.signal)
        : await getRouteResult(documentId!, blockRef!, controller.signal);
      if (!active) return;
      if (artifactId ? result.artifact_id !== artifactId : !matchingRouteResult(result, documentId!, layoutRef!, blockRef!, imageRef!)) {
        notice.value = "结果与当前图像或版面版本不一致，请重新打开文档。"; return;
      }
      notice.value = result.status === "working" && !result.preview ? "解析已准备，尚未保存可绘制的节点和步骤。" : labels[result.status] ?? "未知解析状态。";
      page.value = result;
      if (result.status === "ready" || (result.status === "needs_review" && result.result?.schema_version === "2.1")) {
        if (result.status === "needs_review") notice.value = "VLM 知识推理结果待复核：以下为已保存的拼接结构，不代表独立化学审查通过。";
        if (!result.result || result.result.representation !== "inline_smiles" || !result.artifact_id) throw new Error("最终解析结果格式不完整。");
        graph.value = buildRouteGraph(result.result.route);
        page.value = result;
      } else if (result.status === "working" && result.preview) {
        if (artifactId) throw new Error("指定产物不能替换为工作草稿。");
        graph.value = buildIndexedRouteGraph(result.preview.route);
      }
      if (!artifactId && !["interrupted", "needs_review", "completed", "structure_completed"].includes(result.progress?.status ?? "") && ["not_found", "not_ready", "structure_only", "working", "needs_review", "invalid_structure"].includes(result.status)) {
        timer = setTimeout(() => { if (active) refresh.value++; }, 10000);
      }
    } catch (error) {
      if (active) notice.value = `流程结果读取失败：${error instanceof Error ? error.message : String(error)}`;
    } finally { if (active) loading.value = false; }
  }, { immediate: true });

function download(): void {
  if (!display.value || !page.value) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify({ source: page.value.source, progress: page.value.progress, ...display.value }, null, 2)], { type: "application/json" }));
  const anchor = document.createElement("a");
  anchor.href = url; anchor.download = page.value.preview ? "route-structure-preview.json" : "route-result.json"; anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
</script>

<template>
  <section class="route-visualization" aria-label="流程解析结果">
    <div class="route-result-heading"><strong>流程解析</strong><button type="button" :disabled="loading" @click="refresh++">{{ loading ? '读取中…' : '刷新结果' }}</button>
      <button v-if="display" type="button" @click="download">{{ page?.preview ? '下载结构 JSON' : '下载解析 JSON' }}</button>
      <RouterLink v-if="page?.artifact_id && !artifactId" :to="routeGraphUrl(page.artifact_id)">单独打开节点图</RouterLink>
    </div>
    <p v-if="loading || notice" class="route-result-notice" role="status">{{ loading ? '正在读取已保存的解析结果…' : notice }}</p>
    <p v-if="progressLabel" class="route-result-notice">{{ progressLabel }}</p>
    <template v-if="display && graph">
      <p class="route-result-notice">{{ page?.preview ? '结构预览（非最终交付）' : page?.status === 'needs_review' ? '推理结果（待复核）' : page?.historical ? '指定历史产物' : '已保存结果' }} · 工作版本 {{ display.file_version }}<template v-if="page?.created_at"> · {{ new Date(page.created_at).toLocaleString() }}</template></p>
      <RouteGraph :graph="graph" :result-key="`${page?.artifact_id ?? page?.preview?.file_id}:${display.file_sha256}`" />
      <p v-if="page?.result && !page.result.chemical_content_reviewed" class="route-result-notice">结构由解析与拼接结果展示，尚未经独立化学内容审查。</p>
    </template>
  </section>
</template>
