"""端到端演示：图表图像 → 分子检测 → 裁剪 → 分子识别（不经过 Agent function call）。

直接调用三个工具的底层函数（不经 ToolRegistry / Agent），串联真实远程服务：
    detect_molecules  (YOLO 服务   http://127.0.0.1:8015)  → 检测框
    crop_image_regions(本地 PyMuPDF)                        → 子图 blob
    recognize_molecules(MolParser 服务 http://10.154.24.43:8003) → E-SMILES

输入：data/documents/.../images/ 下的真实 MinerU 产物图（论文图表截图）。
输出：终端打印每步结果摘要 + 落盘 data/mol_pipeline_demo/（子图与识别结果 JSON）。

用法：.venv/bin/python scripts/mol_pipeline_demo.py [图像路径]
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx2

from drugpaper.storage.memory import MemoryBlobStore
from drugpaper.tools.crop import crop_image_regions_tool
from drugpaper.tools.mol_detect import molecule_detect_tool
from drugpaper.tools.mol_recognize import molecule_recognize_tool
from drugpaper.tools.protocol import ToolContext

YOLO_URL = "http://127.0.0.1:8015"
MOLPARSER_URL = "http://10.154.24.43:8003"
OUT_DIR = Path("data/mol_pipeline_demo")

DEFAULT_IMAGE = (
    Path("data/documents/default/add53facc553df30")
    / "images"
    / "2663a49ad0438aacbf69aff4ae1e37628b247f13ba2dec5102baccdfc5eb6082.jpg"  # Figure 1 双分子
)

CTX = ToolContext(run_id="run_demo", trace_id="trace_demo", user_id="default")


async def main() -> None:
    image_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_IMAGE
    if not image_path.exists():
        print(f"输入图像不存在：{image_path}")
        sys.exit(1)
    image_bytes = image_path.read_bytes()
    print(f"=== 输入图像：{image_path.name}（{len(image_bytes)} 字节）===")

    blobs = MemoryBlobStore()
    source_ref = await blobs.put(image_bytes, "image/jpeg")

    # ① 检测：YOLO 服务
    detect = molecule_detect_tool(lambda _u: blobs, YOLO_URL)
    det_result = await detect.run(CTX, detect.spec.input_model(blob_ref=source_ref))
    if not det_result.ok:
        print(f"检测失败：{det_result.error}")
        sys.exit(1)
    det = det_result.data
    print(
        f"① 检测：{det['detection_count']} 个分子框（图像 {det['width']}×{det['height']}）"
    )
    for d in det["detections"]:
        print(
            f"   - #{d['index']} {d['class_name']} conf={d['confidence']:.2f} "
            f"bbox={d['bbox_xyxy']}"
        )
    if det["detection_count"] == 0:
        print("未检测到任何分子，链路结束（正常空结果）")
        return

    # ② 裁剪：本地 PyMuPDF
    crop = crop_image_regions_tool(lambda _u: blobs)
    regions = [
        {"bbox": d["bbox_xyxy"], "label": f"mol-{d['index']}"}
        for d in det["detections"]
    ]
    crop_result = await crop.run(
        CTX, crop.spec.input_model(blob_ref=source_ref, regions=regions)
    )
    if not crop_result.ok:
        print(f"裁剪失败：{crop_result.error}")
        sys.exit(1)
    cropped = crop_result.data["regions"]
    print(f"② 裁剪：{len(cropped)} 个子图写回 BlobStore")
    for r in cropped:
        print(f"   - {r['label']} {r['width']}×{r['height']} → {r['blob_ref'][:12]}…")

    # ③ 识别：MolParser 服务
    recognize = molecule_recognize_tool(lambda _u: blobs, MOLPARSER_URL)
    rec_result = await recognize.run(
        CTX,
        recognize.spec.input_model(
            blob_refs=[r["blob_ref"] for r in cropped], rec_only=True
        ),
    )
    if not rec_result.ok:
        print(f"识别失败：{rec_result.error}")
        sys.exit(1)
    rec = rec_result.data
    print(f"③ 识别：{rec['result_count']} 条结果")
    for i, r in enumerate(rec["results"]):
        print(f"   --- 分子 {i + 1} ---")
        print(f"   esmi   : {r['esmi']}")
        print(f"   smi    : {r['smi']}")
        print(f"   markush: {r['markush']}  sru: {r['sru']}")
        print(f"   groups : {r.get('groups', '')}")

    # 落盘展示物：子图 + 汇总 JSON + 检测框叠加标注图
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = {
        "source": str(image_path),
        "detected": det["detection_count"],
        "results": [],
    }
    for r in cropped:
        sub_bytes = await blobs.get(r["blob_ref"])
        (OUT_DIR / f"{r['label']}.jpg").write_bytes(sub_bytes)
        summary["results"].append(
            {
                "label": r["label"],
                "bbox": r["bbox"],
                "blob_ref": r["blob_ref"],
                "esmi": rec["results"][r["index"]]["esmi"],
                "smi": rec["results"][r["index"]]["smi"],
                "markush": rec["results"][r["index"]]["markush"],
                "sru": rec["results"][r["index"]]["sru"],
                "groups": rec["results"][r["index"]].get("groups", ""),
            }
        )
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    _write_annotated(image_path, det)
    print(f"\n=== 展示物已写入 {OUT_DIR}/（{len(cropped)} 个子图 + summary.json + annotated.jpg）===")


def _write_annotated(image_path: Path, det: dict) -> None:
    """在原图上用纯像素操作叠加红色检测框，输出 annotated.jpg（可视化展示物）。

    Pixmap 无 Shape 绘制 API（那是 Document/Page 的），用 samples 直接写像素画框。
    """
    import pymupdf

    pix = pymupdf.Pixmap(image_path.read_bytes())  # type: ignore[no-untyped-call]
    if pix.n != 3 or pix.alpha:  # 非 RGB 无 alpha 的统一转 RGB
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)  # type: ignore[no-untyped-call]
    samples = bytearray(pix.samples)
    w, h, n, stride = pix.width, pix.height, pix.n, pix.stride
    red = (255, 0, 0)

    def put(x: int, y: int) -> None:
        if 0 <= x < w and 0 <= y < h:
            pos = y * stride + x * n
            samples[pos : pos + 3] = bytes(red)

    for d in det["detections"]:
        x0, y0, x1, y1 = (int(v) for v in d["bbox_xyxy"])
        for x in range(max(x0, 0), min(x1 + 1, w)):  # 上、下边
            for t in (0, 1, 2):  # 3 像素粗的框
                put(x, max(y0, 0) + t)
                put(x, min(y1, h - 1) - t)
        for y in range(max(y0, 0), min(y1 + 1, h)):  # 左、右边
            for t in (0, 1, 2):
                put(max(x0, 0) + t, y)
                put(min(x1, w - 1) - t, y)
    out = pymupdf.Pixmap(pymupdf.csRGB, w, h, bytes(samples), False)  # type: ignore[no-untyped-call]
    OUT_DIR.joinpath("annotated.jpg").write_bytes(out.tobytes("jpg"))  # type: ignore[no-untyped-call]


if __name__ == "__main__":
    asyncio.run(main())
