// 探索子 agent 过程展示的共享状态形状与回看数据转换（纯函数，不依赖 store/api）。
//
// 两层叙事（用户确认的层级结构）：
//   主 agent（问了什么 → 调了什么工具）→ explore_document 下嵌套子 agent 全过程
//   （每轮用什么工具、得到什么结果、最终返回给主 agent 什么）→ 主 agent 继续作答。
//
// - 实时态：store.handleSse 的 explore.* 事件驱动（exploration.hostCallId 关联宿主
//   explore_document 工具调用；模型轮文本由 token 思考流承载）；
// - 回看态：GET /runs/{run_id}/children 的 agent_steps（主流程）+ explorations（探索树）
//   经 runChildrenToAgentFlow 转换：模型轮与其发起的工具调用合并为「轮次」，
//   explore_document 按顺序配对 explorations（缓存命中跳过配对）。
// 契约见 web/docs/EXPLORER-PLAN.md §5。

import { formatRef, humanizeRefs, parseBlockRef } from "@/lib/layout";
import type { RunChildToolStep, RunChildren } from "@/types";

export const EXPLORE_TOOL = "explore_document";
const SUBMIT_TOOL = "submit_answer";

/** 解析工具参数 JSON（实时 args_summary / 回看 args 摘要）→ 键值行 + blob 引用（共用渲染）。 */
export interface ParsedArgs {
  lines: Array<{ key: string; value: string; reference?: string }>;
  raw: string; // 解析失败时的原文
  blobRefs: string[]; // 参数中的 blob 引用（load_image 等）→ 图像缩略
}

const BLOB_REF_RE = /^(?:sha256:)?[0-9a-f]{64}$/;

export function toolLabel(name: string): string {
  return ({ lookup_route_result: "查找图表解析", inspect_route_result: "读取图表解析", show_route_graph: "展示流程节点图", render_pages: "查看论文页面", inspect_layout_block: "读取区域及分子信息", load_image: "查看图像", search_layout: "定位页面区域", list_figures: "列出图表", lookup_figure: "查找图表原图", search_document: "检索论文正文", explore_document: "委派子 Agent 探索", submit_answer: "提交答案" } as Record<string, string>)[name] ?? name;
}

export function parseToolArgs(argsSummary: string): ParsedArgs {
  const lines: ParsedArgs["lines"] = [];
  const blobRefs: string[] = [];
  let raw = "";
  try {
    const parsed: unknown = JSON.parse(argsSummary);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error("not an object");
    const args = parsed as Record<string, unknown>;
    const page = args.page_number, block = args.block_number;
    const pair = typeof page === "number" && Number.isInteger(page) && page > 0 && typeof block === "number" && Number.isInteger(block) && block >= 0;
    if (pair) {
      const reference = `blk:${page - 1}:${block}`;
      lines.push({ key: "位置", value: formatRef(reference), reference });
    }
    const labels: Record<string, string> = { query: "信息需求", task: "探索任务", style: "页面视图", limit: "返回数量", molecule_offset: "分子起始条目" };
    for (const [k, v] of Object.entries(args)) {
      collectBlobRefs(v, blobRefs);
      if (pair && ["page_number", "block_number", "block_ref"].includes(k)) continue;
      if (k === "block_ref" && typeof v === "string" && parseBlockRef(v)) {
        lines.push({ key: "位置", value: formatRef(v), reference: v });
      } else if (["page_idx", "anchor_page"].includes(k) && typeof v === "number") {
        lines.push({ key: k === "anchor_page" ? "起始页" : "页码", value: `第 ${v + 1} 页` });
      } else if (k === "pages" && Array.isArray(v) && v.every((n) => typeof n === "number")) {
        lines.push({ key: "页码", value: v.map((n: number) => `第 ${n + 1} 页`).join("、") });
      } else if (["blob_ref", "anchor_blob_ref", "source_blob_ref"].includes(k) && typeof v === "string" && BLOB_REF_RE.test(v)) {
        lines.push({ key: k === "anchor_blob_ref" ? "起始图像" : "图像", value: "见下方图像预览（点击可放大）" });
      } else {
        const text = typeof v === "string" ? v : JSON.stringify(v);
        lines.push({ key: labels[k] ?? k, value: humanizeRefs(k === "style" ? ({ single: "带区域编号的单页", grid: "多页概览" } as Record<string, string>)[String(v)] ?? text : text) });
      }
    }
  } catch {
    raw = humanizeRefs(argsSummary);
    // 追踪摘要截断时，只提取完整的图像引用，不猜测不完整哈希。
    for (const match of argsSummary.matchAll(/["'](?:blob_ref|anchor_blob_ref|source_blob_ref)["']\s*:\s*["']((?:sha256:)?[0-9a-f]{64})["']/g)) {
      if (!blobRefs.includes(match[1]!)) blobRefs.push(match[1]!);
    }
  }
  return { lines, raw, blobRefs };
}

/** 工具显式返回的图像描述位于结果摘要前部，历史截断也仅读取完整引用。 */
export function resultImageRefs(result: string | null | undefined): string[] {
  const refs: string[] = [];
  for (const match of (result ?? "").matchAll(/"image"\s*:\s*\{[^{}]*?"blob_ref"\s*:\s*"((?:sha256:)?[0-9a-f]{64})"/g)) {
    if (!refs.includes(match[1]!)) refs.push(match[1]!);
  }
  return refs;
}

export function collectBlobRefs(v: unknown, out: string[]): void {
  if (typeof v === "string") {
    if (BLOB_REF_RE.test(v) && !out.includes(v)) out.push(v);
  } else if (Array.isArray(v)) {
    for (const item of v) collectBlobRefs(item, out);
  } else if (v !== null && typeof v === "object") {
    for (const item of Object.values(v)) collectBlobRefs(item, out);
  }
}

export interface ExplorationStep {
  call_id: string;
  name: string;
  args_summary: string;
  ok: boolean | null; // null = 进行中
  run_type?: "tool" | "model"; // tool（默认，实时态唯一）；model = 回看穿插的模型轮
  text?: string; // model 步骤的该轮模型响应文本（200 字摘要，可能为空）
  toolCalls?: string[]; // model 步骤该轮发起的工具名（含 submit_answer；空 = 未发起）
  result?: string; // tool 步骤的执行结果文本（回看；追踪层 200 字摘要，可能截断）
  resultTruncated?: boolean; // tool 步骤结果被追踪层截断
  resultRefs?: number; // tool 步骤结果产生的引用数量
  resultError?: string; // tool 步骤失败原因（回看）
}

/** explorer 返回给主 agent 的 findings 摘录（回看；ExploreFindings 除 query/conclusion 外的部分）。 */
export interface ExplorationFindingsSummary {
  items: Array<{ kind: string; ref: string; pageIdx: number | null; quote: string | null; relevance: string }>;
  gaps: string[];
  confidence: string;
}

export interface ExplorationState {
  explore_id: string;
  query: string;
  text: string; // 子 agent 思考文本累积（explore.token 拼接；回看为空——由 model 步骤承载）
  steps: ExplorationStep[]; // 实时态 = 工具序列；回看 = 工具+模型轮穿插（started_at 时序）
  conclusion: string | null; // explore.end 写入（"" 归一 null）
  ok: boolean | null; // null = 进行中；回看由 status+findings 判定
  stepCount: number | null; // explore.end 的权威总步数；回看 = 全部子行数
  error: string | null; // explore.end.error；回看由 status 映射
  hostCallId?: string | null; // 实时态：宿主 explore_document 工具调用的 call_id
  findings?: ExplorationFindingsSummary | null; // 回看：返回给主 agent 的引用/缺口/置信度
}

/** 主 agent 流程条目：模型轮 / 工具调用 / 提交校验；explore_document 工具挂接其探索区块。 */
export interface AgentFlowStep {
  id: string;
  kind: "model" | "tool" | "validation";
  name: string; // 工具名（model/validation 为 ""）
  text: string; // model 轮响应文本
  toolCalls: string[]; // model 轮发起的工具名
  isSubmit: boolean; // model 轮 = submit_answer（提交最终答案）
  args: string; // 工具参数 JSON
  result: string | null; // 工具结果（含 explore_document 的 findings 回填）
  resultRefs: number | null;
  resultTruncated: boolean;
  error: string | null;
  ok: boolean | null;
  exploration: ExplorationState | null; // explore_document 配对的子 agent 探索
  exploreCached: boolean; // explore_document 缓存命中（无新探索过程）
}

/** 回看失败探索的提示文案（探索级 error 不在 children 响应里，按 status 映射）。 */
function trailFailureMessage(status: string): string {
  if (status === "budget_exhausted") return "探索未完成（预算耗尽）";
  if (status === "running") return "探索记录不完整（运行中断）";
  return `探索失败（${status}）`;
}

/** 工具结果文本：JSON 可解析则美化缩进（截断 JSON 解析失败 → 原文如实显示）。 */
function toolResultText(outputs: Record<string, unknown> | null): string | undefined {
  const raw = outputs?.output;
  if (typeof raw !== "string" || raw === "") return undefined;
  try {
    const parsed: unknown = JSON.parse(raw);
    return JSON.stringify(parsed, null, 1);
  } catch {
    return raw; // 追踪层截断的 JSON：原文展示
  }
}

/** 结果是否被追踪层截断（summarize 上限 200 字，达上限即视为截断）。 */
function toolResultTruncated(outputs: Record<string, unknown> | null): boolean {
  const raw = outputs?.output;
  if (typeof raw === "string") return raw.length >= 200;
  return Boolean(outputs?.truncated);
}

/** 单次探索（explorer 子 run 行）→ ExplorationState。 */
function toExploration(ex: RunChildren["explorations"][number]): ExplorationState {
  const f = ex.findings;
  const ok = ex.status === "answered" && f !== null;
  return {
    explore_id: ex.explore_id,
    query: f?.query ?? ex.query, // 成功取原文；失败为追踪层摘要（展示侧容错）
    text: "", // 回看无逐字思考流（由 model 步骤 text 承载）
    steps: ex.steps.map((s): ExplorationStep | null =>
      s.run_type === "tool_call"
        ? {
            call_id: s.run_id,
            name: s.name ?? "",
            args_summary: typeof s.args === "string" ? s.args : s.args ? JSON.stringify(s.args) : "",
            ok: s.ok,
            run_type: "tool",
            result: toolResultText(s.outputs),
            resultTruncated: toolResultTruncated(s.outputs),
            resultRefs: typeof (s.outputs ?? {}).refs === "number" ? (s.outputs!.refs as number) : undefined,
            resultError: s.error ?? undefined,
          }
        : s.run_type === "model_call"
          ? {
              call_id: s.run_id,
              name: "",
              args_summary: "",
              ok: null,
              run_type: "model",
              text: s.text ?? "",
              toolCalls: s.tool_calls ?? [],
            }
          : null, // validation 等其他类型不在子 agent 区块内渲染
    ).filter((s): s is ExplorationStep => s !== null),
    conclusion: f?.conclusion ?? null,
    ok,
    stepCount: ex.steps.length,
    error: ok ? null : trailFailureMessage(ex.status),
    findings:
      f !== null
        ? {
            items: f.findings.map((it) => ({
              kind: it.kind,
              ref: it.ref,
              pageIdx: it.page_idx,
              quote: it.quote,
              relevance: it.relevance,
            })),
            gaps: f.gaps,
            confidence: f.confidence,
          }
        : null,
  };
}

/** explore_document 工具调用是否缓存命中（结果含 cached: true——无新探索过程，不配对）。 */
function isCachedExplore(step: RunChildToolStep): boolean {
  const raw = step.outputs?.output;
  if (typeof raw !== "string") return false;
  return raw.includes('"cached"') && raw.includes("true");
}

/**
 * children 响应 → 主 agent 流程条目（回看渲染的输入形状）。
 * explore_document 按出现顺序与 explorations 配对；缓存命中的调用跳过配对。
 */
export function runChildrenToAgentFlow(children: RunChildren): AgentFlowStep[] {
  const explorations = children.explorations.map(toExploration);
  let expIdx = 0;
  return children.agent_steps.map((s): AgentFlowStep => {
    if (s.run_type === "model_call") {
      const toolCalls = s.tool_calls ?? [];
      return {
        id: s.run_id,
        kind: "model",
        name: "",
        text: s.text ?? "",
        toolCalls,
        isSubmit: toolCalls.includes(SUBMIT_TOOL),
        args: "",
        result: null,
        resultRefs: null,
        resultTruncated: false,
        error: null,
        ok: null,
        exploration: null,
        exploreCached: false,
      };
    }
    if (s.run_type === "validation") {
      return {
        id: s.run_id,
        kind: "validation",
        name: "",
        text: "",
        toolCalls: [],
        isSubmit: false,
        args: "",
        result: null,
        resultRefs: null,
        resultTruncated: false,
        error: null,
        ok: s.ok,
        exploration: null,
        exploreCached: false,
      };
    }
    const isExplore = s.name === EXPLORE_TOOL;
    let exploration: ExplorationState | null = null;
    let exploreCached = false;
    if (isExplore) {
      exploreCached = isCachedExplore(s);
      if (!exploreCached && expIdx < explorations.length) {
        exploration = explorations[expIdx++];
        exploration.hostCallId = s.run_id;
      }
    }
    return {
      id: s.run_id,
      kind: "tool",
      name: s.name ?? "",
      text: "",
      toolCalls: [],
      isSubmit: false,
      args: typeof s.args === "string" ? s.args : s.args ? JSON.stringify(s.args) : "",
      result: toolResultText(s.outputs) ?? null,
      resultRefs: typeof (s.outputs ?? {}).refs === "number" ? (s.outputs!.refs as number) : null,
      resultTruncated: toolResultTruncated(s.outputs),
      error: s.error ?? null,
      ok: s.ok,
      exploration,
      exploreCached,
    };
  });
}

/** 主流程是否含探索（决定历史消息「探索轨迹」按钮是否值得点开）。 */
export function agentFlowHasExploration(flow: AgentFlowStep[]): boolean {
  return flow.some((s) => s.exploration !== null);
}
