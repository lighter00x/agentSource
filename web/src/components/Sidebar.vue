<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import * as api from "@/api/client";
import { useAppStore } from "@/stores/app";
import { useRouter } from "vue-router";

const store = useAppStore();
const router = useRouter();
const menuWorkspaceId = ref<string | null>(null);
const workspaceMenu = ref<HTMLElement | null>(null);

function closeWorkspaceMenu(event: PointerEvent) {
  if (!workspaceMenu.value?.contains(event.target as Node)) menuWorkspaceId.value = null;
}

onMounted(() => document.addEventListener("pointerdown", closeWorkspaceMenu));
onBeforeUnmount(() => document.removeEventListener("pointerdown", closeWorkspaceMenu));

async function newConversation() {
  try {
    const conv = await api.createConversation(null);
    store.addPlainConversation(conv);
    store.openConversation(conv.id);
    router.push(`/c/${conv.id}`);
  } catch (e) {
    alert(e instanceof Error ? e.message : "创建会话失败");
  }
}

async function newConversationInWorkspace(wsId: string) {
  try {
    const conv = await api.createConversation(wsId);
    const list = store.workspaceConversations.get(wsId) ?? [];
    list.unshift(conv);
    store.workspaceConversations.set(wsId, list);
    store.openConversation(conv.id);
    router.push(`/c/${conv.id}`);
  } catch (e) {
    alert(e instanceof Error ? e.message : "创建会话失败");
  }
}

function open(convId: string) {
  store.openConversation(convId);
  router.push(`/c/${convId}`);
}

async function removeConversation(convId: string) {
  if (!confirm("删除该会话？消息与上下文将一并删除。")) return;
  try {
    await api.deleteConversation(convId);
    store.removeConversation(convId);
    if (store.currentConversationId === convId) {
      store.currentConversationId = null;
      router.push("/");
    }
  } catch (e) {
    alert(e instanceof Error ? e.message : "删除失败");
  }
}

async function removeWorkspace(wsId: string) {
  if (!confirm("删除该任务？其下所有会话、消息、文档与产物将一并删除，不可恢复。")) return;
  // 先记录当前会话是否属于该任务（loadSidebar 重建映射后就查不到了）
  const currentInThis = store.currentConversation?.workspace_id === wsId;
  try {
    await api.deleteWorkspace(wsId);
    await store.loadSidebar();
    if (currentInThis) {
      store.currentConversationId = null;
      router.push("/");
    }
  } catch (e) {
    alert(e instanceof Error ? e.message : "删除失败");
  }
}
</script>

<template>
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-mark">D</div>
      <div><div class="brand-name">Drugpaper</div><span class="brand-caption">Research workspace</span></div>
    </div>
    <div class="sb-section">
      <div class="sb-title">
        <span>会话</span>
        <button class="new-chat" @click="newConversation"><span>＋</span> 新会话</button>
      </div>
      <div
        v-for="conv in store.plainConversations"
        :key="conv.id"
        class="sb-item"
        :class="{ active: store.currentConversationId === conv.id }"
        @click="open(conv.id)"
      >
        <span class="title">{{ conv.title }}</span>
        <button class="del" @click.stop="removeConversation(conv.id)">✕</button>
      </div>
    </div>

    <div class="sb-section">
      <div class="sb-title"><span>任务</span></div>
      <div v-if="store.sidebarLoading" class="sb-item" style="color: var(--text-dim)">加载中…</div>
      <template v-for="ws in store.workspaces" :key="ws.id">
        <div class="sb-item workspace-row" @click="store.toggleWorkspace(ws.id)">
          <span class="workspace-chevron">{{ store.expandedWorkspaces.has(ws.id) ? "▾" : "▸" }}</span>
          <svg class="workspace-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/><path d="M3.8 10h16.4"/></svg>
          <span class="title">{{ ws.title }}</span>
          <span class="workspace-actions">
            <button class="workspace-action" aria-label="项目选项" title="更多选项" @click.stop="menuWorkspaceId = menuWorkspaceId === ws.id ? null : ws.id">
              <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>
            </button>
            <button class="workspace-action" aria-label="在此项目中新建会话" title="新建会话" @click.stop="newConversationInWorkspace(ws.id)">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13.5 5H6.8A1.8 1.8 0 0 0 5 6.8v10.4A1.8 1.8 0 0 0 6.8 19h10.4a1.8 1.8 0 0 0 1.8-1.8v-6.7"/><path d="m11 13 7.8-7.8 2 2L13 15l-3 .8z"/></svg>
            </button>
          </span>
          <div v-if="menuWorkspaceId === ws.id" ref="workspaceMenu" class="workspace-menu" @click.stop>
            <button class="workspace-menu-item danger" @click="menuWorkspaceId = null; removeWorkspace(ws.id)">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4.5 7h15M9 7V4.8h6V7m2.5 0-.8 12h-9L7 7m3.5 3v5m3-5v5"/></svg>
              删除项目
            </button>
          </div>
        </div>
        <template v-if="store.expandedWorkspaces.has(ws.id)">
          <div
            v-for="conv in store.workspaceConversations.get(ws.id) ?? []"
            :key="conv.id"
            class="sb-item nested"
            :class="{ active: store.currentConversationId === conv.id }"
            @click="open(conv.id)"
          >
            <span class="title">{{ conv.title }}</span>
            <button class="del" @click.stop="removeConversation(conv.id)">✕</button>
          </div>
        </template>
      </template>
      <div v-if="!store.sidebarLoading && store.workspaces.length === 0" class="sb-item" style="color: #9ead9f">
        暂无任务；在会话中上传 PDF 即可升级为任务
      </div>
    </div>
    <div class="sidebar-note"><strong>专注研究，不打断思路</strong>上传论文 PDF，或直接开始一段新的对话。</div>
  </aside>
</template>
