// 与后端 Pydantic 模型一一对应的 TypeScript 类型。
// 字段来源：drugpaper/conversations/service.py、documents/service.py、api/blobs.py。

export type DocumentStatus = "uploaded" | "parsing" | "parsed" | "failed";
export type IndexStatus = "none" | "indexing" | "indexed" | "failed";
export type MessageStatus = "pending" | "complete" | "error" | "cancelled";
export type StopReason = "answered" | "budget_exhausted" | "error" | "validation_failed";

// single_route_extraction 2.0/2.1; graph facts are read only from persisted route.
export interface RouteAssemblyNote { issue: string; reason: string; evidence_refs: string[] }
export type RouteValue = { kind: "text"; text: string } | { kind: "molecule"; smiles: string | null; esmiles?: string; molecule_index?: number | null; catalog_ref?: string | null }
  | { kind: "unresolved"; reason: string };
export interface RouteMember {
  assembly_note?: RouteAssemblyNote;
  variant_id: string;
  reference: string;
  scaffold: { smiles: string | null; esmiles?: string; molecule_index?: number | null };
  indexed?: boolean;
  substituents: Record<string, RouteValue>;
  positions: Record<string, string>;
  complete_smiles: string | null;
  assembly_status: string;
  assembly_result_ref: string | null;
  assembly_diagnostics: { code: string; message: string }[];
}
export interface RouteNode {
  assembly_note?: RouteAssemblyNote;
  kind: "concrete" | "generic" | "reference_only" | "unresolved";
  references: string[];
  description: string;
  smiles: string | null;
  esmiles?: string;
  molecule_index?: number | null;
  indexed?: boolean;
  groups?: RouteMember[];
}
export interface RouteStep {
  reactants: string[];
  products: string[];
  label: string | null;
  display_order: number;
  relation_kind: "reaction" | "optimization" | "unspecified";
  direction?: "forward" | "reversible" | "unknown";
  conditions_status: "reported" | "not_reported" | "unreadable";
  conditions: { label: string | null; text: string }[];
}
export interface FinalRoute { nodes: Record<string, RouteNode>; steps: Record<string, RouteStep> }
export interface RouteResultPage {
  status: "ready" | "not_found" | "not_ready" | "stale" | "structure_only" | "needs_review" | "unsupported" | "working" | "invalid_structure";
  source: { document_id: string; block_ref: string; layout_blob_ref: string; source_image_blob_ref: string; parse_generation: number };
  artifact_id: string | null;
  payload_sha256?: string;
  historical?: boolean;
  preview?: { representation: "indexed"; schema_version: string; file_id: string; file_version: number; file_sha256: string; route: unknown } | null;
  progress?: { phase: string; status: string; structure_approved: boolean; structure_reviews: number; format_checks: number; error: string | null; hydration_members: Record<string, number> };
  created_at?: string;
  result: null | {
    schema_version: string;
    representation: "inline_smiles";
    status: string;
    file_id: string;
    file_version: number;
    file_sha256: string;
    chemical_content_reviewed: boolean;
    route: FinalRoute;
  };
}

export interface ErrorBody {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export interface Citation {
  ref: string;
  quote: string | null;
}

export interface TextContext {
  document_id: string;
  layout_blob_ref: string;
  page: number;
  block_number: number;
  source_page: number;
  source_block_number: number;
  text: string;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  image_blob_refs: string[];
  text_contexts?: TextContext[];
  citations: Citation[];
  run_id: string | null;
  status: MessageStatus;
  error: string | null;
  created_at: string | null;
}

export interface Conversation {
  id: string;
  workspace_id: string | null;
  title: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface WorkspaceDocumentSummary {
  id: string;
  filename: string;
  status: DocumentStatus;
  index_status: IndexStatus;
  index_error: string | null;
  parse_error: string | null;
  page_count: number | null;
  molecular_status: MolecularStatus;
  molecular_error: string | null;
}

export interface Workspace {
  id: string;
  document_id: string;
  title: string;
  conversation_count: number;
  created_at: string | null;
  updated_at: string | null;
  document?: WorkspaceDocumentSummary;
  conversations?: Conversation[];
}

export interface Document {
  id: string;
  filename: string;
  sha256: string;
  bytes: number;
  page_count: number | null;
  status: DocumentStatus;
  parse_task_id: string | null;
  parse_error: string | null;
  molecular_status: MolecularStatus; // GET /documents 的 to_dict 已含（前端轮询驱动分子层）
  molecular_error: string | null;
  created_at: string | null;
  updated_at: string | null;
  parsed_at: string | null;
  parse_result?: Record<string, unknown> | null;
}

export interface UploadedBlob {
  blob_ref: string;
  bytes: number;
  content_type: string;
  url: string;
}

// ---------------- 文档查看器（GET /documents/{id}/viewer，来源 documents/service.py viewer_manifest）

export interface ViewerFile {
  blob_ref: string;
  url: string; // "/api/v1/blobs/{ref}"
  bytes: number;
  content_type: string;
}

export interface DocumentViewer {
  document_id: string;
  status: "parsed";
  page_count: number | null; // 老数据可能 null，以 pdf.js numPages 为准
  pdf: { merged: ViewerFile | null; origin: ViewerFile | null };
  layout_json: ViewerFile | null; // 点击提取数据源（后端保证 parsed 时非空）
  assets: Record<string, ViewerFile>; // "images/<…>.jpg" 与 "merged_images/<…>.jpg" → 文件
}

// ---------------- layout.json（MinerU 版面块结构，前端规划 §3；字段宽松、未知类型容错）

export interface LayoutBlock {
  /** 页内 confirmed_index，旧格式回退原始 para_blocks 索引；0-based，过滤不重排。 */
  block_index: number;
  type: string; // title|text|list|image_body|table_body|…
  bbox: [number, number, number, number]; // PDF 点、左上原点（与 merged.pdf MediaBox 同坐标系）
  page_idx: number;
  text?: string; // 文本类块的 OCR 结果（混 LaTeX 片段）
  title_level?: number;
  img_path?: string; // 回退路径（指向 images/ 中间产物）
  merged_img_path?: string; // 首选路径（成图，指向 merged_images/）
  caption_text?: string;
  footnote_text?: string;
  sub_blocks?: Array<{ type: string; text?: string }>;
}

export interface LayoutPage {
  page_idx: number;
  page_size: [number, number]; // 与 merged.pdf MediaBox 同源
  para_blocks: LayoutBlock[];
}

export interface Usage {
  input_tokens: number;
  output_tokens: number;
  image_count: number;
}

// ---------------- 分子流水线（GET /documents/{id}/molecules，来源 documents/molecular.py）

export type MolecularStatus = "none" | "running" | "done" | "failed";

/** 单分子：三态 + 结构字段（后端契约：失败字段为 null 不省键）。 */
export interface MoleculeInfo {
  index: number; // 图内按 bbox 顺序从 0
  bbox: [number, number, number, number]; // 像素，左上原点，对检测图（= BlockPopup 显示的图）
  confidence: number | null;
  status: "recognized" | "detect_only" | "failed";
  error: string | null;
  crop_blob_ref: string | null;
  smi: string | null; // recognized 时理论可为 null（后端只保证 esmi 链非空）→ 摘要取 smi ?? esmi
  esmi: string | null; // E-SMILES："骨架<sep>标注"，含 Markush 变量
  markush: boolean | null;
  sru: boolean | null;
  groups: string | null;
}

/** 单图（figures[] 覆盖全部 merged_images/ 图表一张不漏；0 分子与失败都是显式记录）。 */
export interface MolecularFigure {
  index: number; // 流水线处理序号
  img_path: string; // "merged_images/<…>.jpg" —— 前端反查 key（与 layout 块 merged_img_path 同集合）
  blob_ref: string;
  width: number | null; // 检测失败图 / 未检出为 null
  height: number | null;
  status: "processed" | "failed";
  molecule_count: number;
  error: string | null;
  molecules: MoleculeInfo[];
}

export interface MolecularTree {
  version: number;
  generated_at: string | null;
  figure_count: number;
  molecule_count: number;
  figures: MolecularFigure[];
}

/** GET /documents/{id}/molecules 响应：none → result=null；running → 局部树 + progress。 */
export interface DocumentMolecules {
  document_id: string;
  molecular_status: MolecularStatus;
  molecular_error: string | null;
  progress: { figures_done: number; figures_total: number };
  result: MolecularTree | null;
}

// ---------------- SSE 事件（POST /conversations/{id}/messages + Accept: text/event-stream）

export interface SseMessageStart {
  user_message_id: string;
  assistant_message_id: string;
  run_id: string;
}
export interface SseToken {
  delta: string;
}
export interface SseToolStart {
  call_id: string;
  name: string;
  args_summary: string;
}
export interface SseToolEnd {
  call_id: string;
  name: string;
  ok: boolean;
  refs_count: number;
}
export interface SseMessageEnd {
  assistant_message: Message;
  citations: Citation[];
  usage: Usage;
  stop_reason: string;
}
export interface SseError {
  message: string;
  run_id: string;
}

// ---------------- 探索子 agent SSE 事件（explore.*；来源 api/conversations.py _QueueStreamCallback）

export interface SseExploreStart {
  explore_id: string;
  query: string;
}
export interface SseExploreToken {
  explore_id: string;
  delta: string; // 子 agent 中间思考文本增量
}
export interface SseExploreToolStart {
  explore_id: string;
  call_id: string;
  name: string;
  args_summary: string; // 后端 500 字截断（blob_ref 必须完整：前端解析参数 + 图像缩略）
}
export interface SseExploreToolEnd {
  explore_id: string;
  call_id: string;
  name: string;
  ok: boolean;
  refs_count: number;
}
export interface SseExploreEnd {
  explore_id: string;
  ok: boolean;
  steps: number; // runtime 总步数（含模型轮）
  conclusion: string; // 失败时为 ""（前端归一 null）
  error?: string; // 条件键：仅失败时后端才写该键
}

export type SseEvent =
  | { event: "message.start"; data: SseMessageStart }
  | { event: "token"; data: SseToken }
  | { event: "tool.start"; data: SseToolStart }
  | { event: "tool.end"; data: SseToolEnd }
  | { event: "explore.start"; data: SseExploreStart }
  | { event: "explore.token"; data: SseExploreToken }
  | { event: "explore.tool.start"; data: SseExploreToolStart }
  | { event: "explore.tool.end"; data: SseExploreToolEnd }
  | { event: "explore.end"; data: SseExploreEnd }
  | { event: "message.end"; data: SseMessageEnd }
  | { event: "error"; data: SseError }
  | { event: "done"; data: Record<string, never> };

// ---------------- 探索子运行回看（GET /runs/{run_id}/children，来源 api/agents.py）

/** 工具子行步骤：{run_id, run_type, name, args, ok, error, started_at, outputs}。
 * outputs = {output（结果文本，追踪层 200 字摘要）, refs（数量）, truncated（工具层截断标志）}。 */
export interface RunChildToolStep {
  run_id: string;
  run_type: "tool_call";
  name: string | null; // DbTracer 写的 component（工具名）
  args: Record<string, unknown> | string | null;
  ok: boolean | null;
  error: string | null; // 工具失败原因（成功为 null）
  started_at: string | null;
  outputs: Record<string, unknown> | null;
}

/** 模型子行步骤：{run_id, run_type, text, tool_calls, started_at}。
 * text 是 200 字摘要（可能为空——纯 tool call 响应）；tool_calls 为该轮发起的工具名（含 submit_answer）。 */
export interface RunChildModelStep {
  run_id: string;
  run_type: "model_call";
  text: string | null;
  tool_calls: string[];
  started_at: string | null;
}

/** 校验子行步骤（submit_answer 之后）：{run_id, run_type, ok, started_at}。 */
export interface RunChildValidationStep {
  run_id: string;
  run_type: "validation";
  ok: boolean | null;
  started_at: string | null;
}

export type RunChildStep = RunChildToolStep | RunChildModelStep | RunChildValidationStep;

/** ExploreFindings.findings[] 项（documents/explorer.py ExploreFinding）。 */
export interface ExploreFindingItem {
  kind: string; // "text" | "figure" | "page" | "molecule" | "route"
  ref: string; // seg_* | blk:{p}:{i} | page:{n} | blob_ref | artifact_id
  page_idx: number | null;
  quote: string | null;
  relevance: string;
  source_object_id?: string | null;
  source_pointer?: string | null;
  source_payload_sha256?: string | null;
}

/** explorer 子 agent 的结构化结论（documents/explorer.py ExploreFindings）。 */
export interface ExploreFindings {
  query: string;
  findings: ExploreFindingItem[];
  conclusion: string;
  gaps: string[];
  confidence: string; // "high" | "medium" | "low"
}

/** 单次探索（explorer 子 run 行）。 */
export interface RunExploration {
  explore_id: string; // outputs.explore_id，兜底 f"explore-{run_id}-{index}"
  query: string; // 成功=findings.query 原文；失败=inputs.user_input 摘要（截断形态）
  status: string; // stop_reason 原文：answered / budget_exhausted / error / validation_failed / running…
  steps: RunChildStep[]; // 按 started_at 排序的全量子行
  findings: ExploreFindings | null; // 失败为 null（成功为直写子 run 行的完整原文）
}

export interface RunChildren {
  run_id: string;
  /** 主 agent 的模型轮与工具调用（含 explore_document；explorer 子 run 行不在其中）。 */
  agent_steps: RunChildStep[];
  explorations: RunExploration[]; // 无探索或已清理 → []
}


// 合并图表分类，来源 documents/figure_classification/{schemas,service}.py。
export type FigureCategory =
  | "Synthetic_Scheme_Single" | "Synthetic_Scheme_Multi" | "SAR_Table" | "Reported_Structures"
  | "Molecular_Docking" | "PROTAC_Architecture" | "Metabolic_Pathway" | "Pharmacophore_Model"
  | "Property_Plot" | "Other";

export interface FigureClassificationItem {
  block_ref: string;
  source_image_blob_ref: string | null;
  classification_id: string | null;
  status: "pending" | "running" | "succeeded" | "failed" | "cancelled" | "stale";
  error: string | null;
  primary_category: FigureCategory | null;
  category_id: number | null;
  decision: "classified" | "uncertain" | null;
  review_required: boolean | null;
}

export interface FigureClassificationPage {
  no_full_job?: boolean;
  job_id?: string;
  layout_blob_ref?: string;
  status?: string;
  items: FigureClassificationItem[];
}

export interface FigureClassificationSource {
  block_ref: string;
  layout_blob_ref: string;
  source_image_blob_ref: string;
  job_id: string;
}

export interface FigureClassificationDetail {
  classification_id: string;
  is_current: boolean;
  current_sources: FigureClassificationSource[];
  current_sources_truncated: boolean;
  review_required: boolean;
  review_reasons: string[];
  output: {
    decision: "classified" | "uncertain";
    primary_category: FigureCategory | null;
    secondary_categories: FigureCategory[];
    mixed_content: boolean;
    confidence: number;
    visual_evidence: string[];
    caption_evidence: string[];
    ambiguities: string[];
    image_quality: "adequate" | "limited" | "unreadable";
  };
}
