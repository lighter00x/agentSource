"""Link OXR structure blocks to the document's existing molecule catalog."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from drugpaper.documents.figure_classification.targets import digest

Box = tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]
MIN_IOU = 0.70


class OxrBlock(BaseModel):
    idx: Annotated[int, Field(ge=0)]
    type: str
    bbox: Box | None = None
    content: str | None = None
    format: str | None = None


class OxrImageSize(BaseModel):
    w: Annotated[int, Field(gt=0)]
    h: Annotated[int, Field(gt=0)]


class OxrPage(BaseModel):
    page_size: OxrImageSize
    blocks: Annotated[list[OxrBlock], Field(max_length=2000)]
    page_num: int | None = None
    merge_content_from_pre_page: bool | None = None

    @model_validator(mode="after")
    def validate_blocks(self) -> OxrPage:
        if len({block.idx for block in self.blocks}) != len(self.blocks):
            raise ValueError("OXR block indexes must be unique")
        if sum(len(block.content or "") for block in self.blocks) > 1_000_000:
            raise ValueError("OXR block content exceeds the image result size limit")
        return self


class OxrImageResult(BaseModel):
    pages: Annotated[list[OxrPage], Field(min_length=1, max_length=1)]


class SarMoleculeLink(BaseModel):
    oxr_block_idx: int
    molecule_index: int | None = None
    status: Literal["matched", "unmatched", "ambiguous"]


class SarMoleculeLinks(BaseModel):
    status: Literal["ready", "catalog_unavailable", "size_mismatch", "stale"]
    links: list[SarMoleculeLink] = Field(default_factory=list)


def find_catalog(tree: dict[str, Any] | None, image_ref: str, image_path: str) -> dict[str, Any] | None:
    figures = [
        figure
        for figure in (tree or {}).get("figures", [])
        if figure.get("blob_ref") == image_ref and figure.get("img_path") == image_path
    ]
    return figures[0] if len(figures) == 1 and figures[0].get("width") and figures[0].get("height") else None


def catalog_fingerprint(catalog: dict[str, Any] | None) -> str | None:
    if catalog is None:
        return None
    boxes = sorted((m["index"], m["bbox"]) for m in catalog["molecules"])
    return digest([catalog["width"], catalog["height"], boxes])


def _iou(a: Box, b: Box) -> float:
    aw, ah = a[2] - a[0], a[3] - a[1]
    bw, bh = b[2] - b[0], b[3] - b[1]
    if min(aw, ah, bw, bh) <= 0:
        return 0.0
    intersection = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return intersection / (aw * ah + bw * bh - intersection)


def match_molecules(oxr: OxrImageResult, catalog: dict[str, Any] | None) -> SarMoleculeLinks:
    if catalog is None:
        return SarMoleculeLinks(status="catalog_unavailable")
    page = oxr.pages[0]
    if (page.page_size.w, page.page_size.h) != (catalog["width"], catalog["height"]):
        return SarMoleculeLinks(status="size_mismatch")
    candidates: dict[int, list[int]] = {}
    for block in page.blocks:
        if block.type != "Chemical Structure":
            continue
        candidates[block.idx] = [
            molecule["index"]
            for molecule in catalog["molecules"]
            if block.bbox is not None and _iou(block.bbox, molecule["bbox"]) >= MIN_IOU
        ]
    usages = Counter(index for indexes in candidates.values() for index in indexes)
    links = []
    for block_idx, indexes in sorted(candidates.items()):
        if len(indexes) == 1 and usages[indexes[0]] == 1:
            links.append(
                SarMoleculeLink(oxr_block_idx=block_idx, molecule_index=indexes[0], status="matched")
            )
        else:
            links.append(
                SarMoleculeLink(oxr_block_idx=block_idx, status="ambiguous" if indexes else "unmatched")
            )
    return SarMoleculeLinks(status="ready", links=links)


def unify_content_list(
    oxr: OxrImageResult, catalog: dict[str, Any] | None, links: SarMoleculeLinks
) -> OxrImageResult | None:
    if catalog is None or links.status != "ready":
        return None
    page = oxr.pages[0]
    by_index: dict[int, Box] = {m["index"]: tuple(m["bbox"]) for m in catalog["molecules"]}
    matched = {link.oxr_block_idx: link.molecule_index for link in links.links if link.status == "matched"}
    next_index = max(by_index, default=-1) + 1
    blocks = []
    for block in page.blocks:
        if block.type == "Chemical Structure":
            index = matched.get(block.idx)
            if index is not None:
                blocks.append(block.model_copy(update={"idx": index, "bbox": by_index[index]}))
        else:
            blocks.append(block.model_copy(update={"idx": next_index}))
            next_index += 1
    return OxrImageResult(pages=[page.model_copy(update={"blocks": blocks})])
