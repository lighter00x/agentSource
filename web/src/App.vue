<script setup lang="ts">
import { computed, onMounted } from "vue";

import PanelResizer from "@/components/PanelResizer.vue";
import PdfViewerPanel from "@/components/PdfViewerPanel.vue";
import Sidebar from "@/components/Sidebar.vue";
import ConversationView from "@/views/ConversationView.vue";
import { useAppStore } from "@/stores/app";

const store = useAppStore();

// 右栏宽度经 CSS 变量注入 grid 第三列（resizer 占 7px 第四列前移）。
// viewerWidth 为 null 时由 CSS 默认 clamp(360px,38vw,640px) 兜底。
const layoutStyle = computed(() =>
  store.viewerOpen && store.viewerWidth !== null
    ? ({ "--viewer-w": `${store.viewerWidth}px` } as Record<string, string>)
    : undefined,
);

onMounted(() => {
  void store.loadSidebar();
});
</script>

<template>
  <div class="layout" :class="{ 'viewer-open': store.viewerOpen }" :style="layoutStyle">
    <Sidebar />
    <ConversationView />
    <PanelResizer v-if="store.viewerOpen" />
    <PdfViewerPanel v-if="store.viewerOpen" />
  </div>
</template>
