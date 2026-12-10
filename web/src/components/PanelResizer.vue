<script setup lang="ts">
// 会话区与 PDF 面板之间的可拖拽分栏条。
//
// - 拖拽：pointerdown 捕获指针（setPointerCapture，移出元素仍可跟踪）→
//   pointermove 按指针 x 计算右栏宽度写入 store（clamp 保证聊天区保底）→ up/cancel 释放；
//   拖拽期间给 <html> 加 panel-resizing 类（全局 col-resize + 禁止选中文本）。
// - 双击：恢复默认宽度（38vw，清除记忆）。
// - ≤560px 视口面板全屏覆盖，本条由 CSS 隐藏（App.vue 断点）。
// 拖拽只改容器宽度，不触碰 pdf.js zoom；需要随宽度自适应时点面板「适宽」。

import { ref } from "vue";

import { useAppStore } from "@/stores/app";

const store = useAppStore();
const dragging = ref(false);

function onPointerDown(e: PointerEvent): void {
  dragging.value = true;
  const el = e.currentTarget as HTMLElement;
  el.setPointerCapture(e.pointerId);
  document.documentElement.classList.add("panel-resizing");
}

function onPointerMove(e: PointerEvent): void {
  if (!dragging.value) return;
  // resizer 贴右栏左缘：右栏宽度 = 视口宽 − 指针 x
  store.setViewerWidth(window.innerWidth - e.clientX);
}

function endDrag(e: PointerEvent): void {
  if (!dragging.value) return;
  dragging.value = false;
  document.documentElement.classList.remove("panel-resizing");
  const el = e.currentTarget as HTMLElement;
  if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
}
</script>

<template>
  <div
    class="panel-resizer"
    :class="{ dragging: dragging }"
    title="拖拽调整宽度 · 双击恢复默认"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="endDrag"
    @pointercancel="endDrag"
    @lostpointercapture="endDrag"
    @dblclick="store.resetViewerWidth()"
  ></div>
</template>
