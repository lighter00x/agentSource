<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { blobUrl } from "@/api/client";
import MoleculeOverlay from "./MoleculeOverlay.vue";
import MoleculeDetail from "./MoleculeDetail.vue";
import type { MolecularFigure, MoleculeInfo } from "@/types";
const props = defineProps<{ blobRef: string; figure: MolecularFigure | null; notice: string | null }>();
const expanded = ref(false);
const selected = ref<MoleculeInfo | null>(null);
const dialog = ref<HTMLElement | null>(null);
function select(molecule: MoleculeInfo): void { selected.value = molecule; expanded.value = true; }
function close(): void { expanded.value = false; selected.value = null; }
watch(() => props.blobRef, close);
watch(() => props.figure, () => { selected.value = null; });
watch(expanded, async (open) => { if (open) { await nextTick(); dialog.value?.focus(); } });
</script>
<template>
  <div class="chat-attachment">
    <div class="chat-figure">
      <img :src="blobUrl(blobRef)" alt="聊天图表，点击放大查看分子框" @click="expanded = true" />
      <MoleculeOverlay v-if="figure" :figure="figure" @select="select" />
    </div>
    <span v-if="notice" class="chat-image-notice">{{ notice }}</span>
    <Teleport to="body">
      <div v-if="expanded" ref="dialog" class="chat-image-mask" role="dialog" aria-modal="true" aria-label="聊天图表与分子框" tabindex="-1" @click.self="close" @keydown.esc.stop="close">
        <div class="chat-image-dialog">
          <button class="chat-image-close" aria-label="关闭聊天图表" @click="close">×</button>
          <div class="chat-image-full">
            <img :src="blobUrl(blobRef)" alt="图表原图与已存分子框" />
            <MoleculeOverlay v-if="figure" :figure="figure" @select="selected = $event" />
            <MoleculeDetail v-if="selected" :molecule="selected" @close="selected = null" />
          </div>
          <p v-if="notice">{{ notice }}</p>
        </div>
      </div>
    </Teleport>
  </div>
</template>
<style scoped>
.chat-attachment { max-width: 100%; }
.chat-figure { position: relative; display: inline-block; vertical-align: top; line-height: 0; }
.chat-figure > img { display: block; cursor: zoom-in; object-fit: contain; }
.chat-image-notice { display: block; max-width: 220px; font-size: 11px; color: #8b6451; }
.chat-image-mask { position: fixed; inset: 0; z-index: 100; display: flex; justify-content: center; align-items: center; background: rgba(0,0,0,.55); padding: 24px; }
.chat-image-dialog { position: relative; max-width: 95vw; max-height: 94vh; overflow: auto; background: white; padding: 28px 12px 12px; border-radius: 12px; }
.chat-image-close { position: absolute; right: 4px; top: 0; width: 26px; height: 26px; background: transparent; border: 0; font-size: 23px; cursor: pointer; }
.chat-image-full { position: relative; display: table; }
.chat-image-full > img { display: block; max-width: 90vw; max-height: 80vh; width: auto; height: auto; }
</style>
