<script setup lang="ts">
// 任务文档状态卡 + 查看器入口。「打开文档」仅 parsed 可用（后端 409 兜底）。
// 分子层：molecular_status 徽标（workspace 摘要快照）+ parsed 且 none/failed 时的重跑入口。

import { computed } from "vue";

import { useAppStore } from "@/stores/app";
import type { Workspace } from "@/types";

const props = defineProps<{ workspace: Workspace }>();
const store = useAppStore();

const statusText: Record<string, string> = {
  uploaded: "待解析",
  parsing: "解析中…",
  parsed: "已解析",
  failed: "解析失败",
};

function statusClass(status: string | undefined): string {
  return status ?? "uploaded";
}

const parsed = computed(() => props.workspace.document?.status === "parsed");
const viewerBusy = computed(() => store.viewerLoading && store.viewerDocId === props.workspace.document_id);

// ---------------- 分子流水线（workspace.document.molecular_status 快照）

const molStatusText: Record<string, string> = {
  none: "分子未识别",
  running: "分子识别中…",
  done: "分子已识别",
  failed: "分子识别失败",
};

const molStatus = computed(() => props.workspace.document?.molecular_status ?? null);

/** 重跑入口：parsed 且分子未跑/失败时显示（running 中后端 409 兜底，按钮隐藏防误触）。 */
const canRerun = computed(() => parsed.value && (molStatus.value === "none" || molStatus.value === "failed"));

async function onRerun(): Promise<void> {
  const docId = props.workspace.document_id;
  try {
    await store.rerunMolecules(docId);
  } catch (err) {
    alert(err instanceof Error ? err.message : "重跑失败");
  }
}
</script>

<template>
  <div class="doc-card">
    <span class="name">▤ {{ props.workspace.document?.filename ?? props.workspace.title }}</span>
    <span v-if="props.workspace.document" class="doc-status" :class="statusClass(props.workspace.document.status)">
      {{ statusText[props.workspace.document.status] ?? props.workspace.document.status }}
    </span>
    <span
      v-if="parsed && molStatus && molStatus !== 'none'"
      class="doc-mol-status"
      :class="molStatus"
      :title="props.workspace.document?.molecular_error ?? ''"
    >
      {{ molStatusText[molStatus] ?? molStatus }}
    </span>
    <span v-if="props.workspace.document?.status === 'failed'" class="doc-error">
      {{ props.workspace.document?.parse_error ?? props.workspace.document?.index_error ?? "解析失败" }}
    </span>
    <button
      class="doc-open"
      :disabled="!parsed || viewerBusy"
      :title="parsed ? '打开 PDF 查看器（版面块点击提取 OCR 文本、右键图表块加入会话上下文）' : '解析完成后可打开'"
      @click="store.openViewer()"
    >
      {{ viewerBusy ? "打开中…" : "打开文档" }}
    </button>
    <button
      v-if="canRerun"
      class="doc-mol-rerun"
      :disabled="store.molecularRerunning"
      title="重新运行分子流水线（检测→裁剪→识别），完成后分子框叠加在查看器图表上"
      @click="onRerun"
    >
      {{ store.molecularRerunning ? "分子识别中…" : "重跑分子识别" }}
    </button>
  </div>
</template>
