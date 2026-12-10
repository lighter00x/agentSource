<script setup lang="ts">
// 右栏 PDF 面板外壳：工具栏（关闭/版面|原稿/页码/缩放）+ 状态条（加载/错误/过期横幅）
// + 滚动容器（PdfPage 懒渲染）+ BlockPopup 挂载。
//
// pdf.js 命令式调用（loadPdf/getPage/fitWidth）集中在此与 PdfPage；
// store 只存 UI 状态（规划 §6.1 约定）。

import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { blocksByPage } from "@/lib/layout";
import { loadPdf } from "@/lib/pdf";
import type { PdfDocLike } from "@/lib/pdf";
import { useAppStore } from "@/stores/app";
import type { LayoutBlock } from "@/types";
import BlockPopup from "./BlockPopup.vue";
import PdfPage from "./PdfPage.vue";

const store = useAppStore();

const scrollEl = ref<HTMLElement | null>(null);
// shallowRef：PDFDocumentProxy 带 #private 字段，深度响应式 Proxy 会让
// getPage/render 抛 "Cannot read from private field"；shallow 只追踪引用替换。
const pdfDoc = shallowRef<PdfDocLike | null>(null);
const pageEls = ref<Array<HTMLElement | null>>([]);
const baseWidth = ref(600);
const baseHeight = ref(800);

// 当前 variant 对应文件（origin 可缺失：按钮禁用 + 提示）
const originAvailable = computed(() => (store.viewerManifest?.pdf?.origin ?? null) !== null);
const isMerged = computed(() => store.viewerVariant === "merged");

const blockMap = computed<Map<number, LayoutBlock[]>>(() =>
  store.viewerLayout ? blocksByPage(store.viewerLayout) : new Map(),
);

function pageLayoutSize(index: number): [number, number] | null {
  return store.viewerLayout?.find((p) => p.page_idx === index)?.page_size ?? null;
}

function pageBlocks(index: number) {
  return blockMap.value.get(index) ?? [];
}

// ---------------- PDF 实例加载（manifest/variant 变化；双 variant 缓存即时切换）

watch(
  [() => store.viewerManifest, () => store.viewerVariant, () => store.viewerDocId],
  async ([manifest, variant, docId]) => {
    if (!manifest || !docId) {
      pdfDoc.value = null;
      return;
    }
    // 使用干净原稿承载 layout 热区，避免 MinerU merged.pdf 内嵌旧编号与自绘编号冲突。
    const file = manifest.pdf.origin;
    if (!file) {
      pdfDoc.value = null;
      store.setViewerError("该文档没有原始 PDF 产物（_origin.pdf 缺失），无法显示干净页面");
      return;
    }
    store.setViewerError(null);
    try {
      const doc = await loadPdf(file.url, docId, variant);
      if (store.viewerDocId !== docId || store.viewerVariant !== variant) return; // 已切换，丢弃
      pdfDoc.value = doc;
      store.viewerNumPages = doc.numPages;
      if (doc.numPages > 0) {
        const p1 = await doc.getPage(1);
        const vp = p1.getViewport({ scale: 1 });
        baseWidth.value = vp.width;
        baseHeight.value = vp.height;
      }
      if (store.viewerZoom <= 0) fitWidth();
    } catch (e) {
      if (store.viewerDocId === docId) {
        pdfDoc.value = null;
        store.setViewerError(e instanceof Error ? e.message : "PDF 加载失败");
      }
    }
  },
  { immediate: true },
);

// ---------------- 缩放

function fitWidth(): void {
  const cw = (scrollEl.value?.clientWidth ?? 0) - 36; // 减滚动容器水平内边距
  if (cw > 0 && baseWidth.value > 0) {
    store.setZoom(cw / baseWidth.value);
  }
}

function zoomBy(factor: number): void {
  if (store.viewerZoom > 0) store.setZoom(store.viewerZoom * factor);
}

function setPageEl(el: unknown, index: number): void {
  const root = el && typeof el === "object" && "$el" in el ? (el as { $el: unknown }).$el : el;
  pageEls.value[index] = root instanceof HTMLElement ? root : null;
}

const zoomPercent = computed(() => `${Math.round((store.viewerZoom || 0) * 100)}%`);

// ---------------- 页码（程序滚动 / 用户滚动双向同步）

let suppressScrollSync = false;

function onPageInput(e: Event): void {
  const v = parseInt((e.target as HTMLInputElement).value, 10);
  if (Number.isFinite(v)) store.goToPage(v);
}

watch(
  () => [store.viewerPageNum, store.viewerNumPages] as const,
  async ([n]) => {
    await nextTick();
    if (n < 1 || n > pageEls.value.length) return;
    suppressScrollSync = true;
    pageEls.value[n - 1]?.scrollIntoView({ block: "start" });
    void nextTick(() => nextTick(() => (suppressScrollSync = false)));
  },
  { flush: "post" },
);

function onScroll(): void {
  if (suppressScrollSync) return;
  const el = scrollEl.value;
  if (!el) return;
  const top = el.scrollTop + 80;
  for (let i = 0; i < pageEls.value.length; i++) {
    const p = pageEls.value[i];
    if (p && p.offsetTop + p.offsetHeight >= top) {
      if (i + 1 !== store.viewerPageNum) store.viewerPageNum = i + 1;
      return;
    }
  }
}

// ---------------- Esc（先关弹窗，再关面板）与错误重试

function onKeydown(e: KeyboardEvent): void {
  if (e.key !== "Escape") return;
  if (store.selectedBlock) store.closePopup();
  else if (store.viewerOpen) store.closeViewer();
}

onMounted(() => window.addEventListener("keydown", onKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onKeydown));

async function retry(): Promise<void> {
  // 清态重拉（closeViewer 顺带释放 pdf 实例；blob HTTP 缓存在，重开不慢）
  store.closeViewer();
  await store.openViewer();
}

const docTitle = computed(() => store.viewerManifest ? `第 ${store.viewerPageNum}/${store.viewerNumPages || "?"} 页` : "");
</script>

<template>
  <aside class="pdf-panel">
    <div class="pdf-toolbar">
      <button class="pdf-tool" title="关闭面板 (Esc)" @click="store.closeViewer()">✕</button>
      <span class="pdf-title">文档查看器</span>
      <div class="pdf-variant">
        <button :class="{ active: isMerged }" :disabled="!store.viewerManifest" @click="store.setViewerVariant('merged')">版面</button>
        <button
          :class="{ active: !isMerged }"
          :disabled="!store.viewerManifest || !originAvailable"
          :title="originAvailable ? '原始上传件对照' : '该文档没有原始 PDF 产物'"
          @click="store.setViewerVariant('origin')"
        >
          原稿
        </button>
      </div>
      <span class="pdf-grow"></span>
      <div class="pdf-pages">
        <button :disabled="store.viewerPageNum <= 1" title="上一页" @click="store.goToPage(store.viewerPageNum - 1)">‹</button>
        <input
          class="page-input"
          type="number"
          min="1"
          :max="store.viewerNumPages || 1"
          :value="store.viewerPageNum"
          :disabled="!pdfDoc"
          @change="onPageInput"
        />
        <span class="page-total">/ {{ store.viewerNumPages || "?" }}</span>
        <button :disabled="store.viewerPageNum >= store.viewerNumPages" title="下一页" @click="store.goToPage(store.viewerPageNum + 1)">›</button>
      </div>
      <div class="pdf-zoom">
        <button title="缩小" :disabled="store.viewerZoom <= 0.4" @click="zoomBy(0.85)">−</button>
        <span class="zoom-label">{{ zoomPercent }}</span>
        <button title="放大" :disabled="store.viewerZoom >= 3" @click="zoomBy(1.18)">＋</button>
        <button title="适宽" @click="fitWidth">⤢</button>
      </div>
    </div>

    <!-- 状态条 -->
    <div v-if="store.viewerLoading" class="pdf-state loading">正在加载文档（清单 + 版面数据）…</div>
    <div v-else-if="store.viewerError" class="pdf-state error">
      <span>{{ store.viewerError }}</span>
      <div class="pdf-state-actions">
        <button @click="retry()">重试</button>
        <button v-if="store.viewerVariant === 'origin'" @click="store.setViewerVariant('merged')">返回版面</button>
      </div>
    </div>
    <div v-else-if="store.viewerStale" class="pdf-state stale">重新解析中，内容可能过期；重新打开查看器获取新结果</div>
    <div v-if="!store.viewerError" class="pdf-page-info">{{ docTitle }} · 可按页码和区域号提问；点击图表查看分子框号</div>

    <!-- 页面滚动容器：点击文本块弹窗、右键图表块加上下文（热区层仅版面视图） -->
    <div v-if="!store.viewerError" ref="scrollEl" class="pdf-scroll" @scroll.passive="onScroll">
      <div class="pdf-pages-wrap">
        <PdfPage
          v-for="i in store.viewerNumPages"
          :key="`${store.viewerDocId}-${store.viewerVariant}-${i}`"
          :ref="(el) => setPageEl(el, i - 1)"
          :doc="pdfDoc"
          :index="i - 1"
          :layout-size="pageLayoutSize(i - 1)"
          :blocks="pageBlocks(i - 1)"
          :zoom="store.viewerZoom"
          :show-zones="isMerged"
          :root="scrollEl"
          :base-width="baseWidth"
          :base-height="baseHeight"
        />
      </div>
    </div>

    <BlockPopup :doc="pdfDoc" />
  </aside>
</template>
