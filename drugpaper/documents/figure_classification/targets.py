from __future__ import annotations

import hashlib
import json
from typing import Any

from drugpaper.documents.figure_classification.schemas import ClassificationError
from drugpaper.documents.layout import indexed_blocks


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def caption_for(block: dict[str, Any]) -> str:
    texts: list[str] = []
    for key in ("text", "caption_text", "footnote_text"):
        if isinstance(block.get(key), str):
            texts.append(block[key])
    for key in ("img_caption", "table_caption", "img_footnote", "table_footnote", "sub_blocks"):
        for sub in block.get(key) or []:
            if not isinstance(sub, dict):
                continue
            if key == "sub_blocks" and not str(sub.get("type", "")).endswith(("caption", "footnote")):
                continue
            if isinstance(sub.get("text"), str):
                texts.append(sub["text"])
    # Deterministic, bounded input. Hash the exact string actually sent to the model.
    return "\n".join(dict.fromkeys(t.strip() for t in texts if t.strip()))[:12000]


def collect_targets(raw: bytes, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        pages = json.loads(raw)
        if isinstance(pages, dict):
            pages = pages.get("pdf_info")
        if not isinstance(pages, list) or not pages:
            raise ValueError("layout must contain pages")
        index: dict[str, dict[str, Any]] = {}
        for entry in files:
            path = entry.get("path")
            if isinstance(path, str):
                if path in index:
                    raise ValueError("duplicate parse asset path")
                index[path] = entry
        targets = []
        seen = set()
        for fallback, page in enumerate(pages):
            if not isinstance(page, dict):
                raise ValueError("invalid layout page")
            page_idx = page.get("page_idx", fallback)
            if (
                not isinstance(page_idx, int)
                or isinstance(page_idx, bool)
                or page_idx < 0
                or page_idx in seen
            ):
                raise ValueError("invalid/duplicate page index")
            seen.add(page_idx)
            for number, block in indexed_blocks(page):
                if block["type"] not in ("image_body", "table_body"):
                    continue
                path = block.get("merged_img_path") or block.get("img_path")
                error = None
                if not block.get("merged_img_path"):
                    merged_from = block.get("merged_from") or []
                    children = [
                        s for s in block.get("sub_blocks") or [] if isinstance(s, dict) and s.get("img_path")
                    ]
                    if len(merged_from) > 1 or len(children) > 1:
                        error = "MERGED_IMAGE_MISSING"
                    elif not isinstance(path, str) or (children and children[0].get("img_path") != path):
                        error = "SOURCE_AMBIGUOUS"
                asset = index.get(path, {}) if isinstance(path, str) else {}
                ref = asset.get("blob_ref")
                if not error and (
                    not isinstance(ref, str)
                    or len(ref) != 64
                    or not str(asset.get("content_type", "")).startswith("image/")
                ):
                    error = "MERGED_IMAGE_MISSING"
                targets.append(
                    {
                        "block_ref": f"blk:{page_idx}:{number}",
                        "page_number": page_idx + 1,
                        "block_number": number,
                        "img_path": path,
                        "source_image_blob_ref": ref,
                        "caption": caption_for(block),
                        "source_error": error,
                    }
                )
        if len(targets) > 10000:
            raise ValueError("more than 10000 targets")
        return targets
    except (ValueError, TypeError, KeyError) as exc:
        raise ClassificationError("INVALID_LAYOUT", str(exc), 422) from exc
