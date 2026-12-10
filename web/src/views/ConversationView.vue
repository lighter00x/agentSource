<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute } from "vue-router";

import ChatMessages from "@/components/ChatMessages.vue";
import Composer from "@/components/Composer.vue";
import DocumentCard from "@/components/DocumentCard.vue";
import { useAppStore } from "@/stores/app";

const store = useAppStore();
const route = useRoute();

const headerTitle = computed(() => store.currentConversation?.title ?? "选择或新建一个会话");

watch(
  () => route.params.conversationId,
  (id) => {
    if (typeof id === "string" && id !== "new" && store.currentConversationId !== id) {
      void store.openConversation(id);
    }
  },
  { immediate: true },
);

const showDocCard = computed(() => store.currentWorkspace !== null);
const fileInput = ref<HTMLInputElement | null>(null);

function pickPdf() {
  fileInput.value?.click();
}

async function onPdfPicked(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  try {
    await store.uploadAndUpgrade(file);
  } catch (err) {
    alert(err instanceof Error ? err.message : "上传失败");
  }
}
</script>

<template>
  <main class="chat">
    <div class="chat-header">
      <div class="header-title">
        <span class="header-kicker">Research conversation</span>
        <strong>{{ headerTitle }}</strong>
      </div>
      <DocumentCard v-if="showDocCard" :workspace="store.currentWorkspace!" />
      <button
        v-if="store.currentConversation && !showDocCard"
        :disabled="store.upgrading"
        @click="pickPdf"
      >
        {{ store.upgrading ? "上传中…" : "上传 PDF 升级为任务" }}
      </button>
      <input ref="fileInput" type="file" accept="application/pdf" @change="onPdfPicked" />
    </div>
    <ChatMessages />
    <Composer />
  </main>
</template>
