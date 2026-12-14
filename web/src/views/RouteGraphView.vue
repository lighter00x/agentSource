<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import RouteVisualization from "@/components/RouteVisualization.vue";

const route = useRoute();
const artifactId = computed(() => typeof route.params.artifactId === "string" ? route.params.artifactId : "");
</script>

<template>
  <main class="route-page">
    <header class="route-page-header"><div><h1>流程节点图</h1><p>读取指定产物的已保存 JSON；推理结果按实际状态标注待复核，拖拽只改变展示布局。</p></div><RouterLink to="/">返回会话</RouterLink></header>
    <RouteVisualization v-if="artifactId" :artifact-id="artifactId" />
    <p v-else role="alert">缺少解析产物编号。</p>
  </main>
</template>
