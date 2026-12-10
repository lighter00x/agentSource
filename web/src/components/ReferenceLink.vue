<script setup lang="ts">
import { computed, ref } from "vue";
import { formatRef, parseBlockRef } from "@/lib/layout";
import { useAppStore } from "@/stores/app";
const props = defineProps<{ reference: string }>();
const store = useAppStore();
const error = ref<string | null>(null);
const locating = ref(false);
const locatable = computed(() => parseBlockRef(props.reference) !== null && !!store.currentWorkspace);
async function locate(): Promise<void> {
  if (locating.value) return;
  error.value = null;
  locating.value = true;
  try { await store.revealReference(props.reference); }
  catch (e) { error.value = e instanceof Error ? e.message : "来源定位失败"; }
  finally { locating.value = false; }
}
</script>
<template>
  <span class="reference-location">
    <button v-if="locatable" type="button" class="reference-link" :disabled="locating" title="在右侧文档中定位该区域" @click="locate">{{ formatRef(reference) }}</button>
    <span v-else>{{ formatRef(reference) }}</span>
    <span v-if="error" class="reference-error" role="alert">{{ error }}</span>
  </span>
</template>
