<script setup lang="ts">
// 图像/表格块右键菜单：单项「添加到会话上下文」。
// 定位：相对所在 PdfPage（绝对坐标 props.x/y）；外部关闭由 PdfPage 的 document
// pointerdown 监听处理（复用 Sidebar 工作区菜单模式）。

defineProps<{
  x: number;
  y: number;
  full: boolean;
}>();

const emit = defineEmits<{ add: [] }>();
</script>

<template>
  <div class="block-menu" :style="{ left: `${x}px`, top: `${y}px` }">
    <button class="block-menu-item" :disabled="full" @click="emit('add')">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <rect x="3" y="5" width="18" height="14" rx="2"></rect>
        <path d="M3 15l4-4 3 3 4-5 7 7"></path>
      </svg>
      {{ full ? "图片上下文已达上限（16）" : "添加到会话上下文" }}
    </button>
  </div>
</template>
