<script setup lang="ts">
import { ref, watch } from "vue";
import { getSarTablePreview } from "@/api/client";
import { renderSarTableMarkdown } from "@/lib/sarTableMarkdown";

const props = defineProps<{
  documentId: string;
  classificationId: string;
  jobId: string;
  blockRef: string;
}>();
const open = ref(false);
const html = ref("");
const notice = ref("");

watch(
  () => [open.value, props.documentId, props.classificationId, props.jobId, props.blockRef] as const,
  async ([expanded, documentId, classificationId, jobId, blockRef], _old, onCleanup) => {
    html.value = "";
    notice.value = "";
    if (!expanded) return;
    const controller = new AbortController();
    onCleanup(() => controller.abort());
    notice.value = "正在读取已保存的解析结果…";
    try {
      const result = await getSarTablePreview(documentId, classificationId, {
        job_id: jobId,
        block_ref: blockRef,
      }, controller.signal);
      if (controller.signal.aborted) return;
      html.value = result ? renderSarTableMarkdown(result.markdown) : "";
      notice.value = result ? "" : "当前构效表暂无已保存的解析结果。";
    } catch (error) {
      if (controller.signal.aborted) return;
      notice.value = `解析结果读取失败：${error instanceof Error ? error.message : String(error)}`;
    }
  },
);

function onToggle(event: Event): void {
  open.value = (event.currentTarget as HTMLDetailsElement).open;
}
</script>

<template>
  <details class="classification-evidence sar-table-preview" @toggle="onToggle">
    <summary>解析结果</summary>
    <p v-if="notice" class="classification-notice" role="status">{{ notice }}</p>
    <template v-else-if="html">
      <p class="classification-notice">服务初步解析 · 待复核</p>
      <div class="markdown-content" v-html="html"></div>
    </template>
  </details>
</template>
