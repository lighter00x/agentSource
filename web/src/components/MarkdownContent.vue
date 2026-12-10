<script setup lang="ts">
import { computed } from "vue";

import { humanizeRefs } from "@/lib/layout";
import { md } from "@/lib/markdown";

const props = defineProps<{ content: string }>();
// 渲染前把模型按系统指引写的机器引用（blk:1:1 / page:5 / seg_11 及自造括注
// 「(blk:1:1，PDF第2页/0起始页1)」）统一转为可读定位（[第 2 页 · 块 2]）；
// 替换幂等、仅命中匹配 token，OCR/弹窗文本无此模式则不受影响。
const rendered = computed(() => md.render(humanizeRefs(props.content)));
</script>

<template>
  <div class="markdown-content" v-html="rendered"></div>
</template>
