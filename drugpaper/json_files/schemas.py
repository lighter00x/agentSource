from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from drugpaper.json_files.patch import Operation, tokens

Ref = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateFile(StrictInput):
    logical_key: str = Field(min_length=1, max_length=256)
    writer_task_id: str = Field(min_length=1, max_length=64)
    editable_paths: list[Annotated[str, Field(min_length=1, max_length=512)]] = Field(
        min_length=1, max_length=16
    )
    initial: JsonValue = None
    initial_blob_ref: Ref | None = None

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if ("initial" in self.model_fields_set) == (self.initial_blob_ref is not None):
            raise ValueError("provide exactly one of initial or initial_blob_ref")
        return self


class PatchFile(StrictInput):
    request_id: str = Field(min_length=1, max_length=96)
    expected_version: int = Field(ge=1, strict=True)
    expected_sha256: Ref
    operations: list[Operation] = Field(min_length=1, max_length=1024)


class ResetFile(StrictInput):
    request_id: str = Field(min_length=1, max_length=96)
    expected_version: int = Field(ge=1, strict=True)
    expected_sha256: Ref
    writer_task_id: str = Field(min_length=1, max_length=64)


class ReadOptions(StrictInput):
    version: int | None = Field(default=None, ge=1)
    part: Literal["document", "patch"] = "document"
    pointer: str = Field(default="", max_length=2048)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=10, ge=1, le=20)

    @field_validator("pointer")
    @classmethod
    def pointer_valid(cls, value: str) -> str:
        tokens(value)
        return value


class ReadFile(ReadOptions):
    version: int | None = Field(default=None, ge=1, strict=True)
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=10, ge=1, le=20, strict=True)
    file_id: str = Field(min_length=1, max_length=64)


class History(StrictInput):
    file_id: str = Field(min_length=1, max_length=64)
    before_version: int | None = Field(default=None, ge=1, strict=True)
    limit: int = Field(default=10, ge=1, le=20, strict=True)
