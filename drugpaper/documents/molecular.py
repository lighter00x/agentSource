"""分子流水线编排：检测（YOLO）→ 裁剪（本地）→ 识别（MolParser）→ 树状 JSON 持久化。

设计契约：``docs/design/molecular-pipeline-backend.md``。三个底层 Tool
（``detect_molecules`` / ``crop_image_regions`` / ``recognize_molecules``）已实现并测试；
本模块是**编排与持久化层**，不改动工具本身。

流水线内部直接构建工具实例调 ``tool.run(ctx, input)``（demo 已验证），不经过
``ToolRegistry.invoke``——流水线是宿主后台编排，不是模型发起的调用，无需白名单机制。

失败语义（AGENTS.md §2.4，全部显式）：
- 分子流水线失败**不回滚**文档 ``status=parsed``（解析与分子处理独立）；
- 单图检测失败记录后**继续处理其余图**；单分子识别失败落 ``detect_only`` 不中断同图其余分子；
- 整体 ``failed`` 时已处理的部分结果仍落库（``molecular_result`` 保留 + ``molecular_error`` 记原因）。

树 JSON 契约（设计文档 §4）：``figures[]`` 覆盖 ``merged_images/`` 全部图表（失败占位）；
失败分子字段为 ``null`` 不省键；``molecules[].index`` 在图内连续、按 bbox 顺序（本模块对
检测结果显式重编号，不透传服务端 index）；空图（0 分子）落 ``processed`` 空记录占位。

并发边界（与 ``DocumentService`` 同现状）：进程内 ``_running`` 集合防同文档并发触发，
不做跨进程协调；流水线写库前校验 ``molecular_status == running``——若期间发生重新解析
（重置为 ``none``），本任务的写入全部跳过（旧结果作废，手动 rerun 兜底）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
import orjson

from drugpaper.config.settings import Settings
from drugpaper.documents.service import DocumentError
from drugpaper.domain.ids import new_id
from drugpaper.persistence.db import Database
from drugpaper.persistence.models import DocumentRow
from drugpaper.storage.base import BlobStore, sniff_content_type
from drugpaper.storage.documents import DocumentStore
from drugpaper.tools.crop import crop_image_regions_tool
from drugpaper.tools.mol_detect import molecule_detect_tool
from drugpaper.tools.mol_recognize import molecule_recognize_tool
from drugpaper.tools.protocol import Tool, ToolContext

logger = logging.getLogger(__name__)

MOL_STATUS_NONE = "none"
MOL_STATUS_RUNNING = "running"
MOL_STATUS_DONE = "done"
MOL_STATUS_FAILED = "failed"

STATUS_PARSED = "parsed"

# recognize_molecules 单次请求的输入上限（工具 Schema max_length=16）；超出分批
RECOGNIZE_BATCH_SIZE = 16

# 送检范围：仅合并后保留的图表成图（merged.md 引用的集合；images/ 中间过程文件不送）
FIGURE_PREFIX = "merged_images/"


def utcnow() -> datetime:
    return datetime.now(UTC)


def _collect_figures(parse_result: dict[str, Any] | None) -> list[dict[str, Any]]:
    """取 ``parse_result.files[]`` 中 ``merged_images/`` 的 ``image/*`` 条目，按 path 排序。

    排序后重编号：``index`` = 流水线处理序号（稳定遍历序），``img_path`` 是前端反查 key。
    """
    if not isinstance(parse_result, dict):
        return []
    files = parse_result.get("files")
    if not isinstance(files, list):
        return []
    figures: list[dict[str, Any]] = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        content_type = entry.get("content_type")
        blob_ref = entry.get("blob_ref")
        if not (isinstance(path, str) and isinstance(content_type, str) and isinstance(blob_ref, str)):
            continue
        if not path.startswith(FIGURE_PREFIX) or not content_type.startswith("image/"):
            continue
        figures.append({"path": path, "blob_ref": blob_ref})
    figures.sort(key=lambda f: f["path"])
    for i, fig in enumerate(figures):
        fig["index"] = i
    return figures


def _build_tree(figures: list[dict[str, Any]], finished_at: datetime | None) -> dict[str, Any]:
    """figures 列表 → 树 JSON。进度写库时 figures 为已完成的局部；终态时为全量。"""
    molecule_count = sum(len(f.get("molecules") or []) for f in figures)
    return {
        "version": 1,
        "generated_at": finished_at.isoformat() if finished_at else None,
        "figure_count": len(figures),
        "molecule_count": molecule_count,
        "figures": figures,
    }


def _mol_failed(index: int, detection: dict[str, Any], error: str) -> dict[str, Any]:
    """裁剪失败的分子：仅保留 bbox（设计契约 status=failed）。"""
    return {
        "index": index,
        "bbox": detection["bbox_xyxy"],
        "confidence": detection.get("confidence"),
        "status": "failed",
        "error": error,
        "crop_blob_ref": None,
        "smi": None,
        "esmi": None,
        "markush": None,
        "sru": None,
        "groups": None,
    }


def _mol_detect_only(index: int, detection: dict[str, Any], crop_ref: str, error: str) -> dict[str, Any]:
    """识别失败的分子：有 bbox + 裁剪子图，无结构文本（status=detect_only）。"""
    return {
        "index": index,
        "bbox": detection["bbox_xyxy"],
        "confidence": detection.get("confidence"),
        "status": "detect_only",
        "error": error,
        "crop_blob_ref": crop_ref,
        "smi": None,
        "esmi": None,
        "markush": None,
        "sru": None,
        "groups": None,
    }


def _mol_recognized(
    index: int, detection: dict[str, Any], crop_ref: str, entry: dict[str, Any]
) -> dict[str, Any]:
    """完整识别的分子：结构字段来自识别结果（status=recognized）。"""
    return {
        "index": index,
        "bbox": detection["bbox_xyxy"],
        "confidence": detection.get("confidence"),
        "status": "recognized",
        "error": None,
        "crop_blob_ref": crop_ref,
        "smi": entry.get("smi"),
        "esmi": entry.get("esmi"),
        "markush": entry.get("markush"),
        "sru": entry.get("sru"),
        "groups": entry.get("groups"),
    }


class MolecularService:
    """分子流水线：检测 → 裁剪 → 识别 → 树状 JSON 落 ``documents.molecular_result``。

    与 ``DocumentService`` 同模式：进程内 ``_running`` 集合防同文档并发触发；
    ``Services.aclose()`` 经 ``wait_idle()`` 等待后台任务收尾。
    """

    def __init__(
        self,
        db: Database,
        blobs_for: Callable[[str], BlobStore],
        settings: Settings,
        *,
        documents_for: Callable[[str], DocumentStore | None] | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db
        self.blobs_for = blobs_for
        self.settings = settings
        # 目录视图（非权威）：把每图的分子裁剪子图写入该文档目录下的 molecules/ 子目录，
        # 与 mineru_parse 的产物同层级（documents/{user}/{pdf_sha256[:16]}/molecules/…）。
        self._documents_for = documents_for
        # 仅供测试注入（假 YOLO / MolParser 共用一个 MockTransport，按 URL 分发）；生产不传
        self._transport = transport
        self._running: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    # -------------------------------------------------------------- 配置判定

    def _configured(self) -> bool:
        """YOLO 与 MolParser 都配置了才可运行（两者缺一链条不完整）。"""
        return bool(self.settings.yolo_base_url and self.settings.molparser_base_url)

    def _build_tools(self) -> tuple[Tool, Tool, Tool] | None:
        """按当前配置构建三个工具实例；任一地址为空返回 None（调用方按未配置处理）。"""
        if not self._configured():
            return None
        s = self.settings
        detect = molecule_detect_tool(
            self.blobs_for,
            s.yolo_base_url,
            api_key=s.yolo_api_key or None,
            timeout_s=s.yolo_timeout_s,
            transport=self._transport,
        )
        recognize = molecule_recognize_tool(
            self.blobs_for,
            s.molparser_base_url,
            timeout_s=s.molparser_timeout_s,
            transport=self._transport,
        )
        crop = crop_image_regions_tool(self.blobs_for)
        return detect, crop, recognize

    # -------------------------------------------------------------- 触发

    async def trigger(self, document_id: str, *, user_id: str) -> DocumentRow:
        """自动路径触发（解析成功后由 ``DocumentService._finish`` 回调）。

        跳过条件均静默返回（自动路径不报错）：未 parsed / 服务未配置 / 已在 running。
        """
        row = await self._get(document_id, user_id=user_id)
        if row.status != STATUS_PARSED or not self._configured() or document_id in self._running:
            return row
        await self._mark_running(document_id, user_id=user_id)
        self._spawn(user_id, document_id)
        return await self._get(document_id, user_id=user_id)

    async def rerun(self, document_id: str, *, user_id: str) -> DocumentRow:
        """手动重跑入口（API 202/409 语义在这层）：覆盖旧结果重入 running。"""
        row = await self._get(document_id, user_id=user_id)
        if row.status != STATUS_PARSED:
            raise DocumentError("NOT_PARSED", "文档尚未解析完成，暂不能运行分子流水线", status=409)
        if not self._configured():
            raise DocumentError(
                "MOLECULAR_SERVICES_UNCONFIGURED", "YOLO_URL 或 MOLPARSER_URL 未配置", status=409
            )
        if document_id in self._running:
            raise DocumentError("ALREADY_RUNNING", "该文档的分子流水线正在运行中", status=409)
        await self._mark_running(document_id, user_id=user_id)
        self._spawn(user_id, document_id)
        return await self._get(document_id, user_id=user_id)

    async def _mark_running(self, document_id: str, *, user_id: str) -> None:
        """置 running 并清旧结果（重跑覆盖语义；blob 内容寻址，无孤儿）。"""
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None or row.user_id != user_id:
                raise DocumentError("NOT_FOUND", f"文档不存在：{document_id}", status=404)
            if row.status != STATUS_PARSED:
                raise DocumentError("NOT_PARSED", "文档尚未解析完成", status=409)
            row.molecular_status = MOL_STATUS_RUNNING
            row.molecular_result = None
            row.molecular_error = None
            row.molecular_started_at = utcnow()
            row.molecular_finished_at = None

    def _spawn(self, user_id: str, document_id: str) -> None:
        self._running.add(document_id)
        task = asyncio.create_task(self.run_pipeline(user_id, document_id))
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("分子流水线后台任务异常退出：%s", exc)

    async def wait_idle(self) -> None:
        """等待所有后台流水线任务结束；用于测试和进程关闭。"""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # -------------------------------------------------------------- 查询

    async def result(self, document_id: str, *, user_id: str) -> dict[str, Any]:
        """GET 查询（设计文档 §7 契约）：状态 + 树 + 进度。

        ``none`` → 200 且 ``result=null``；``running`` → 200 局部树 + 进度；终态全量。
        """
        row = await self._get(document_id, user_id=user_id)
        if row.status != STATUS_PARSED:
            message = "文档尚未解析完成，暂不能查询分子结果"
            if row.status == "failed":
                message = f"文档解析失败：{(row.parse_error or '未知错误')[:300]}"
            raise DocumentError("NOT_PARSED", message, status=409)
        tree = row.molecular_result if isinstance(row.molecular_result, dict) else None
        figures_done = 0
        if tree is not None and isinstance(tree.get("figures"), list):
            figures_done = len(tree["figures"])
        figures_total = len(_collect_figures(row.parse_result))
        return {
            "document_id": row.id,
            "molecular_status": row.molecular_status,
            "molecular_error": row.molecular_error,
            "progress": {"figures_done": figures_done, "figures_total": figures_total},
            "result": tree,
        }

    async def _get(self, document_id: str, *, user_id: str) -> DocumentRow:
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None or row.user_id != user_id:
                raise DocumentError("NOT_FOUND", f"文档不存在：{document_id}", status=404)
            return row

    # -------------------------------------------------------------- 编排主体

    async def run_pipeline(self, user_id: str, document_id: str) -> None:
        """每文档一次后台任务；编排级异常全部落状态，不向上抛。"""
        try:
            await self._run_pipeline_inner(user_id, document_id)
        except Exception as exc:  # noqa: BLE001 - 编排级异常必须落到状态里
            logger.error("文档 %s 分子流水线编排异常：%s", document_id, exc)
            await self._fail(user_id, document_id, f"{type(exc).__name__}: {exc}")
        finally:
            self._running.discard(document_id)

    async def _run_pipeline_inner(self, user_id: str, document_id: str) -> None:
        tools = self._build_tools()
        if tools is None:
            # 触发后配置被清空：按未配置处理（显式置 none，不报错）
            await self._write_phase(user_id, document_id, status=MOL_STATUS_NONE, result=None, error=None)
            return
        detect, crop, recognize = tools
        ctx = ToolContext(
            run_id=new_id("molpipe"), trace_id=document_id, user_id=user_id, scope_id=document_id
        )
        row = await self._get(document_id, user_id=user_id)
        figures_src = _collect_figures(row.parse_result)
        # 目录视图定位：与 mineru_parse 同一目录（pdf sha256 前 16 位），分子子图写其 molecules/ 下
        view_doc_id = row.sha256[:16]
        figures: list[dict[str, Any]] = []

        for fig in figures_src:
            record = await self._process_figure(ctx, detect, crop, recognize, fig)
            figures.append(record)
            # 裁剪子图写目录视图（非权威：失败只记 warning，不阻断流水线）
            await self._write_figure_view(user_id, view_doc_id, record)
            # 增量落库：每图一事务覆盖写局部树，前端轮询可见进度
            await self._write_phase(
                user_id, document_id, status=MOL_STATUS_RUNNING, result=_build_tree(figures, None), error=None
            )

        finished_at = utcnow()
        tree = _build_tree(figures, finished_at)
        processed = sum(1 for f in figures if f["status"] == "processed")
        if processed == 0 and figures_src:
            # 全部图失败 → 整体 failed（已处理的部分结果仍落库）
            final_status, final_error = MOL_STATUS_FAILED, "全部图表处理失败"
        else:
            # ≥1 图 processed 或 0 图（空树是显式结果）→ done
            final_status, final_error = MOL_STATUS_DONE, None
        await self._write_phase(user_id, document_id, status=final_status, result=tree, error=final_error)
        # 终态快照写目录视图（调试用本地 JSON；非权威，失败只记 warning）
        await self._write_result_view(user_id, document_id, view_doc_id, final_status, tree, final_error)

    async def _process_figure(
        self,
        ctx: ToolContext,
        detect: Tool,
        crop: Tool,
        recognize: Tool,
        fig: dict[str, Any],
    ) -> dict[str, Any]:
        """单图处理：检测 → 裁剪 → 分批识别；各步失败显式记录，不中断其余图。"""
        record: dict[str, Any] = {
            "index": fig["index"],
            "img_path": fig["path"],
            "blob_ref": fig["blob_ref"],
            "width": None,
            "height": None,
            "status": "processed",
            "molecule_count": 0,
            "error": None,
            "molecules": [],
        }
        # ① 检测
        det_result = await detect.run(ctx, detect.spec.input_model(blob_ref=fig["blob_ref"]))
        if not det_result.ok or det_result.data is None:
            record["status"] = "failed"
            record["error"] = det_result.error or "检测失败（未返回错误信息）"
            return record
        det = det_result.data
        record["width"] = det.get("width")
        record["height"] = det.get("height")
        detections = det.get("detections") or []
        if not detections:
            return record  # 空记录是显式结果（0 分子，processed 占位）

        # ② 裁剪：bbox 顺序即 molecules[].index（显式重编号，不透传服务端 index）
        regions = [{"bbox": d["bbox_xyxy"], "label": f"mol-{i}"} for i, d in enumerate(detections)]
        crop_result = await crop.run(ctx, crop.spec.input_model(blob_ref=fig["blob_ref"], regions=regions))
        molecules: list[dict[str, Any]] = []
        cropped: list[dict[str, Any]] = []
        if crop_result.ok and crop_result.data is not None:
            regions_out = crop_result.data.get("regions")
            if isinstance(regions_out, list):
                cropped = regions_out
        if not crop_result.ok or crop_result.data is None or len(cropped) != len(detections):
            # 裁剪整体失败（一条非法整次失败）/ 结果数与检测数不符（防御）：全分子 failed
            error = crop_result.error or "裁剪失败"
            for i, d in enumerate(detections):
                molecules.append(_mol_failed(i, d, error))
        else:
            # ③ 分批识别：每批 ≤16；批结果按 input_index 对位映射回分子
            crop_refs = [r["blob_ref"] for r in cropped]
            for start in range(0, len(crop_refs), RECOGNIZE_BATCH_SIZE):
                batch_refs = crop_refs[start : start + RECOGNIZE_BATCH_SIZE]
                rec_result = await recognize.run(
                    ctx, recognize.spec.input_model(blob_refs=batch_refs, rec_only=True)
                )
                if rec_result.ok and rec_result.data is not None:
                    by_index = {
                        r["input_index"]: r for r in rec_result.data.get("results", []) if isinstance(r, dict)
                    }
                    batch_error: str | None = None
                else:
                    by_index = {}
                    batch_error = rec_result.error or "识别失败"
                for pos, ref in enumerate(batch_refs):
                    mol_index = start + pos
                    detection = detections[mol_index]
                    entry = by_index.get(pos)
                    if entry is not None:
                        molecules.append(_mol_recognized(mol_index, detection, ref, entry))
                    elif batch_error is not None:
                        molecules.append(
                            _mol_detect_only(mol_index, detection, ref, f"识别失败：{batch_error}")
                        )
                    else:
                        # ok=true 但服务端漏掉了该子图的结果（无对应 input_index 条目）
                        molecules.append(
                            _mol_detect_only(mol_index, detection, ref, "识别失败：服务未返回该子图的结果")
                        )
        record["molecules"] = molecules
        record["molecule_count"] = len(molecules)
        return record

    # -------------------------------------------------------------- 目录视图（非权威）

    async def _write_figure_view(self, user_id: str, view_doc_id: str, record: dict[str, Any]) -> None:
        """把该图的分子裁剪子图写入目录视图 ``molecules/`` 子目录。

        视图与 mineru_parse 产物同层级（``documents/{user}/{pdf_sha256[:16]}/``）：
        文件名 ``{图表文件名去目录}_mol{分子index}.{jpg|png}``——与树里 (figure,
        molecule index) 定位约定一致，看文件名即知所属图。字节从 BlobStore 读回
        （子图是 crop 工具写回的内容寻址对象）。同时向 index.json 追加一条分子
        记录（kind=molecular，含 path → blob_ref 账本）。

        视图是非权威数据（AGENTS.md §2.4 辅助功能）：写入失败只记 warning，
        不影响流水线状态与权威树；删除文档时整目录删除（delete_doc）自动清理。
        """
        if self._documents_for is None or not view_doc_id:
            return
        crops = [
            (m["index"], m["crop_blob_ref"])
            for m in record.get("molecules") or []
            if isinstance(m, dict) and m.get("crop_blob_ref")
        ]
        if not crops:
            return  # 该图无裁剪子图（0 分子 / 检测失败 / 全 failed），无视图可写
        docs = self._documents_for(user_id)
        if docs is None:
            return
        fig_stem = record["img_path"].rsplit("/", 1)[-1]
        fig_stem = fig_stem.rsplit(".", 1)[0]
        blobs = self.blobs_for(user_id)
        entries: list[dict[str, str]] = []
        try:
            for mol_index, ref in crops:
                data = await blobs.get(ref)
                # 扩展名按字节嗅探（树里不存 content_type；流水线默认 jpeg）
                suffix = "png" if sniff_content_type(data) == "image/png" else "jpg"
                rel = f"molecules/{fig_stem}_mol{mol_index}.{suffix}"
                loc = await docs.write(view_doc_id, rel, data)
                entries.append({"path": rel, "blob_ref": ref, "local_path": loc})
            if entries:
                await docs.append_index(
                    view_doc_id,
                    {
                        "kind": "molecular",
                        "figure_index": record["index"],
                        "img_path": record["img_path"],
                        "files": entries,
                    },
                )
        except Exception as exc:  # noqa: BLE001 - 视图非权威，失败只记日志不阻断
            logger.warning(
                "文档 %s 的分子子图目录视图写入失败（图 %s）：%s",
                view_doc_id,
                record["img_path"],
                exc,
                exc_info=True,
            )

    async def _write_result_view(
        self,
        user_id: str,
        document_id: str,
        view_doc_id: str,
        status: str,
        tree: dict[str, Any],
        error: str | None,
    ) -> None:
        """终态快照 ``molecules/result.json``：整棵树 + 状态自包含，供本地调试。

        内容与 ``GET /documents/{id}/molecules`` 响应同构（document_id / status /
        error / result），终态（done 或 failed——failed 的部分结果同样有调试价值）
        写一次；orjson 缩进可读。非权威（权威在 ``documents.molecular_result`` 列），
        写失败只记 warning；重跑覆盖（同路径原子写）。
        """
        if self._documents_for is None or not view_doc_id:
            return
        docs = self._documents_for(user_id)
        if docs is None:
            return
        payload = orjson.dumps(
            {
                "document_id": document_id,
                "molecular_status": status,
                "molecular_error": error,
                "result": tree,
            },
            option=orjson.OPT_INDENT_2,
        )
        try:
            await docs.write(view_doc_id, "molecules/result.json", payload)
        except Exception as exc:  # noqa: BLE001 - 视图非权威，失败只记日志不阻断
            logger.warning("文档 %s 的分子结果快照写入失败：%s", document_id, exc, exc_info=True)

    # -------------------------------------------------------------- 写库

    async def _write_phase(
        self,
        user_id: str,
        document_id: str,
        *,
        status: str,
        result: dict[str, Any] | None,
        error: str | None,
    ) -> bool:
        """流水线唯一的写库入口。

        守卫：仅当 ``molecular_status == running`` 才写——若期间发生重新解析（重置为
        ``none``），本任务的写入全部跳过（旧结果作废，手动 rerun 兜底）。返回是否写入。
        """
        async with self.db.session(user_id) as s:
            row = await s.get(DocumentRow, document_id)
            if row is None:
                logger.warning("文档 %s 已不存在，分子流水线写入跳过", document_id)
                return False
            if row.molecular_status != MOL_STATUS_RUNNING and status != MOL_STATUS_NONE:
                logger.info(
                    "文档 %s 的分子状态已被重置为 %s（可能发生重新解析），流水线写入跳过",
                    document_id,
                    row.molecular_status,
                )
                return False
            row.molecular_status = status
            if result is not None:
                row.molecular_result = result
            if status in (MOL_STATUS_DONE, MOL_STATUS_FAILED, MOL_STATUS_NONE):
                row.molecular_finished_at = utcnow()
            if error is not None:
                row.molecular_error = error
            elif status == MOL_STATUS_DONE:
                row.molecular_error = None
            return True

    async def _fail(self, user_id: str, document_id: str, message: str) -> None:
        """编排级异常：置 failed + 记因；已写入的部分结果（molecular_result）保留。"""
        logger.error("文档 %s 分子流水线失败：%s", document_id, message)
        try:
            async with self.db.session(user_id) as s:
                row = await s.get(DocumentRow, document_id)
                if row is None:
                    return
                if row.molecular_status != MOL_STATUS_RUNNING:
                    return  # 已被重置（重新解析），不覆盖
                row.molecular_status = MOL_STATUS_FAILED
                row.molecular_error = message[:2000]
                row.molecular_finished_at = utcnow()
        except Exception:  # noqa: BLE001 - 状态写入也失败时只能记日志
            logger.exception("写入文档 %s 的分子流水线失败状态时出错", document_id)


__all__ = [
    "MOL_STATUS_DONE",
    "MOL_STATUS_FAILED",
    "MOL_STATUS_NONE",
    "MOL_STATUS_RUNNING",
    "MolecularService",
    "RECOGNIZE_BATCH_SIZE",
    "_collect_figures",
    "utcnow",
]
