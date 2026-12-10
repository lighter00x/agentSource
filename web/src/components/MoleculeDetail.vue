<script setup lang="ts">
// 单分子识别结果卡片：smi（等宽可复制）/ esmi / markush·sru 徽标 / 置信度 / 状态与失败原因。
// 定位在图表容器底部中央（绝对定位，不跟随框——防小图/边缘溢出）；Esc / × 关闭。

import { ref } from "vue";

import type { MoleculeInfo } from "@/types";

const props = defineProps<{ molecule: MoleculeInfo }>();
const emit = defineEmits<{ (e: "close"): void }>();

const statusLabel: Record<string, string> = {
  recognized: "已识别",
  detect_only: "仅检测",
  failed: "失败",
};

const copied = ref(false);
let copiedTimer: ReturnType<typeof setTimeout> | undefined;

/** 复制目标：优先 smi，缺则 esmi（与摘要兜底一致）。 */
async function onCopy(): Promise<void> {
  const text = props.molecule.smi ?? props.molecule.esmi;
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    copied.value = true;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => (copied.value = false), 2000);
  } catch {
    /* 剪贴板不可用：静默（文本可手动选中） */
  }
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key === "Escape") {
    e.stopPropagation(); // 不冒泡到面板（面板 Esc 关弹窗，这里先关分子卡）
    emit("close");
  }
}
</script>

<template>
  <div class="mol-detail" tabindex="-1" @keydown="onKeydown">
    <div class="mol-detail-head">
      <span class="mol-detail-title">分子框 {{ molecule.index }}</span>
      <span class="mol-detail-status" :class="molecule.status">{{ statusLabel[molecule.status] ?? molecule.status }}</span>
      <span v-if="molecule.confidence !== null" class="mol-detail-conf">conf {{ molecule.confidence.toFixed(2) }}</span>
      <button class="mol-detail-close" title="关闭 (Esc)" @click="emit('close')">×</button>
    </div>

    <template v-if="molecule.status === 'recognized'">
      <div class="mol-detail-row">
        <span class="mol-detail-label">SMILES</span>
        <code class="mol-detail-smi">{{ molecule.smi ?? molecule.esmi }}</code>
        <button class="mol-detail-copy" @click="onCopy">{{ copied ? "已复制" : "复制" }}</button>
      </div>
      <div v-if="molecule.markush === true && molecule.esmi" class="mol-detail-row">
        <span class="mol-detail-label">E-SMILES</span>
        <code class="mol-detail-smi dim">{{ molecule.esmi }}</code>
      </div>
      <div v-if="molecule.esmi && molecule.markush !== true && molecule.esmi !== molecule.smi" class="mol-detail-row">
        <span class="mol-detail-label">E-SMILES</span>
        <code class="mol-detail-smi dim">{{ molecule.esmi }}</code>
      </div>
      <div v-if="molecule.groups" class="mol-detail-row">
        <span class="mol-detail-label">标注</span>
        <span class="mol-detail-groups">{{ molecule.groups }}</span>
      </div>
      <div v-if="molecule.markush === true || molecule.sru === true" class="mol-detail-tags">
        <span v-if="molecule.markush === true" class="mol-tag">Markush 通式</span>
        <span v-if="molecule.sru === true" class="mol-tag">重复单元 (SRU)</span>
      </div>
    </template>

    <div v-else class="mol-detail-error">
      <p v-if="molecule.error">{{ molecule.error }}</p>
      <p v-if="molecule.status === 'detect_only'" class="mol-detail-hint">检测到分子但识别失败：有位置框，无结构文本</p>
      <p v-else class="mol-detail-hint">裁剪失败：仅保留检测位置</p>
    </div>
  </div>
</template>
