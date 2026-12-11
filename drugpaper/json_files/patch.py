"""Bounded RFC 6902 editing. All mutation occurs on a private working copy."""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import jsonpatch  # type: ignore[import-untyped]
from jsonpointer import JsonPointer, JsonPointerException  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


class JsonFileError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.status = code, status


@dataclass(frozen=True)
class JsonLimits:
    max_bytes: int = 5 * 1024 * 1024
    max_patch_bytes: int = 256 * 1024
    max_operations: int = 128
    max_depth: int = 64
    max_changed_bytes: int = 256 * 1024


def tokens(pointer: str) -> list[str]:
    if pointer == "":
        return []
    if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        raise ValueError("invalid JSON Pointer (use /path, ~0 for ~, ~1 for /)")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


class OperationBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=2048)

    @field_validator("path", check_fields=False)
    @classmethod
    def valid_pointer(cls, value: str) -> str:
        tokens(value)
        return value


class ValueOperation(OperationBase):
    op: Literal["add", "replace", "test"]
    value: JsonValue


class RemoveOperation(OperationBase):
    op: Literal["remove"]


class FromOperation(OperationBase):
    op: Literal["move", "copy"]
    from_path: str = Field(alias="from", max_length=2048)

    @field_validator("from_path")
    @classmethod
    def valid_from(cls, value: str) -> str:
        tokens(value)
        return value


Operation = Annotated[ValueOperation | RemoveOperation | FromOperation, Field(discriminator="op")]


def encode(value: Any, limits: JsonLimits) -> bytes:
    _validate_tree(value, limits.max_depth)
    try:
        raw = json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode()
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise JsonFileError("INVALID_JSON", "document is not strict UTF-8 JSON") from exc
    if len(raw) > limits.max_bytes:
        raise JsonFileError("LIMIT_EXCEEDED", "JSON document exceeds configured byte limit")
    return raw


def _validate_tree(value: Any, max_depth: int) -> None:
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > max_depth:
            raise JsonFileError("LIMIT_EXCEEDED", "JSON nesting exceeds configured limit")
        if isinstance(item, dict):
            if any(not isinstance(k, str) for k in item):
                raise JsonFileError("INVALID_JSON", "JSON object keys must be strings")
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
        elif item is not None and type(item) not in (str, bool, int, float):
            raise JsonFileError("INVALID_JSON", "unsupported JSON value")
        elif isinstance(item, float) and not math.isfinite(item):
            raise JsonFileError("INVALID_JSON", "non-finite numbers are not JSON")


def decode(raw: bytes, limits: JsonLimits) -> Any:
    if len(raw) > limits.max_bytes:
        raise JsonFileError("LIMIT_EXCEEDED", "JSON document exceeds configured byte limit")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise JsonFileError("INVALID_JSON", "invalid UTF-8 JSON or duplicate object key") from exc
    _validate_tree(value, limits.max_depth)
    return value


def equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right, strict=True))
    if type(left) is not type(right) and not (type(left) in (int, float) and type(right) in (int, float)):
        return False
    return bool(left == right)


def resolve(document: Any, pointer: str) -> Any:
    try:
        tokens(pointer)
        return JsonPointer(pointer).resolve(document)
    except (ValueError, JsonPointerException, KeyError, IndexError, TypeError) as exc:
        raise JsonFileError("POINTER_NOT_FOUND", f"JSON Pointer not found: {pointer}") from exc


def validate_editable(document: Any, paths: list[str]) -> None:
    parsed = [tokens(p) for p in paths]
    if not paths or any(not p for p in parsed) or len(set(paths)) != len(paths):
        raise JsonFileError("INVALID_POLICY", "editable paths must be unique non-root containers")
    for i, path in enumerate(paths):
        if not isinstance(resolve(document, path), (dict, list)):
            raise JsonFileError("INVALID_POLICY", "editable paths must point to existing containers")
        if any(i != j and part[: len(parsed[i])] == parsed[i] for j, part in enumerate(parsed)):
            raise JsonFileError("INVALID_POLICY", "editable paths must not overlap")


def _writable(pointer: str, paths: list[str]) -> bool:
    target = tokens(pointer)
    return any(len(target) > len(root := tokens(path)) and target[: len(root)] == root for path in paths)


def _protected_view(document: Any, paths: list[str]) -> Any:
    result = copy.deepcopy(document)
    for path in paths:
        parent = resolve(result, path.rsplit("/", 1)[0])
        key = tokens(path)[-1]
        if isinstance(parent, list):
            parent[int(key)] = None
        else:
            parent[key] = None
    return result


def apply(
    document: Any, operations: list[Operation], paths: list[str], limits: JsonLimits
) -> tuple[Any, bytes]:
    if not 1 <= len(operations) <= limits.max_operations:
        raise JsonFileError("LIMIT_EXCEEDED", "patch operation count exceeds configured limit")
    raw_ops = [op.model_dump(by_alias=True) for op in operations]
    if (
        len(encode(raw_ops, JsonLimits(max_bytes=limits.max_patch_bytes, max_depth=limits.max_depth)))
        > limits.max_patch_bytes
    ):
        raise JsonFileError("LIMIT_EXCEEDED", "patch exceeds configured byte limit")
    result = copy.deepcopy(document)
    changed_bytes = 0
    for index, operation in enumerate(raw_ops):
        op, path = operation["op"], operation["path"]
        try:
            if op == "test":
                if not equal(resolve(result, path), operation["value"]):
                    raise JsonFileError("TEST_FAILED", "test value does not match")
                continue
            if not _writable(path, paths) or (op == "move" and not _writable(operation["from"], paths)):
                raise JsonFileError(
                    "PATH_DENIED", "patch must stay inside editable containers; roots cannot be replaced"
                )
            # add/copy/move may overwrite an object property. Disallow wholesale container replacement too.
            if op in ("replace", "add", "copy", "move"):
                try:
                    old = resolve(result, path)
                except JsonFileError:
                    old = None
                parent = resolve(result, path.rsplit("/", 1)[0])
                if isinstance(old, (dict, list)) and not (
                    isinstance(parent, list) and op in ("add", "copy", "move")
                ):
                    raise JsonFileError(
                        "PATH_DENIED", "edit container children instead of replacing the container"
                    )
            if op in ("remove", "replace"):
                changed_bytes += len(encode(resolve(result, path), limits))
            if op in ("move", "copy"):
                changed_bytes += len(encode(resolve(result, operation["from"]), limits))
            if "value" in operation:
                changed_bytes += len(encode(operation["value"], limits))
            if changed_bytes > limits.max_changed_bytes:
                raise JsonFileError("LIMIT_EXCEEDED", "changed values exceed configured byte limit")
            result = jsonpatch.JsonPatch([operation]).apply(result, in_place=True)
            # Bound expansion after every copy, not only after the last operation.
            encode(result, limits)
        except JsonFileError as exc:
            raise JsonFileError(exc.code, f"operation {index} ({op} {path}): {exc}") from exc
        except (
            jsonpatch.JsonPatchException,
            JsonPointerException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
        ) as exc:
            raise JsonFileError("PATCH_FAILED", f"operation {index} ({op} {path}) failed") from exc
    if not equal(_protected_view(document, paths), _protected_view(result, paths)):
        raise JsonFileError("PATH_DENIED", "patch changed protected content")
    return result, encode(result, limits)
