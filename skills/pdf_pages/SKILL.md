---
name: pdf_pages
description: 将 PDF 指定页渲染为 JPG，或将 1–4 页拼成最大 2×2 缩略图。
---

## 何时使用

需要查看或交付 PDF 页面图像，或需要多页缩略图总览时使用。

## 何时不用

不用于提取 PDF 文本、编辑 PDF 或处理非 PDF 文件。

## 输入

`pdf_blob_ref` 是 BlobStore 中 PDF 的 SHA-256 引用；`operation` 取 `render_pages` 或 `stitch_pages`；`pages` 为 1 起始页码且不重复。`render_pages` 最多 32 页；`stitch_pages` 最多 4 页，按最多 2×2 网格拼接。

## 输出

`pdf_page_images` Artifact。渲染时返回每页 JPEG 的 `blob_ref`、宽高和字节数；拼接时返回单张 `sheet` 及 `columns`/`rows`。图片通过 `/api/v1/blobs/{ref}` 读取。

## 代价与限制

仅用本地 PyMuPDF 渲染，不调用模型。大 PDF 应分批渲染；加密或损坏的 PDF 会显式失败。
