# pdf_pages 用法

## 获取 pdf_blob_ref

宿主或调用方先把 PDF 写入 BlobStore（内容寻址）。`pdf_blob_ref` 是该文件内容的
SHA-256（64 位小写十六进制），与 `LocalFsBlobStore.put()` 的返回值一致。

## 渲染页面

```json
{
  "pdf_blob_ref": "…64 位 SHA-256…",
  "operation": "render_pages",
  "pages": [1, 3],
  "dpi": 150,
  "max_side_px": 1600
}
```

返回的 `pages` 数组保持输入页码顺序，每项包含 `blob_ref`、`width`、`height`、
`bytes`。图片以 JPEG 存储，可通过 `GET /api/v1/blobs/{blob_ref}` 读取。

## 拼接缩略图

```json
{
  "pdf_blob_ref": "…64 位 SHA-256…",
  "operation": "stitch_pages",
  "pages": [1, 2, 3, 4],
  "dpi": 96,
  "max_side_px": 1200,
  "gap_px": 8
}
```

1 页输出 1×1，2 页输出 2×1，3–4 页输出 2×2；空白格保持白色。所有页面使用同一
缩放比例，`max_side_px` 限制单页最长边。输出在 `sheet` 中，包含 `columns` 与
`rows`。

## 限制

- 页码从 1 开始且不能重复。
- `render_pages` 单次最多 32 页，`stitch_pages` 单次最多 4 页。
- 加密 PDF、非 PDF 输入和越界页码都会显式失败，不会返回部分成功结果。
