<script setup lang="ts">
// 分子 bbox 叠加层：图表块弹窗的图片上按检测框定位红色/橙色/灰色框 + 编号角标。
//
// 坐标系事实（后端设计文档 §2）：检测跑的图 = BlockPopup 显示的图（merged_img_path
// 优先，同一集合）→ bbox 像素坐标与弹窗展示图天然同源。定位用百分比（bbox / 图表
// 声明的 width/height），不依赖 img 加载时序与容器 resize——图片 CSS 缩放下天然对齐。
// pointer-events 只在分子框上激活：不遮挡图片本身的交互，点击框 → emit 选中分子。

import { computed } from "vue";

import type { MolecularFigure, MoleculeInfo } from "@/types";

const props = defineProps<{ figure: MolecularFigure }>();
const emit = defineEmits<{ (e: "select", molecule: MoleculeInfo): void }>();

/** width/height 为 null（检测失败图）或无分子 → 不渲染叠加层。 */
const renderable = computed(
  () =>
    props.figure.width !== null &&
    props.figure.height !== null &&
    props.figure.width > 0 &&
    props.figure.height > 0 &&
    props.figure.molecules.length > 0,
);

interface Positioned {
  molecule: MoleculeInfo;
  style: Record<string, string>;
}

/** bbox 像素 → 百分比定位（对 figure.width/height，与弹窗 img 同一张图）。 */
const boxes = computed<Positioned[]>(() => {
  const f = props.figure;
  if (!renderable.value) return [];
  const w = f.width as number;
  const h = f.height as number;
  return f.molecules.map((m) => {
    const [x0, y0, x1, y1] = m.bbox;
    return {
      molecule: m,
      style: {
        left: `${(x0 / w) * 100}%`,
        top: `${(y0 / h) * 100}%`,
        width: `${((x1 - x0) / w) * 100}%`,
        height: `${((y1 - y0) / h) * 100}%`,
      },
    };
  });
});
</script>

<template>
  <div v-if="renderable" class="mol-overlay">
    <div
      v-for="b in boxes"
      :key="b.molecule.index"
      class="mol-box"
      :class="b.molecule.status"
      :style="b.style"
      :title="`分子框 ${b.molecule.index}（图内编号 ${b.molecule.index}）（${b.molecule.status}）点击查看识别结果`"
      @click="emit('select', b.molecule)"
    >
      <span class="mol-index">{{ b.molecule.index }}</span>
    </div>
  </div>
</template>
