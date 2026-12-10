<script setup lang="ts">
import { ref, watch } from "vue";

import { textContextKey } from "@/lib/textContext";
import { uploadImage } from "@/api/client";
import { useAppStore } from "@/stores/app";

const store = useAppStore();
const text = ref("");
const attachments = ref<Array<{ blob_ref: string; name: string }>>([]);
const imageInput = ref<HTMLInputElement | null>(null);
const sending = ref(false);

// 本地附件数同步给 store：与查看器 contextPicks 合计校验 16 上限（后端 422）
watch(
  attachments,
  (a) => {
    store.composerAttachmentCount = a.length;
  },
  { deep: true },
);

const pickTypeLabel: Record<string, string> = {
  image_body: "图像",
  table_body: "表格",
};

function pickLabel(t: string): string {
  return pickTypeLabel[t] ?? t;
}

function pickImage() {
  imageInput.value?.click();
}

async function onImagePicked(e: Event) {
  const input = e.target as HTMLInputElement;
  for (const file of Array.from(input.files ?? [])) {
    try {
      const blob = await uploadImage(file);
      attachments.value.push({ blob_ref: blob.blob_ref, name: file.name });
    } catch (err) {
      alert(err instanceof Error ? err.message : "图片上传失败");
    }
  }
  input.value = "";
}

function removeAttachment(ref: string) {
  attachments.value = attachments.value.filter((a) => a.blob_ref !== ref);
}

async function submit() {
  const content = text.value.trim();
  if (!content || !store.currentConversationId || store.busy || sending.value) return;
  sending.value = true;
  // 合并发送：文档上下文 chips 在前，本地附件在后（同一 image_blob_refs 管道）
  const refs = [...store.contextPicks.map((p) => p.blob_ref), ...attachments.value.map((a) => a.blob_ref)];
  const prevText = text.value;
  const prevAttachments = [...attachments.value];
  text.value = "";
  attachments.value = [];
  try {
    await store.send(content, refs);
    // 发送成功：store.send 内清空 contextPicks；失败/取消保留（与本地附件恢复语义一致）
  } catch (err) {
    // 失败恢复用户输入与本地附件，不静默丢失（chips 由 store 保留）
    text.value = prevText;
    attachments.value = prevAttachments;
    alert(err instanceof Error ? err.message : "发送失败");
  } finally {
    sending.value = false;
  }
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    void submit();
  }
}
</script>

<template>
  <div class="chat-composer">
    <div v-if="store.contextPicks.length || store.textContextPicks.length || attachments.length" class="attach-preview">
      <span
        v-for="p in store.contextPicks"
        :key="p.blob_ref"
        class="chip doc-chip"
        :title="p.caption ? `${p.name} · ${p.caption}` : p.name"
        @click="store.removeContextPick(p.blob_ref)"
      >
        <span>▣ 文档 P{{ p.page + 1 }} · 区域 {{ p.blockNumber }} · {{ pickLabel(p.blockType) }}<template v-if="store.pickMoleculeCount(p) > 0"> · {{ store.pickMoleculeCount(p) }} 分子</template></span><b>×</b>
      </span>
      <span v-for="p in store.textContextPicks" :key="textContextKey(p)" class="chip doc-chip text-context-chip"
        :title="p.text" @click="store.removeTextContextPick(textContextKey(p))">
        <span>▤ 文档 P{{ p.page + 1 }} · 区域 {{ p.block_number }} · 文本（{{ p.text.length }}字）</span><b>×</b>
      </span>
      <span v-for="a in attachments" :key="a.blob_ref" class="chip" @click="removeAttachment(a.blob_ref)">
        <span>▧ {{ a.name }}</span><b>×</b>
      </span>
    </div>
    <div class="composer-inner">
    <div class="composer-box">
    <div class="composer-row">
      <button class="attach" :disabled="store.busy || !store.currentConversationId" title="附加图片" @click="pickImage">＋</button>
      <input ref="imageInput" type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple @change="onImagePicked" />
      <textarea
        v-model="text"
        :disabled="!store.currentConversationId || store.busy"
        rows="1"
        placeholder="输入消息，Enter 发送，Shift+Enter 换行"
        @keydown="onKeydown"
      ></textarea>
      <button v-if="!store.busy" class="primary" :disabled="!text.trim() || !store.currentConversationId" @click="submit">发送</button>
      <button v-else class="stop" @click="store.stop()">停止</button>
    </div>
    </div>
    <div class="composer-hint">Enter 发送 · Shift + Enter 换行</div>
    </div>
  </div>
</template>
