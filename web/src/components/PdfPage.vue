<script setup lang="ts">
// 单页：pdf.js canvas 懒渲染（IntersectionObserver 可视 ±1 屏）+ 版面热区层。
//
// 坐标系：layout.json bbox 与 merged.pdf MediaBox 对应（左上原点，经页面尺寸比例校验），
// 热区 = bbox × 当前 zoom（纯 CSS 换算，缩放/翻页不重建 DOM）。
// 热区层只在「版面」视图生效；块间空白 pointer-events:none 透传滚动。

import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { PdfDocLike, RenderTaskLike } from "@/lib/pdf";
import { isFigureBlock } from "@/lib/layout";
import { useAppStore } from "@/stores/app";
import type { LayoutBlock } from "@/types";
import BlockContextMenu from "./BlockContextMenu.vue";

const props = defineProps<{
  doc: PdfDocLike | null;
  index: number; // 0-based
  blocks: LayoutBlock[];
  layoutSize: [number, number] | null;
  zoom: number;
  showZones: boolean;
  root: HTMLElement | null;
  baseWidth: number;
  baseHeight: number;
}>();

const store = useAppStore();
const pageEl = ref<HTMLElement | null>(null);
const canvasEl = ref<HTMLCanvasElement | null>(null);
const visible = ref(false);
const rendered = ref(false);

// 占位尺寸：第 1 页基准 × zoom（渲染后 canvas CSS 尺寸即此值；个别页尺寸不同时以占位近似）
const pageWidth = ref<number | null>(null);
const pageHeight = ref<number | null>(null);
const actualWidth = computed(() => pageWidth.value ?? props.baseWidth);
const actualHeight = computed(() => pageHeight.value ?? props.baseHeight);
const boxW = computed(() => (props.zoom || 1) * actualWidth.value);
const boxH = computed(() => (props.zoom || 1) * actualHeight.value);
const layoutAligned = computed(() => {
  if (props.blocks.length === 0) return true;
  const size = props.layoutSize;
  return !!size && size.every((v) => Number.isFinite(v) && v > 0) &&
    Math.abs((actualWidth.value / actualHeight.value) / (size[0] / size[1]) - 1) <= 0.01;
});

// ---------------- 懒渲染

let observer: IntersectionObserver | null = null;
let renderSeq = 0;
let renderTask: RenderTaskLike | null = null;

onMounted(() => {
  observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        visible.value = entry.isIntersecting;
      }
    },
    // ±120% 视口：滚动方向预渲染
    { root: props.root, rootMargin: "120% 0px" },
  );
  if (pageEl.value) observer.observe(pageEl.value);
  void render();
});

onBeforeUnmount(() => {
  observer?.disconnect();
  renderTask?.cancel();
});

watch([() => props.doc, () => props.zoom, visible], () => void render());

async function render(): Promise<void> {
  const doc = props.doc;
  if (!doc || !visible.value || props.zoom <= 0) {
    releaseCanvas();
    return;
  }
  const seq = ++renderSeq;
  let page: import("@/lib/pdf").PdfPageLike;
  try {
    page = await doc.getPage(props.index + 1);
  } catch (e) {
    console.error("[PdfPage] getPage failed", props.index, e);
    return;
  }
  if (seq !== renderSeq) return; // 竞态：期间 doc/zoom 已变
  // pdf.js 要求同 canvas 任务串行：先 cancel 旧任务并等待其结束
  if (renderTask) {
    try {
      renderTask.cancel();
      await renderTask.promise;
    } catch {
      /* 已取消 */
    }
    renderTask = null;
  }
  if (seq !== renderSeq) return;
  const canvas = canvasEl.value;
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    console.error("[PdfPage] no 2d context", props.index);
    return;
  }
  const dpr = window.devicePixelRatio || 1;
  const natural = page.getViewport({ scale: 1 });
  pageWidth.value = natural.width;
  pageHeight.value = natural.height;
  const vp = page.getViewport({ scale: props.zoom });
  canvas.width = Math.floor(vp.width * dpr);
  canvas.height = Math.floor(vp.height * dpr);
  canvas.style.width = `${vp.width}px`;
  canvas.style.height = `${vp.height}px`;
  renderTask = page.render({ canvasContext: ctx, viewport: page.getViewport({ scale: props.zoom * dpr }) });
  try {
    await renderTask.promise;
    if (seq === renderSeq) rendered.value = true;
  } catch (e) {
    // 渲染失败必须可见（此前静默吞错掩盖了响应式 Proxy 破坏私有字段的真实原因）
    console.error("[PdfPage] render task failed", props.index, e);
  }
}

function releaseCanvas(): void {
  renderSeq++;
  if (renderTask) {
    renderTask?.cancel();
    renderTask = null;
  }
  const canvas = canvasEl.value;
  if (canvas) {
    canvas.width = 0;
    canvas.height = 0;
  }
  rendered.value = false;
}

// ---------------- 热区层与右键菜单

const menu = ref<{ x: number; y: number; block: LayoutBlock } | null>(null);
const menuEl = ref<InstanceType<typeof BlockContextMenu> | null>(null);

function zoneStyle(b: LayoutBlock): Record<string, string> {
  const [x0, y0, x1, y1] = b.bbox;
  const z = props.zoom || 1;
  const sx = actualWidth.value / (props.layoutSize?.[0] || actualWidth.value) * z;
  const sy = actualHeight.value / (props.layoutSize?.[1] || actualHeight.value) * z;
  return {
    left: `${x0 * sx}px`,
    top: `${y0 * sy}px`,
    width: `${(x1 - x0) * sx}px`,
    height: `${(y1 - y0) * sy}px`,
  };
}

function onBlockClick(b: LayoutBlock): void {
  store.selectBlock(b, props.index);
}

function onBlockContextMenu(e: MouseEvent, b: LayoutBlock): void {
  if (!isFigureBlock(b)) return; // 文本块右键不弹（浏览器默认菜单保留）
  e.preventDefault();
  const rect = pageEl.value?.getBoundingClientRect();
  const pageW = rect?.width ?? 0;
  const x = e.clientX - (rect?.left ?? 0);
  menu.value = {
    // 右缘 clamp：菜单宽约 180px，避免被滚动容器裁剪
    x: Math.min(x, Math.max(0, pageW - 186)),
    y: e.clientY - (rect?.top ?? 0),
    block: b,
  };
}

function onMenuAdd(): void {
  if (!menu.value) return;
  const err = store.addContextPick(menu.value.block, props.index);
  if (err) alert(err); // 解析失败/超限：显式提示，不静默
  menu.value = null;
}

function closeMenu(e: PointerEvent): void {
  if (!menu.value) return;
  const el = menuEl.value?.$el as HTMLElement | undefined; // 单根组件：$el 即菜单 DOM
  if (el && el.contains(e.target as Node)) return;
  menu.value = null;
}

onMounted(() => document.addEventListener("pointerdown", closeMenu));
onBeforeUnmount(() => document.removeEventListener("pointerdown", closeMenu));
</script>

<template>
  <div
    ref="pageEl"
    class="pdf-page"
    :style="{ width: `${boxW}px`, height: `${boxH}px` }"
    :data-page="index + 1"
  >
    <canvas v-show="rendered" ref="canvasEl"></canvas>
    <div v-if="!rendered" class="page-skeleton">{{ index + 1 }}</div>
    <div v-if="showZones && !layoutAligned" class="pdf-region-error">版面与页面尺寸不匹配，无法定位区域</div>
    <div v-if="showZones && layoutAligned" class="block-overlay">
      <div
        v-for="(b, i) in blocks"
        :key="i"
        class="block-zone"
        :class="[b.type, { figure: isFigureBlock(b), focused: store.focusedBlockRef === `blk:${index}:${b.block_index}` }]"
        :style="zoneStyle(b)"
        :title="isFigureBlock(b) ? `${b.type} · 第 ${index + 1} 页 · 区域 ${b.block_index} · 右键可添加到会话上下文` : `${b.type} · 第 ${index + 1} 页 · 区域 ${b.block_index}`"
        @click="onBlockClick(b)"
        @contextmenu="onBlockContextMenu($event, b)"
      >
        <!-- 页内合并块编号（0-based，与引用 blk:{page}:{i} 的区域展示一致） -->
        <span class="block-index">区域 {{ b.block_index }}</span>
      </div>
    </div>
    <span class="page-label">{{ index + 1 }}</span>
    <BlockContextMenu
      v-if="menu"
      ref="menuEl"
      :x="menu.x"
      :y="menu.y"
      :full="store.contextPickTotal >= 16"
      @add="onMenuAdd"
    />
  </div>
</template>
