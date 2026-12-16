<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ApiError, getFigureClassification, inspectFigureClassification } from "@/api/client";
import { classificationLabel, currentClassificationDetail, matchingClassification } from "@/lib/figureClassification";
import type { FigureClassificationDetail } from "@/types";
import RouteVisualization from "./RouteVisualization.vue";
import SarTablePreview from "./SarTablePreview.vue";

const props = defineProps<{
  documentId: string | null;
  layoutRef: string | null;
  blockRef: string;
  imageRef: string | null;
  stale: boolean;
}>();
const result = ref<FigureClassificationDetail | null>(null);
const categoryId = ref<number | null>(null);
const notice = ref("");
const loading = ref(false);
const refresh = ref(0);
const label = computed(() => classificationLabel(result.value?.output.primary_category ?? null));
const currentSource = computed(() => {
  const detail = result.value;
  if (props.stale || !detail || detail.output.decision !== "classified") return null;
  return detail.current_sources.find((source) => source.block_ref === props.blockRef
    && source.layout_blob_ref === props.layoutRef && source.source_image_blob_ref === props.imageRef) ?? null;
});
const sarSource = computed(() => !result.value?.review_required
  && result.value?.output.primary_category === "SAR_Table" ? currentSource.value : null);
const isRoute = computed(() => {
  const category = result.value?.output.primary_category;
  return currentSource.value !== null
    && (category === "Synthetic_Scheme_Single" || category === "Synthetic_Scheme_Multi");
});
const reviewLabels: Record<string, string> = {
  uncertain: "类型尚不确定", mixed_content: "包含混合内容", image_quality: "图像清晰度有限",
  low_confidence: "模型自评置信度较低", ambiguities: "存在判定歧义",
};

watch(() => [props.documentId, props.layoutRef, props.blockRef, props.imageRef, props.stale, refresh.value] as const,
  async ([documentId, layoutRef, blockRef, imageRef, stale], _old, onCleanup) => {
    const controller = new AbortController();
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    onCleanup(() => { active = false; controller.abort(); clearTimeout(timer); });
    result.value = null;
    categoryId.value = null;
    notice.value = "";
    loading.value = false;
    if (stale) { notice.value = "文档内容已更新，请重新打开文档后查看分类。"; return; }
    if (!documentId || !layoutRef || !imageRef) { notice.value = "图像来源未就绪，暂时无法读取分类。"; return; }
    loading.value = true;
    try {
      const page = await getFigureClassification(documentId, blockRef, controller.signal);
      if (!active) return;
      if (page.no_full_job) { notice.value = "当前图像尚无当前版本的分类结果。"; return; }
      if (page.layout_blob_ref !== layoutRef) { notice.value = "分类与当前文档版本不一致，请重新打开文档。"; return; }
      const item = matchingClassification(page, layoutRef, blockRef, imageRef);
      if (!item) { notice.value = "当前图像尚无匹配的分类记录。"; return; }
      if (item.status === "pending" || item.status === "running") {
        notice.value = item.status === "pending" ? "图像分类等待处理中…" : "图像分类处理中…";
        timer = setTimeout(() => { if (active) refresh.value++; }, 5000);
        return;
      }
      if (item.status !== "succeeded" || !item.classification_id) {
        notice.value = item.status === "failed" ? `图像分类失败：${item.error ?? "未知原因"}`
          : item.status === "cancelled" ? "图像分类已取消。" : "该图像分类已过期。";
        return;
      }
      const detail = await inspectFigureClassification(documentId, item.classification_id, page.job_id!, blockRef, controller.signal);
      if (!active) return;
      if (!currentClassificationDetail(detail, page, item, layoutRef, blockRef, imageRef)) {
        notice.value = "分类结果已更新或过期，请刷新分类。";
        return;
      }
      result.value = detail;
      categoryId.value = item.category_id;
    } catch (error) {
      if (!active) return;
      notice.value = error instanceof ApiError && error.code === "SOURCE_STALE"
        ? "分类来源已过期，请重新打开文档后查看。"
        : `分类读取失败：${error instanceof Error ? error.message : String(error)}`;
    } finally {
      if (active) loading.value = false;
    }
  }, { immediate: true });
</script>

<template>
  <section class="figure-classification" aria-label="图像类型" aria-live="polite">
    <div class="classification-heading">
      <span class="classification-title">图像类型</span>
      <template v-if="result">
        <strong class="classification-category">{{ label }}<span v-if="categoryId !== null">（{{ categoryId }}）</span></strong>
        <span v-if="result.review_required" class="classification-review">需复核</span>
      </template>
      <button class="classification-refresh" :disabled="loading" @click="refresh++">{{ loading ? "读取中…" : "刷新分类" }}</button>
    </div>
    <p v-if="loading" class="classification-notice">正在读取已保存的分类…</p>
    <p v-else-if="notice" class="classification-notice">{{ notice }}</p>
    <template v-else-if="result">
      <p v-if="result.review_required" class="classification-warning">
        {{ result.review_reasons.map((reason) => reviewLabels[reason] ?? reason).join("；") }}
      </p>
      <details class="classification-evidence">
        <summary>查看分类依据</summary>
        <p v-if="result.output.secondary_categories.length">其他内容：{{ result.output.secondary_categories.map(classificationLabel).join("、") }}</p>
        <p class="classification-notice">模型自评置信度 {{ Math.round(result.output.confidence * 100) }}% · 仅供检查参考</p>
        <p class="classification-evidence-label">图像依据</p>
        <ul><li v-for="(text, index) in result.output.visual_evidence" :key="index">{{ text }}</li></ul>
        <template v-if="result.output.caption_evidence.length">
          <p class="classification-evidence-label">图注依据</p>
          <ul><li v-for="(text, index) in result.output.caption_evidence" :key="index">{{ text }}</li></ul>
        </template>
        <template v-if="result.output.ambiguities.length">
          <p class="classification-evidence-label">判定歧义</p>
          <ul><li v-for="(text, index) in result.output.ambiguities" :key="index">{{ text }}</li></ul>
        </template>
      </details>
      <SarTablePreview
        v-if="sarSource && documentId"
        :key="`${documentId}:${sarSource.job_id}:${sarSource.block_ref}:${result.classification_id}`"
        :document-id="documentId"
        :classification-id="result.classification_id"
        :job-id="sarSource.job_id"
        :block-ref="sarSource.block_ref"
      />
    </template>
  </section>
  <RouteVisualization
    v-if="isRoute"
    :document-id="documentId"
    :layout-ref="layoutRef"
    :block-ref="blockRef"
    :image-ref="imageRef"
    :stale="stale"
  />
</template>
