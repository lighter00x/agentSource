<script setup lang="ts">
import type { RouteAssemblyNote } from "@/types";
defineProps<{ note: RouteAssemblyNote }>();
</script>

<template>
  <section class="assembly-note" aria-label="VLM拼接推理备注">
    <strong>VLM 知识推理 · 待复核</strong>
    <p>问题：{{ note.issue }}</p>
    <p>拼接决定与原因：{{ note.reason }}</p>
    <p v-if="!note.evidence_refs.length">未提供直接证据；该方案包含知识推断。</p>
    <template v-else><label>证据引用</label><code v-for="ref in note.evidence_refs" :key="ref">{{ ref }}</code></template>
  </section>
</template>
