// 同一 fixture 验证 Python 与 TypeScript 的合并块编号契约，无需浏览器或测试框架。
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const moduleCache = new Map();
async function moduleUrl(path) {
  if (moduleCache.has(path)) return moduleCache.get(path);
  const input = await readFile(new URL(path, import.meta.url), "utf8");
  let { outputText } = ts.transpileModule(input, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
  for (const match of outputText.matchAll(/from ["']@\/lib\/([^"']+)["']/g)) {
    const target = await moduleUrl(`../src/lib/${match[1]}.ts`);
    outputText = outputText.replace(match[0], `from "${target}"`);
  }
  const url = `data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`;
  moduleCache.set(path, url);
  return url;
}
async function loadTs(path) { return import(await moduleUrl(path)); }
const { parseLayout, formatRef } = await loadTs("../src/lib/layout.ts");
const { buildMoleculeContextNote } = await loadTs("../src/lib/molSummary.ts");
const fixture = JSON.parse(await readFile(new URL("../../tests/fixtures/layout_regions.json", import.meta.url), "utf8"));
const blocks = parseLayout(fixture)[0].para_blocks;
assert.equal(blocks.length, 6);
assert.deepEqual(blocks.map((b) => b.block_index), [0, 2, 3, 4, 5, 6]);
assert.equal(blocks[2].merged_img_path, "merged_images/a.jpg");
assert.equal(blocks[5].merged_img_path, "merged_images/b.jpg");
assert.equal(formatRef("blk:0:4"), "第 1 页 · 区域 4");
const picks = blocks.filter((b) => b.merged_img_path).map((b) => ({ imgPath: b.merged_img_path, page: 0, blockNumber: b.block_index, blockRef: `blk:0:${b.block_index}`, blobRef: b.merged_img_path }));
const byPath = new Map(picks.map((p) => [p.imgPath, { blob_ref: p.blobRef, molecules: [{ index: 0, status: "recognized", smi: p.blockNumber === 3 ? "CCO" : "CCN", esmi: null, markush: false }] }]));
const note = buildMoleculeContextNote(byPath, picks);
assert.match(note, /第 1 页 · 区域 3（内部引用 blk:0:3）[^\n]*CCO/);
assert.match(note, /第 1 页 · 区域 6（内部引用 blk:0:6）[^\n]*CCN/);
assert.match(note, /分子框0（图内编号0），smiles为CCO/);
assert.match(note, /分子框0（图内编号0），smiles为CCN/);
const missing = buildMoleculeContextNote(new Map(), picks);
assert.match(missing, /blk:0:3/);
assert.match(missing, /暂无与该图一致/);
byPath.get(picks[0].imgPath).blob_ref = "stale-image";
const stale = buildMoleculeContextNote(byPath, [picks[0]]);
assert.doesNotMatch(stale, /CCO/);
console.log("layout numbering, image association, context identity and stale-result checks passed");

const { parseToolArgs } = await loadTs("../src/lib/exploration.ts");
const hash = "a".repeat(64);
assert.deepEqual(parseToolArgs(JSON.stringify({ blob_ref: hash })).blobRefs, [hash]);
assert.deepEqual(parseToolArgs(JSON.stringify({ task: { anchor_blob_ref: hash, images: [hash] } })).blobRefs, [hash]);
assert.equal(parseToolArgs(JSON.stringify({ block_ref: "blk:1:2" })).lines[0].value, "第 2 页 · 区域 2");
assert.equal(parseToolArgs(JSON.stringify({ page_number: 2, block_number: 2 })).lines[0].reference, "blk:1:2");
assert.equal(parseToolArgs(JSON.stringify({ pages: [1, 2] })).lines[0].value, "第 2 页、第 3 页");
assert.deepEqual(parseToolArgs(`{"blob_ref":"${hash}","incomplete":`).blobRefs, [hash]);
assert.deepEqual(parseToolArgs(`{"blob_ref":"${hash.slice(0, 20)}`).blobRefs, []);
console.log("visible location mapping and real bare-hash image previews passed");

assert.match(note, /用户可只说分子框号/);
const failedFigure = { blob_ref: picks[0].blobRef, molecules: [{ index: 0, status: "detect_only" }] };
assert.match(buildMoleculeContextNote(new Map([[picks[0].imgPath, failedFigure]]), [picks[0]]), /分子框0（图内编号0），状态detect_only/);

assert.deepEqual(parseToolArgs(`{'blob_ref': '${hash}'}`).blobRefs, [hash]);

const { resultImageRefs } = await loadTs("../src/lib/exploration.ts");
assert.deepEqual(resultImageRefs(`{"ok":true,"data":{"image":{"blob_ref":"${hash}","mime":"image/png"},"context_image":true,"truncated":`), [hash]);
assert.deepEqual(resultImageRefs(`{"blob_ref":"${hash}"}`), []);
const mergedOnly = parseLayout([{page_idx:0,page_size:[100,100],para_blocks:[
  {type:"text",bbox:[0,0,10,10],confirmed_index:0},
  {type:"image_body",bbox:[10,10,30,30],confirmed_index:7,sub_blocks:[{type:"image",bbox:[11,11,12,12],confirmed_index:99}]},
  {type:"text",bbox:[11,11,12,12],confirmed_index:null,belong_to:7}
]}]);
assert.deepEqual(mergedOnly[0].para_blocks.map(b=>b.block_index),[0,7]);

const { blockSubTexts } = await loadTs("../src/lib/layout.ts");
assert.deepEqual(blockSubTexts({caption_text:"Figure 1 title",sub_blocks:[{type:"caption",text:"Figure 1  title"},{type:"footnote",text:"extra note"}]}),[{type:"footnote",text:"extra note"}]);

const { chatFigureFor } = await loadTs("../src/lib/molSummary.ts");
const chart = { blob_ref: "source-image", molecules: [{index: 0}, {index: 1}] };
assert.equal(chatFigureFor([chart], "source-image"), chart);
assert.equal(chatFigureFor([chart], "different-image"), null);
assert.equal(chatFigureFor([chart, {...chart}], "source-image"), null);

const { findMergedTextSource, regionText } = await loadTs("../src/lib/mergedText.ts");
const textCases = JSON.parse(await readFile(new URL("../../tests/fixtures/merged_text_regions.json", import.meta.url), "utf8"));
for (const c of textCases) {
  const pages = parseLayout(c.pages);
  const target = pages.find((p) => p.page_idx === c.target_page).para_blocks.find((b) => b.block_index === c.target_index);
  const original = JSON.stringify(pages);
  const source = findMergedTextSource(target, pages, c.physical_text);
  assert.ok(source, `no source for page ${c.target_page + 1}, region ${c.target_index}`);
  assert.equal(source.page_idx, c.source_page);
  assert.equal(source.block_index, c.source_index);
  assert.equal(JSON.stringify(pages), original, "must not change layout or block identity");
  assert.equal(findMergedTextSource(target, pages, "too short"), null);
  assert.equal(findMergedTextSource(target, pages, "Unrelated paragraph about a completely different subject without matching information whatsoever."), null);
  const duplicate = { ...source, block_index: source.page_idx < target.page_idx ? source.block_index + 100 : target.block_index - 1 };
  // 另一页的相同文本也满足前序位置，必须拒绝歧义。
  const ambiguous = pages.map((p) => p.page_idx === source.page_idx ? { ...p, para_blocks: [...p.para_blocks, duplicate] } : p);
  assert.equal(findMergedTextSource(target, ambiguous, c.physical_text), null);
}
const viewport = { width: 100, height: 200, convertToViewportPoint: (x,y) => [x,200-y] };
const textItems = [
  { str: "inside", transform: [1,0,0,1,10,175], width: 20, height: 10, hasEOL: true },
  { str: "outside", transform: [1,0,0,1,70,175], width: 20, height: 10 },
];
assert.equal(regionText(textItems, viewport, [200,400], [0,0,100,100]), "inside\n");
assert.throws(() => regionText(textItems, viewport, [100,100], [0,0,100,100]), /尺寸不一致/);
console.log("merged text sources: real cross-page/same-page, immutable numbering, ambiguity, short/unrelated and coordinate checks passed");

const { textContextError, textContextKey } = await loadTs("../src/lib/textContext.ts");
const textPick = { document_id: "doc", layout_blob_ref: "a".repeat(64), page: 1, block_number: 0,
  source_page: 0, source_block_number: 13, text: "完整合并段落" };
assert.equal(textContextError([textPick]), null);
assert.equal(textContextKey(textPick), textContextKey({...textPick, page:0,block_number:13}));
assert.notEqual(textContextKey(textPick), textContextKey({...textPick,layout_blob_ref:"b".repeat(64)}));
assert.match(textContextError(Array(17).fill(textPick)), /16/);
assert.match(textContextError([{...textPick,text:" "}]), /没有/);
assert.match(textContextError([{...textPick,text:"x".repeat(32001)}]), /32000/);
assert.equal(textContextError([{...textPick,text:"x".repeat(32000)}]), null);
console.log("text attachment identity, merged-source deduplication and explicit budgets passed");

// 图表分类必须对应当前合并区域与图像版本，复用结果不能串到历史区域。
const { classificationLabel, matchingClassification, currentClassificationDetail } = await loadTs("../src/lib/figureClassification.ts");
const classificationCase = JSON.parse(await readFile(new URL("../../docs/validation/figure-classification-2026-12-11.json", import.meta.url), "utf8")).results[0];
const classificationItem = { block_ref: classificationCase.source.block_ref, source_image_blob_ref: classificationCase.source.source_image_blob_ref,
  classification_id: classificationCase.classification_id, status: "succeeded" };
const classificationPage = { job_id: "current-job", layout_blob_ref: classificationCase.source.layout_blob_ref, items: [classificationItem] };
const classificationSource = { ...classificationCase.source, job_id: "current-job" };
const classificationDetail = { ...classificationCase, is_current: true, current_sources: [classificationSource], current_sources_truncated: false };
const identity = [classificationSource.layout_blob_ref, classificationSource.block_ref, classificationSource.source_image_blob_ref];
assert.equal(matchingClassification(classificationPage, ...identity), classificationItem);
assert.equal(matchingClassification(classificationPage, "old-layout", ...identity.slice(1)), null);
assert.equal(matchingClassification(classificationPage, identity[0], "blk:0:999", identity[2]), null);
assert.equal(matchingClassification(classificationPage, identity[0], identity[1], "other-image"), null);
assert.equal(matchingClassification({ ...classificationPage, items: [classificationItem, classificationItem] }, ...identity), null);
assert.equal(currentClassificationDetail(classificationDetail, classificationPage, classificationItem, ...identity), true);
assert.equal(currentClassificationDetail({ ...classificationDetail, is_current: false }, classificationPage, classificationItem, ...identity), false);
assert.equal(currentClassificationDetail({ ...classificationDetail, current_sources: [{ ...classificationSource, job_id: "old-job" }] }, classificationPage, classificationItem, ...identity), false);
assert.equal(currentClassificationDetail({ ...classificationDetail, current_sources_truncated: true }, classificationPage, classificationItem, identity[0], identity[1], "other-image"), false);
assert.equal(classificationLabel(null), "暂无法确定类型");
assert.equal(classificationLabel("Other"), "其他类型");
assert.equal(classificationLabel("Synthetic_Scheme_Multi"), "多路线合成图");
console.log("figure classification: current region/image/layout/job identity, duplicate rejection and uncertain/Other labels passed");
