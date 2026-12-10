<script setup lang="ts">
// 探索子 agent 过程折叠区块：实时态（store.streaming.explorations，SSE 驱动）
// 与回看态（lib/exploration 转换结果）同形状复用渲染。
//
// 内部结构（用户确认的叙事顺序）：
//   任务 query → 思考流（实时 token）→ 轮次卡（第 N 轮 · 工具：参数 + 结果 + 图像缩略，
//   回看态把模型轮与其发起的工具调用合并为同一轮，避免两条卡重复表达）→ 提交最终答案
//   → 返回给主 agent（conclusion + findings 引用列表 + 缺口 + 置信度）。
// 折叠状态本地 ref 不进 store——回看区块与实时区块互不影响。
import { computed, nextTick, ref, watch } from "vue";

import ReferenceLink from "@/components/ReferenceLink.vue";
import { blobUrl } from "@/api/client";
import { parseToolArgs, toolLabel, resultImageRefs, type ExplorationState, type ExplorationStep } from "@/lib/exploration";
import { humanizeRefs, refHasPage } from "@/lib/layout";

const SUBMIT_TOOL = "submit_answer";

const props = defineProps<{ exploration: ExplorationState }>();

// 折叠：回看（初始即终态 ok!==null）→ 折叠；实时进行中 → 展开；explore.end → 折叠
const collapsed = ref(props.exploration.ok !== null);
watch(
  () => props.exploration.ok,
  (ok, prev) => {
    if (prev === null && ok !== null) collapsed.value = true; // explore.end 自动折叠
  },
);

// 思考流区内滚到底（max-height 容器内自滚动，不影响外层消息列表滚动）
const textEl = ref<HTMLElement | null>(null);
watch(
  () => props.exploration.text,
  async () => {
    await nextTick();
    if (textEl.value) textEl.value.scrollTop = textEl.value.scrollHeight;
  },
);

const stepCount = computed(() => props.exploration.stepCount ?? props.exploration.steps.length);

/** 头部摘要：完整显示不截断（query ≤500 / conclusion ≤2000 / error 为后端契约上限）；文本内联引用可读化。 */
const head = computed(() => {
  const ex = props.exploration;
  if (ex.ok === null) return { text: `🔍 正在探索：${humanizeRefs(ex.query)}`, fail: false };
  if (ex.ok) {
    return { text: `🔍 已探索 ${stepCount.value} 步 · ${humanizeRefs(ex.conclusion ?? "")}`, fail: false };
  }
  return { text: `🔍 探索失败 · ${humanizeRefs(ex.error ?? "")}`, fail: true };
});

// ---------------- 参数解析 / blob 缩略提取（lib 共用实现）

// ---------------- 轮次分组（回看：模型轮 + 其发起的工具调用 → 一张轮次卡；
// 支持**并行工具调用**——一轮 model 可发起多个工具，全部归同一轮）

const EMPTY_ENTRY: Omit<RenderEntry, "kind" | "id"> = {
  index: 0,
  toolNames: [],
  ok: null,
  modelText: "",
  text: "",
  tools: [],
};

interface RenderTool {
  name: string;
  ok: boolean | null;
  argsLines: Array<{ key: string; value: string; reference?: string }>;
  argsRaw: string;
  blobRefs: string[];
  result: string | null;
  resultTruncated: boolean;
  resultRefs: number | null;
  resultError: string | null;
}

interface RenderEntry {
  kind: "round" | "think" | "submit";
  id: string;
  index: number;
  toolNames: string[]; // 该轮模型发起的工具名（submit 为 []）
  modelText: string;
  ok: boolean | null; // 轮状态：全部工具完成 → true；任一失败 → false；其余 null
  text: string; // think 条目
  tools: RenderTool[];
}

function makeTool(s: ExplorationStep): RenderTool {
  const args = parseToolArgs(s.args_summary);
  return {
    name: s.name,
    ok: s.ok,
    argsLines: args.lines,
    argsRaw: args.raw,
    blobRefs: [...new Set([...args.blobRefs, ...resultImageRefs(s.result)])],
    result: s.result ?? null,
    resultTruncated: s.resultTruncated ?? false,
    resultRefs: s.resultRefs ?? null,
    resultError: s.resultError ?? null,
  };
}

const entries = computed<RenderEntry[]>(() => {
  const steps = props.exploration.steps;
  const out: RenderEntry[] = [];
  let roundNo = 0;
  // 当前轮（grouping）：model 步骤开新轮，其后连续的 tool 步骤都归入该轮——
  // 支持**并行工具调用**（一轮 model 发起多个工具，asyncio.gather 并发执行，
  // 完成顺序不定，全部归同一轮）；无 model 前导的 tool 步骤（实时态）自成轮。
  let cur: RenderEntry | null = null;
  const roundOk = (tools: RenderTool[]): boolean | null => {
    if (tools.length === 0) return null;
    if (tools.every((t) => t.ok === true)) return true;
    if (tools.some((t) => t.ok === false)) return false;
    return null;
  };
  const closeRound = (): void => {
    if (cur && cur.kind === "round") {
      cur.ok = roundOk(cur.tools);
      out.push(cur);
    }
    cur = null;
  };
  for (const s of steps) {
    if (s.run_type === "model") {
      closeRound();
      const calls = s.toolCalls ?? [];
      if (calls.includes(SUBMIT_TOOL)) {
        out.push({ ...EMPTY_ENTRY, kind: "submit", id: s.call_id });
        continue;
      }
      cur = {
        ...EMPTY_ENTRY,
        kind: "round",
        id: s.call_id,
        index: ++roundNo,
        toolNames: calls,
        modelText: s.text ?? "",
        tools: [],
      };
      if (calls.length === 0 && s.text) {
        // 纯思考轮（无工具调用）→ think 卡
        closeRound();
        out.push({ ...EMPTY_ENTRY, kind: "think", id: s.call_id, text: s.text });
      }
      continue;
    }
    const tool = makeTool(s);
    if (!cur || cur.kind !== "round") {
      // 实时态（无 model 前导）：每工具自成轮
      cur = {
        ...EMPTY_ENTRY,
        kind: "round",
        id: s.call_id,
        index: ++roundNo,
        toolNames: [tool.name],
        tools: [],
      };
    }
    cur.tools.push(tool);
  }
  closeRound();
  return out;
});

/** 「返回给主 agent」区：回看有完整 findings；实时只有 conclusion（SSE 有界）。 */
const findings = computed(() => props.exploration.findings ?? null);

/** conclusion 内联块引用 → 可读形式（模型自由文本里的机器引用标注）。 */
const conclusionText = computed(() => humanizeRefs(props.exploration.conclusion ?? ""));
</script>

<template>
  <div class="explore-block">
    <button type="button" class="explore-head" :class="{ fail: head.fail }" @click="collapsed = !collapsed">
      <span class="explore-caret">{{ collapsed ? "▸" : "▾" }}</span>
      <span class="explore-head-text">{{ head.text }}</span>
    </button>
    <div v-if="!collapsed" class="explore-body">
      <div v-if="exploration.query" class="explore-task">任务：{{ humanizeRefs(exploration.query) }}</div>
      <div v-if="exploration.text" ref="textEl" class="explore-text">{{ humanizeRefs(exploration.text) }}</div>
      <div class="explore-steps">
        <template v-for="e in entries" :key="e.id">
          <!-- 思考条目（模型轮纯文本，无工具调用） -->
          <div v-if="e.kind === 'think'" class="explore-step model">
            <div class="explore-step-kind">模型轮</div>
            <div class="explore-step-text">{{ humanizeRefs(e.text) }}</div>
          </div>
          <!-- 提交最终答案 -->
          <div v-else-if="e.kind === 'submit'" class="explore-step submit">
            <div class="explore-step-kind">提交最终答案</div>
          </div>
          <!-- 轮次卡：一轮模型发起（可并行多工具）+ 全部工具的执行详情 -->
          <div v-else class="explore-step">
            <div class="explore-step-head" :class="{ ok: e.ok === true, fail: e.ok === false }">
              <span class="dot"></span>
              <span class="explore-step-name">第 {{ e.index }} 轮 · {{ e.toolNames.map(toolLabel).join("、") }}</span>
              <span class="explore-step-state">{{ e.ok === null ? "进行中…" : e.ok ? "完成" : "失败" }}</span>
            </div>
            <!-- LLM 判断（模型轮响应文本）：每轮三要素之一——判断在前，工具请求/结果在后 -->
            <div v-if="e.modelText" class="explore-think">
              <span class="explore-think-label">LLM 判断</span>
              <span class="explore-think-text">{{ humanizeRefs(e.modelText) }}</span>
            </div>
            <!-- 轮内工具执行详情（并行多工具逐一列出；单工具同构） -->
            <div v-for="(t, ti) in e.tools" :key="ti" class="explore-tool" :class="{ ok: t.ok === true, fail: t.ok === false }">
              <div v-if="e.toolNames.length > 1" class="explore-tool-name">
                {{ toolLabel(t.name) }}
                <span class="explore-step-state">{{ t.ok === null ? "进行中…" : t.ok ? "完成" : "失败" }}</span>
              </div>
              <!-- 参数详情持久显示（不随完成消失）：每一步做了什么的完整依据 -->
              <div v-if="t.argsLines.length" class="explore-args">
                <div v-for="a in t.argsLines" :key="a.key" class="explore-arg-line">
                  <span class="explore-arg-key">{{ a.key }}</span>: <ReferenceLink v-if="a.reference" :reference="a.reference" /><template v-else>{{ a.value }}</template>
                </div>
              </div>
              <div v-else-if="t.argsRaw" class="explore-args">{{ t.argsRaw }}</div>
              <!-- 工具执行结果（回看）：调用了什么、返回了什么——每一步的完整闭环 -->
              <div v-if="t.result" class="explore-result">{{ t.result }}</div>
              <div v-if="t.result || t.resultError" class="explore-result-meta">
                结果<span v-if="t.resultTruncated">已截断（追踪层摘要）</span>
                <template v-if="t.resultRefs !== null"> · {{ t.resultRefs }} 个引用</template>
              </div>
              <div v-if="t.resultError" class="explore-error">{{ t.resultError }}</div>
              <!-- 参数中的 blob 引用 → 图像缩略（load_image 看了哪张图 / render_pages 渲染产物） -->
              <div v-if="t.blobRefs.length" class="explore-thumbs">
                <a v-for="r in t.blobRefs" :key="r" :href="blobUrl(r)" target="_blank" rel="noopener"><img :src="blobUrl(r)" title="点击放大 Agent 查看过的图像" alt="探索中查看的图像" /></a>
              </div>
            </div>
          </div>
        </template>
      </div>
      <!-- 失败原因原文不截断（回看排查需要完整信息） -->
      <div v-if="exploration.error" class="explore-error">{{ humanizeRefs(exploration.error) }}</div>
      <!-- 返回给主 agent：findings 完整版（回看）或 conclusion（实时） -->
      <div v-if="exploration.ok && findings" class="explore-return">
        <div class="explore-return-title">返回给主 agent</div>
        <div v-if="conclusionText" class="explore-conclusion">{{ conclusionText }}</div>
        <div v-for="(f, fi) in findings.items" :key="fi" class="explore-finding">
          <span class="explore-finding-ref">[{{ f.kind }}] <ReferenceLink :reference="f.ref" /><template v-if="f.pageIdx !== null && !refHasPage(f.ref)"> · 第 {{ f.pageIdx + 1 }} 页</template></span>
          <div v-if="f.quote" class="explore-finding-quote">“{{ f.quote }}”</div>
          <div v-if="f.relevance" class="explore-finding-relevance">{{ humanizeRefs(f.relevance) }}</div>
        </div>
        <div v-if="findings.gaps.length" class="explore-gaps">信息缺口：{{ humanizeRefs(findings.gaps.join("；")) }}</div>
        <div class="explore-confidence">置信度：{{ findings.confidence }}</div>
      </div>
      <div v-else-if="conclusionText" class="explore-conclusion">{{ conclusionText }}</div>
    </div>
  </div>
</template>
