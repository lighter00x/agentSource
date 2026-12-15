#!/usr/bin/env python3
"""OXR 文档解析服务调用示例（同步 + 异步），含全部可选参数说明。

======================================================================
一、接口地址
======================================================================
默认服务地址（宿主机局域网 IP，可用 --base-url 或环境变量 OXR_BASE_URL 覆盖）：
    http://10.154.24.43:28600

    POST /v1/parse/sync        同步解析（阻塞直到完成，直接返回完整结果）
    POST /v1/parse/async       异步提交（立即返回 task_id）
    POST /v1/parse/async_check 异步查询（按 task_id 查询状态/结果）
    GET  /docs                 OpenAPI 文档
    GET  /demo                 可视化 Demo 页面

======================================================================
二、接口公共参数（采用 multipart/form-data 提交）
======================================================================
file            必填  待解析文件（图片：png/jpg/jpeg/bmp/tif/tiff/webp；文档：pdf）
api_key         必填  鉴权占位字段，当前填 dummy 即可
output_formats  可选  可重复传多个，支持：markdown、json；默认同时返回两种
                      curl 示例：-F output_formats=markdown -F output_formats=json
                      不支持 zip 打包输出（开源版未实现）

feature_config  可选  JSON 对象字符串，控制功能开关：
                      keep_header_footer: bool，默认 false
                          false: 页眉/页脚（Page-header/Page-footer）会被过滤
                          true : 保留页眉/页脚到最终结果
                      其它 bool 字段会被接受但忽略并返回 warning

extra           可选  JSON 对象字符串，控制 OXR 模型生成参数：
                      temperature:       0.0 ~ 2.0，默认 0.0
                      top_p:             0.0 ~ 1.0，默认 1.0
                      repetition_penalty: > 0，默认 1.0
                      例如：{"temperature": 0.0, "top_p": 1.0, "repetition_penalty": 1.0}

element_formats 可选  JSON 对象字符串，控制各元素输出格式：
                      image:   url | base64 | none     默认 url（file 不支持）
                      formula: latex                   默认 latex（唯一支持值）
                      table:   html | markdown         默认 html（image 不支持）
                      cs:      smiles | image          默认 smiles（化学结构输出 SMILES 或裁剪图）
                      例如：{"image": "url", "formula": "latex",
                             "table": "html", "cs": "smiles"}

======================================================================
三、异步接口额外参数
======================================================================
task_id         必填  /v1/parse/async 返回的 data.task_id
api_key         必填  同上
异步状态 data.status：queuing -> processing -> success / failed
异步成功后返回结构与本示例中整理后的同步响应一致。

======================================================================
四、返回结果
======================================================================
接口返回 JSON（不会直接生成文件）：
    code / message / warnings / data
    data.task_id
    data.error
    data.result.file_name
    data.result.outputs.markdown            完整 Markdown 字符串
    data.result.outputs.json.pages[]        结构化页面结果
        page_num / page_size / merge_content_from_pre_page / blocks[]
        block: idx / type / bbox / content / format
    data.metadata                            page_num / file_type / processing_time_ms
                                             / debug_timing / debug_stats 等

本脚本额外按文件、按调用方式分别保存到输出目录：
    <out-root>/<文件名>/sync/{response.json,markdown.md,content.json,metadata.json}
    <out-root>/<文件名>/async/{response.json,markdown.md,content.json,metadata.json}

======================================================================
五、常用命令示例
======================================================================
    # 默认使用 /home/xq/projects/vllm0251/data 下示例图，同步 + 异步都跑
    python3 /home/xq/projects/vllm0251/scripts/example_oxr_client.py

    # 只跑同步 / 只跑异步
    python3 .../example_oxr_client.py --mode sync
    python3 .../example_oxr_client.py --mode async

    # 指定单个文件、服务地址和输出目录
    python3 .../example_oxr_client.py \
        /home/xq/projects/vllm0251/data/ScreenShot_2026-12-14_112242_151.png \
        --base-url http://10.154.24.43:28600 \
        --out-dir /home/xq/projects/vllm0251/data/client_results

    # 功能开关 + 元素格式
    python3 .../example_oxr_client.py --mode sync \
        --keep-header-footer \
        --table-format markdown \
        --cs-format smiles \
        --image-format none

    # 模型参数
    python3 .../example_oxr_client.py --mode async \
        --temperature 0.0 --top-p 1.0 --repetition-penalty 1.0

    # 也可以直接传完整 JSON 字符串（与上面快捷参数可混用，快捷参数优先覆盖同名键）
    python3 .../example_oxr_client.py --mode sync \
        --feature-config '{"keep_header_footer": true}' \
        --extra '{"temperature": 0.2, "top_p": 0.9}' \
        --element-formats '{"image": "base64", "formula": "latex", "table": "html", "cs": "smiles"}'

    # 查看脚本全部参数帮助
    python3 .../example_oxr_client.py --help
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

import requests

DEFAULT_BASE_URL = os.environ.get("OXR_BASE_URL", "http://10.154.24.43:28600")
DEFAULT_INPUT_DIR = Path("/home/xq/projects/vllm0251/data")
DEFAULT_OUT_DIR = DEFAULT_INPUT_DIR / "client_results"
INPUT_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".pdf"}

SUPPORTED_OUTPUT_FORMATS = ("markdown", "json")
SUPPORTED_IMAGE_FORMATS = ("url", "base64", "none")
SUPPORTED_FORMULA_FORMATS = ("latex",)
SUPPORTED_TABLE_FORMATS = ("html", "markdown")
SUPPORTED_CS_FORMATS = ("smiles", "image")


class OxrApiError(RuntimeError):
    """OXR 接口返回非 0 code 或任务执行失败。"""


def _form_data(
    api_key: str,
    output_formats: Iterable[str],
    feature_config: Optional[dict[str, Any]] = None,
    extra: Optional[dict[str, Any]] = None,
    element_formats: Optional[dict[str, Any]] = None,
) -> list[tuple[str, str]]:
    """构造 multipart 表单字段列表（支持重复的 output_formats）。"""
    data: list[tuple[str, str]] = [("api_key", api_key)]
    for fmt in output_formats:
        data.append(("output_formats", fmt))
    if feature_config is not None:
        data.append(("feature_config", json.dumps(feature_config, ensure_ascii=False)))
    if extra is not None:
        data.append(("extra", json.dumps(extra, ensure_ascii=False)))
    if element_formats is not None:
        data.append(("element_formats", json.dumps(element_formats, ensure_ascii=False)))
    return data


def _file_tuple(path: Path) -> tuple[str, Any, str]:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return (path.name, path.open("rb"), mime)


def _check_code(response: dict[str, Any], prefix: str = "OXR") -> None:
    if response.get("code") != 0:
        raise OxrApiError(
            f"{prefix} 调用失败: code={response.get('code')} "
            f"message={response.get('message')}"
        )


def parse_sync(
    base_url: str,
    file_path: Path,
    *,
    api_key: str = "dummy",
    output_formats: Iterable[str] = ("markdown", "json"),
    feature_config: Optional[dict[str, Any]] = None,
    extra: Optional[dict[str, Any]] = None,
    element_formats: Optional[dict[str, Any]] = None,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """同步解析：POST /v1/parse/sync，阻塞直到解析完成并返回完整结果。

    Args:
        base_url: 服务地址，例如 http://10.154.24.43:28600
        file_path: 待解析图片或 PDF 路径
        api_key: 鉴权占位字段，默认 dummy
        output_formats: 输出格式列表，元素取值 markdown / json
        feature_config: 功能配置 dict，目前支持 {"keep_header_footer": bool}
        extra: 模型参数 dict，支持 temperature / top_p / repetition_penalty
        element_formats: 元素格式 dict，支持 image / formula / table / cs
        timeout: 单次 HTTP 请求超时秒数

    Returns:
        完整接口响应 dict（code/message/warnings/data）。
    """
    url = base_url.rstrip("/") + "/v1/parse/sync"
    files = {"file": _file_tuple(file_path)}
    try:
        response = requests.post(
            url,
            files=files,
            data=_form_data(
                api_key, output_formats, feature_config, extra, element_formats,
            ),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    finally:
        files["file"][1].close()
    _check_code(payload, "同步解析")
    return payload


def parse_async_submit(
    base_url: str,
    file_path: Path,
    *,
    api_key: str = "dummy",
    output_formats: Iterable[str] = ("markdown", "json"),
    feature_config: Optional[dict[str, Any]] = None,
    extra: Optional[dict[str, Any]] = None,
    element_formats: Optional[dict[str, Any]] = None,
    timeout: float = 60.0,
) -> str:
    """异步提交：POST /v1/parse/async，立即返回 task_id。

    参数含义与 parse_sync 相同（timeout 仅控制提交请求本身的超时）。
    """
    url = base_url.rstrip("/") + "/v1/parse/async"
    files = {"file": _file_tuple(file_path)}
    try:
        response = requests.post(
            url,
            files=files,
            data=_form_data(
                api_key, output_formats, feature_config, extra, element_formats,
            ),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    finally:
        files["file"][1].close()
    _check_code(payload, "异步提交")
    task_id = (payload.get("data") or {}).get("task_id")
    if not task_id:
        raise OxrApiError(f"异步提交未返回 task_id: {payload}")
    return str(task_id)


def parse_async_check(
    base_url: str,
    task_id: str,
    *,
    api_key: str = "dummy",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """异步查询：POST /v1/parse/async_check。

    Returns:
        接口响应 dict；data.status 为 queuing / processing / success / failed。
    """
    url = base_url.rstrip("/") + "/v1/parse/async_check"
    response = requests.post(
        url,
        data={"task_id": task_id, "api_key": api_key},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    _check_code(payload, "异步查询")
    return payload


def parse_async(
    base_url: str,
    file_path: Path,
    *,
    api_key: str = "dummy",
    output_formats: Iterable[str] = ("markdown", "json"),
    feature_config: Optional[dict[str, Any]] = None,
    extra: Optional[dict[str, Any]] = None,
    element_formats: Optional[dict[str, Any]] = None,
    poll_interval: float = 0.5,
    wait_timeout: float = 600.0,
    submit_timeout: float = 60.0,
    check_timeout: float = 30.0,
    verbose: bool = True,
) -> dict[str, Any]:
    """异步解析：提交任务并轮询直到 success / failed / 超时。

    可选参数：
        poll_interval: 轮询间隔秒数，默认 0.5s
        wait_timeout: 整个异步任务最长等待秒数，默认 600s
        submit_timeout: 提交请求超时秒数，默认 60s
        check_timeout: 单次查询请求超时秒数，默认 30s
        verbose: 是否打印 task_id 与状态变化

    Returns:
        与 parse_sync 相同结构的完整响应 dict。
    """
    task_id = parse_async_submit(
        base_url,
        file_path,
        api_key=api_key,
        output_formats=output_formats,
        feature_config=feature_config,
        extra=extra,
        element_formats=element_formats,
        timeout=submit_timeout,
    )
    if verbose:
        print(f"  [async] task_id={task_id}")

    deadline = time.monotonic() + wait_timeout
    last_status = None
    while time.monotonic() < deadline:
        payload = parse_async_check(
            base_url, task_id, api_key=api_key, timeout=check_timeout,
        )
        data = payload.get("data") or {}
        status = data.get("status")
        if status != last_status:
            if verbose:
                print(f"  [async] status={status}")
            last_status = status
        if status == "success":
            return {
                "code": 0,
                "message": payload.get("message", "success"),
                "warnings": payload.get("warnings", []),
                "data": {
                    "task_id": task_id,
                    "error": None,
                    "result": data.get("result") or {},
                    "metadata": data.get("metadata") or {},
                },
            }
        if status == "failed":
            raise OxrApiError(
                f"异步任务失败: task_id={task_id} error={data.get('error')}"
            )
        time.sleep(poll_interval)
    raise TimeoutError(
        f"异步任务等待超时: task_id={task_id} wait_timeout={wait_timeout}s"
    )


def save_result(
    out_root: Path,
    input_path: Path,
    method: str,
    response: dict[str, Any],
) -> Path:
    """按文件、按调用方式保存完整响应、Markdown、JSON 内容和 metadata。"""
    target = out_root / input_path.stem / method
    target.mkdir(parents=True, exist_ok=True)
    (target / "response.json").write_text(
        json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    data = response.get("data") or {}
    result = data.get("result") or {}
    outputs = result.get("outputs") or {}
    markdown = outputs.get("markdown")
    if markdown is not None:
        (target / "markdown.md").write_text(markdown, encoding="utf-8")
    if "json" in outputs:
        (target / "content.json").write_text(
            json.dumps(outputs["json"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    (target / "metadata.json").write_text(
        json.dumps(data.get("metadata") or {}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def collect_default_inputs(input_dir: Path) -> list[Path]:
    return sorted(
        path for path in input_dir.iterdir()
        if path.is_file()
        and path.suffix.lower() in INPUT_SUFFIXES
        and not path.name.startswith(".")
    )


def _load_json_object(raw: Optional[str], option_name: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"{option_name} 不是合法 JSON: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"{option_name} 必须是 JSON 对象，例如 {{'key': 'value'}}")
    return value


def build_request_options(args: argparse.Namespace) -> tuple[
    Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[dict[str, Any]],
]:
    """把 CLI 通用 JSON 参数与快捷参数合并成接口需要的三个 dict。"""
    feature_config = _load_json_object(args.feature_config, "--feature-config")
    if args.keep_header_footer is not None:
        feature_config["keep_header_footer"] = args.keep_header_footer

    extra = _load_json_object(args.extra, "--extra")
    if args.temperature is not None:
        if not 0.0 <= args.temperature <= 2.0:
            raise ValueError("--temperature 取值范围为 0.0 ~ 2.0")
        extra["temperature"] = args.temperature
    if args.top_p is not None:
        if not 0.0 <= args.top_p <= 1.0:
            raise ValueError("--top-p 取值范围为 0.0 ~ 1.0")
        extra["top_p"] = args.top_p
    if args.repetition_penalty is not None:
        if args.repetition_penalty <= 0.0:
            raise ValueError("--repetition-penalty 必须大于 0")
        extra["repetition_penalty"] = args.repetition_penalty

    element_formats = _load_json_object(args.element_formats, "--element-formats")
    if args.image_format is not None:
        element_formats["image"] = args.image_format
    if args.formula_format is not None:
        element_formats["formula"] = args.formula_format
    if args.table_format is not None:
        element_formats["table"] = args.table_format
    if args.cs_format is not None:
        element_formats["cs"] = args.cs_format

    return (
        feature_config or None,
        extra or None,
        element_formats or None,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="OXR 解析服务同步/异步调用示例（含全部可选参数说明）",
        epilog=(
            "参数优先级说明：快捷参数（--keep-header-footer、--table-format 等）"
            "会覆盖 --feature-config/--extra/--element-formats 中同名键；"
            "详细的接口参数取值说明见脚本顶部模块文档字符串。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # --------------------------- 基础连接参数 ---------------------------
    group_basic = parser.add_argument_group("基础参数")
    group_basic.add_argument(
        "files", nargs="*", type=Path,
        help="待解析图片/PDF 文件列表；不传则解析 --input-dir 下所有支持的文件",
    )
    group_basic.add_argument(
        "--input-dir", type=Path, default=DEFAULT_INPUT_DIR,
        help="未指定 files 时的输入目录（默认: %(default)s）",
    )
    group_basic.add_argument(
        "--out-dir", type=Path, default=DEFAULT_OUT_DIR,
        help="结果输出根目录（默认: %(default)s）",
    )
    group_basic.add_argument(
        "--base-url", default=DEFAULT_BASE_URL,
        help="OXR 服务地址（默认: %(default)s，也可用环境变量 OXR_BASE_URL）",
    )
    group_basic.add_argument(
        "--api-key", default="dummy",
        help="接口鉴权占位字段，当前填 dummy 即可（默认: %(default)s）",
    )
    group_basic.add_argument(
        "--mode", choices=("sync", "async", "both"), default="both",
        help="调用方式：sync 同步 / async 异步 / both 两者都跑（默认: %(default)s）",
    )

    # --------------------------- 输出格式参数 ---------------------------
    group_output = parser.add_argument_group("输出格式参数")
    group_output.add_argument(
        "--output-formats", nargs="+", choices=SUPPORTED_OUTPUT_FORMATS,
        default=["markdown", "json"],
        help="output_formats，可多选：markdown / json（默认: markdown json）",
    )

    # --------------------------- feature_config ---------------------------
    group_feature = parser.add_argument_group("feature_config（功能开关）")
    group_feature.add_argument(
        "--keep-header-footer", action=argparse.BooleanOptionalAction, default=None,
        help="keep_header_footer: 是否保留页眉/页脚（--keep-header-footer 保留，"
             "--no-keep-header-footer 过滤；不传使用服务端默认 false）",
    )
    group_feature.add_argument(
        "--feature-config", default=None,
        help='feature_config 原始 JSON 对象，例如 \'{"keep_header_footer": true}\'',
    )

    # --------------------------- extra（模型参数） ---------------------------
    group_extra = parser.add_argument_group("extra（OXR 模型生成参数）")
    group_extra.add_argument(
        "--temperature", type=float, default=None,
        help="temperature，范围 0.0~2.0，默认 0.0",
    )
    group_extra.add_argument(
        "--top-p", type=float, default=None,
        help="top_p，范围 0.0~1.0，默认 1.0",
    )
    group_extra.add_argument(
        "--repetition-penalty", type=float, default=None,
        help="repetition_penalty，必须大于 0，默认 1.0",
    )
    group_extra.add_argument(
        "--extra", default=None,
        help='extra 原始 JSON 对象，例如 \'{"temperature": 0.0, "top_p": 1.0}\'',
    )

    # --------------------------- element_formats ---------------------------
    group_elements = parser.add_argument_group("element_formats（各元素输出格式）")
    group_elements.add_argument(
        "--image-format", choices=SUPPORTED_IMAGE_FORMATS, default=None,
        help="image 输出格式：url（服务端图片地址）/ base64 / none（默认 url）",
    )
    group_elements.add_argument(
        "--formula-format", choices=SUPPORTED_FORMULA_FORMATS, default=None,
        help="formula 输出格式：目前仅支持 latex（默认 latex）",
    )
    group_elements.add_argument(
        "--table-format", choices=SUPPORTED_TABLE_FORMATS, default=None,
        help="table 输出格式：html / markdown（默认 html，不支持 image）",
    )
    group_elements.add_argument(
        "--cs-format", choices=SUPPORTED_CS_FORMATS, default=None,
        help="化学结构 cs 输出格式：smiles（SMILES 字符串）/ image（裁剪图，默认 smiles）",
    )
    group_elements.add_argument(
        "--element-formats", default=None,
        help='element_formats 原始 JSON 对象，例如 \'{"table": "markdown", "cs": "smiles"}\'',
    )

    # --------------------------- 异步轮询与超时 ---------------------------
    group_async = parser.add_argument_group("异步轮询与超时参数")
    group_async.add_argument(
        "--poll-interval", type=float, default=0.5,
        help="异步模式下 async_check 轮询间隔秒数（默认: %(default)s）",
    )
    group_async.add_argument(
        "--async-timeout", type=float, default=600.0,
        help="异步任务总等待超时秒数（默认: %(default)s）",
    )
    group_async.add_argument(
        "--http-timeout", type=float, default=300.0,
        help="同步解析单次 HTTP 请求超时秒数；异步提交超时取 min(该值, 60)（默认: %(default)s）",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        feature_config, extra, element_formats = build_request_options(args)
    except ValueError as error:
        parser.error(str(error))

    files = args.files or collect_default_inputs(args.input_dir)
    if not files:
        print(f"未找到待解析文件: {args.input_dir}", file=sys.stderr)
        return 1

    print(
        f"服务: {args.base_url} | 模式: {args.mode} | "
        f"output_formats: {','.join(args.output_formats)}"
    )
    if feature_config:
        print("feature_config:", json.dumps(feature_config, ensure_ascii=False))
    if extra:
        print("extra:", json.dumps(extra, ensure_ascii=False))
    if element_formats:
        print("element_formats:", json.dumps(element_formats, ensure_ascii=False))

    failures = []
    for file_path in files:
        if not file_path.exists():
            print(f"[跳过] 文件不存在: {file_path}", file=sys.stderr)
            failures.append(str(file_path))
            continue
        print(f"=== {file_path.name} ===")

        if args.mode in {"sync", "both"}:
            started = time.perf_counter()
            try:
                response = parse_sync(
                    args.base_url,
                    file_path,
                    api_key=args.api_key,
                    output_formats=args.output_formats,
                    feature_config=feature_config,
                    extra=extra,
                    element_formats=element_formats,
                    timeout=args.http_timeout,
                )
                target = save_result(args.out_dir, file_path, "sync", response)
                elapsed = time.perf_counter() - started
                metadata = (response.get("data") or {}).get("metadata") or {}
                print(
                    f"  [sync] OK {elapsed:.3f}s "
                    f"processing_time_ms={metadata.get('processing_time_ms')} "
                    f"-> {target}"
                )
            except Exception as error:
                elapsed = time.perf_counter() - started
                print(f"  [sync] FAILED {elapsed:.3f}s: {error}", file=sys.stderr)
                failures.append(f"{file_path.name} (sync)")

        if args.mode in {"async", "both"}:
            started = time.perf_counter()
            try:
                response = parse_async(
                    args.base_url,
                    file_path,
                    api_key=args.api_key,
                    output_formats=args.output_formats,
                    feature_config=feature_config,
                    extra=extra,
                    element_formats=element_formats,
                    poll_interval=args.poll_interval,
                    wait_timeout=args.async_timeout,
                    submit_timeout=min(args.http_timeout, 60.0),
                )
                target = save_result(args.out_dir, file_path, "async", response)
                elapsed = time.perf_counter() - started
                metadata = (response.get("data") or {}).get("metadata") or {}
                print(
                    f"  [async] OK {elapsed:.3f}s "
                    f"processing_time_ms={metadata.get('processing_time_ms')} "
                    f"-> {target}"
                )
            except Exception as error:
                elapsed = time.perf_counter() - started
                print(f"  [async] FAILED {elapsed:.3f}s: {error}", file=sys.stderr)
                failures.append(f"{file_path.name} (async)")

    print(
        f"\n完成: {len(files)} 个文件，输出目录 {args.out_dir}，"
        f"失败 {len(failures)} 项"
    )
    if failures:
        print("失败列表: " + ", ".join(failures), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
