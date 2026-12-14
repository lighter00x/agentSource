<script setup lang="ts">
// 块详情浮层（挂在 PdfViewerPanel）：类型徽标 + OCR 文本 markdown 渲染 / 图表块图片，
// 复制按钮（原始 text，LaTeX 原文）+ 图表块「添加到会话上下文」可见入口。
// 图表块图片上叠分子层（MoleculeOverlay 红框+编号，点击 MoleculeDetail 展示识别结果；
// molecular_status 非 done 时显示状态条，叠加层不渲染）。
// Esc / 点击遮罩关闭（Esc 分发在 PdfViewerPanel：先关弹窗，再关面板；分子卡先于弹窗关闭）。

import { computed, onBeforeUnmount, ref, watch } from "vue";
import { blockSubTexts, figureImagePath, isFigureBlock, isTextBlock } from "@/lib/layout";
import { md } from "@/lib/markdown";
import { useAppStore } from "@/stores/app";
import type { LayoutBlock, MoleculeInfo } from "@/types";
import type { PdfDocLike } from "@/lib/pdf";
import { findMergedTextSource, regionText } from "@/lib/mergedText";
import FigureClassification from "./FigureClassification.vue";
import RouteVisualization from "./RouteVisualization.vue";
import MoleculeDetail from "./MoleculeDetail.vue";
import MoleculeOverlay from "./MoleculeOverlay.vue";

const props = defineProps<{ doc: PdfDocLike | null }>();
const store = useAppStore();

const sel = computed(() => store.selectedBlock);
const block = computed(() => sel.value?.block ?? null);
const isFigure = computed(() => (block.value ? isFigureBlock(block.value) : false));
const isText = computed(() => (block.value ? block.value.type === "text" || isTextBlock(block.value) : false));

const typeLabel: Record<string, string> = {
  title: "标题",
  text: "正文",
  list: "列表",
  image_body: "图像",
  table_body: "表格",
};

function label(t: string): string {
  return typeLabel[t] ?? t;
}

// 只为没有自身文本的正文块按需查找；保留点击区域本身的身份，不修改 layout。
const textSource = ref<LayoutBlock | null>(null);
const textNotice = ref("");
const resolvingText = ref(false);
const displayText = computed(() => block.value?.text?.trim() ? block.value.text : textSource.value?.text ?? "");
watch([block, () => props.doc, () => store.viewerLayout], async ([target, doc, pages], _old, onCleanup) => {
  let stale = false;
  onCleanup(() => { stale = true; });
  textSource.value = null;
  textNotice.value = "";
  resolvingText.value = false;
  if (!target || target.type !== "text" || target.text?.trim()) return;
  const layoutPage = pages?.find((p) => p.page_idx === target.page_idx);
  if (!doc || !layoutPage || !pages) {
    textNotice.value = "该区域没有独立文本，原稿未就绪，暂时无法确认合并文本来源。";
    return;
  }
  resolvingText.value = true;
  try {
    const pdfPage = await doc.getPage(target.page_idx + 1);
    const content = await pdfPage.getTextContent();
    if (stale) return;
    const items = content.items.filter((item): item is import("@/lib/mergedText").PdfTextItem => "str" in item);
    const physical = regionText(items, pdfPage.getViewport({ scale: 1 }), layoutPage.page_size, target.bbox);
    textSource.value = findMergedTextSource(target, pages, physical);
    textNotice.value = textSource.value
      ? `该区域属于合并段落，以下展示完整文本。文本起始于第 ${textSource.value.page_idx + 1} 页 · 区域 ${textSource.value.block_index}。`
      : "该区域没有独立文本，未能可靠确认对应的合并段落。";
  } catch (error) {
    if (!stale) textNotice.value = `合并文本读取失败：${error instanceof Error ? error.message : String(error)}`;
  } finally {
    if (!stale) resolvingText.value = false;
  }
}, { immediate: true });

/** 文本块 markdown 渲染（html:false 杜绝注入；LaTeX 片段无 $ 定界符，原样显示）。 */
const renderedHtml = computed(() => {
  if (!block.value || !isText.value) return "";
  try {
    return md.render(displayText.value);
  } catch {
    return "";
  }
});

/** 图表块图片：merged_img_path 优先，无则回退 img_path；经清单 assets 解析 blob URL。 */
const figureUrl = computed<string | null>(() => {
  const b = block.value;
  if (!b || !isFigure.value) return null;
  const path = figureImagePath(b);
  if (!path) return null;
  return store.viewerManifest?.assets[path]?.url ?? null;
});

// ---------------- 分子层（数据与弹窗图同源：img_path 反查 moleculesByImgPath）

/** 该图表块的分子数据（无 → 叠加层不渲染）。 */
const figureMolecules = computed(() => {
  const b = block.value;
  if (!b || !isFigure.value) return null;
  const path = figureImagePath(b);
  if (!path) return null;
  const figure = store.moleculesByImgPath.get(path);
  return figure?.blob_ref === store.viewerManifest?.assets[path]?.blob_ref ? figure : null;
});

/** 分子状态条文本：非 done 时显示（叠加层不渲染；不阻断既有图片/caption 展示）。 */
const moleculesNotice = computed<string | null>(() => {
  if (!isFigure.value) return null;
  switch (store.moleculesStatus) {
    case "idle":
      return "分子数据加载中…";
    case "loading":
      return "分子数据加载中…";
    case "running": {
      const p = store.moleculesData?.progress;
      return p ? `分子识别中 (${p.figures_done}/${p.figures_total})` : "分子识别中…";
    }
    case "failed":
      return `分子识别失败：${store.moleculesError ?? "未知原因"}`;
    case "none":
      return "分子识别未配置（YOLO / MolParser 服务未启用）";
    case "error":
      return `分子数据加载失败：${store.moleculesError ?? "网络错误"}`;
    default:
      return null; // done：正常渲染叠加层，无状态条
  }
});

const selectedMolecule = ref<MoleculeInfo | null>(null);

function onSelectMolecule(m: MoleculeInfo): void {
  selectedMolecule.value = m;
}

function closeMoleculeDetail(): void {
  selectedMolecule.value = null;
}

const subTexts = computed(() => block.value ? blockSubTexts(block.value) : []);

// ---------------- 复制反馈（2s）
const copied = ref(false);
let copiedTimer: ReturnType<typeof setTimeout> | undefined;
watch(block, () => { copied.value = false; clearTimeout(copiedTimer); });

async function onCopy(): Promise<void> {
  let ok = false;
  if (isText.value) {
    try {
      if (displayText.value) { await navigator.clipboard.writeText(displayText.value); ok = true; }
    } catch { ok = false; }
  } else ok = await store.copySelectedBlock();
  if (ok) {
    copied.value = true;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => (copied.value = false), 2000);
  } else {
    alert("复制失败（浏览器剪贴板不可用或该块没有可复制文本）");
  }
}

onBeforeUnmount(() => clearTimeout(copiedTimer));

function onAddContext(): void {
  const s = sel.value;
  if (!s) return;
  const err = isText.value
    ? store.addTextContextPick(s.block, s.page, displayText.value, textSource.value ?? s.block)
    : store.addContextPick(s.block, s.page);
  if (err) alert(err); // 解析失败/超限：显式提示，不静默
}
</script>

<template>
  <div v-if="sel && block" class="block-popup-mask" @click.self="store.closePopup()">
    <div class="block-popup" role="dialog" aria-label="版面块详情">
      <div class="popup-head">
        <span class="popup-badge" :class="{ figure: isFigure }">{{ label(block.type) }}</span>
        <span class="popup-page">第 {{ sel.page + 1 }} 页 · 区域 {{ block.block_index }}</span>
        <span v-if="isFigure && moleculesNotice" class="popup-mol-notice" :class="store.moleculesStatus">{{ moleculesNotice }}</span>
        <span class="popup-grow"></span>
        <button class="popup-close" title="关闭 (Esc)" @click="store.closePopup()">×</button>
      </div>

      <div class="popup-body">
        <p class="region-question-hint">将所选内容加入会话上下文，即可围绕相关内容提问或继续讨论。</p>
        <!-- 文本类块：OCR 文本 markdown 渲染 -->
        <template v-if="isText">
          <p v-if="resolvingText" class="region-question-hint">正在查找合并文本…</p>
          <p v-else-if="textNotice" class="region-question-hint">{{ textNotice }}</p>
          <div class="popup-md" v-html="renderedHtml"></div>
        </template>

        <!-- 图像/表格块：图片 + 分子叠加层 + caption/footnote（无结构化表格文本——如实显示图片） -->
        <template v-else-if="isFigure">
          <FigureClassification
            :document-id="store.viewerDocId"
            :layout-ref="store.viewerManifest?.layout_json?.blob_ref ?? null"
            :block-ref="`blk:${sel.page}:${block.block_index}`"
            :image-ref="store.viewerManifest?.assets[figureImagePath(block) ?? '']?.blob_ref ?? null"
            :stale="store.viewerStale"
          />
          <RouteVisualization
            :document-id="store.viewerDocId"
            :layout-ref="store.viewerManifest?.layout_json?.blob_ref ?? null"
            :block-ref="`blk:${sel.page}:${block.block_index}`"
            :image-ref="store.viewerManifest?.assets[figureImagePath(block) ?? '']?.blob_ref ?? null"
            :stale="store.viewerStale"
          />
          <div v-if="figureUrl" class="mol-figure-wrap">
            <img class="popup-img" :src="figureUrl" :alt="block.caption_text ?? block.type" />
            <MoleculeOverlay v-if="figureMolecules" :figure="figureMolecules" @select="onSelectMolecule" />
            <MoleculeDetail
              v-if="selectedMolecule"
              :molecule="selectedMolecule"
             
              @close="closeMoleculeDetail"
            />
          </div>
          <div v-else class="popup-img-missing">图片缺失（解析产物中没有对应文件）</div>
          <p v-if="block.caption_text" class="popup-caption">{{ block.caption_text }}</p>
          <p v-if="block.footnote_text" class="popup-footnote">{{ block.footnote_text }}</p>
          <div v-if="subTexts.length" class="popup-subs">
            <p v-for="(s, i) in subTexts" :key="i" :class="s.type.includes('footnote') ? 'popup-footnote' : 'popup-caption'">
              {{ s.text }}
            </p>
          </div>
        </template>

        <div v-else class="popup-img-missing">该块没有可展示的文本或图片</div>
      </div>

      <div class="popup-actions">
        <button class="popup-btn" :disabled="(isText && !displayText) || (isFigure && !block.caption_text && !block.footnote_text)" @click="onCopy">
          {{ copied ? "已复制" : "复制文本" }}
        </button>
        <button v-if="isFigure || isText" class="popup-btn primary"
          :disabled="isText ? resolvingText || !displayText || store.textContextPicks.length >= 16 : store.contextPickTotal >= 16" @click="onAddContext">
          {{ (isText ? store.textContextPicks.length : store.contextPickTotal) >= 16 ? "已达上限（16）" : "添加到会话上下文" }}
        </button>
      </div>
    </div>
  </div>
</template>
