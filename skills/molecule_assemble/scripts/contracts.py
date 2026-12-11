"""Strict, versioned assembly input and delivery contracts."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1, max_length=8192)]
Identifier = Annotated[str, Field(min_length=1, max_length=96)]
Label = Annotated[str, Field(min_length=1, max_length=128)]
DefinitionText = Annotated[str, Field(min_length=1, max_length=1024)]
Evidence = Annotated[str, Field(min_length=1, max_length=512)]
MemberStatus = Literal["resolved", "ambiguous", "needs_input", "unsupported", "failed"]
AssemblyStatus = Literal["resolved", "needs_review", "failed"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Fragment(StrictModel):
    smiles: Text
    attachment_atom: int | None = Field(default=None, ge=0, le=511)
    evidence_refs: list[Evidence] = Field(default_factory=list, max_length=16)


class FragmentRef(StrictModel):
    fragment_id: Identifier


class Target(StrictModel):
    atom_map: int | None = Field(default=None, ge=1, le=999999)
    position_key: Identifier | None = None

    @model_validator(mode="after")
    def one_selector(self) -> Target:
        if (self.atom_map is None) == (self.position_key is None):
            raise ValueError("Specify exactly one of atom_map or position_key")
        return self


class FragmentExpression(StrictModel):
    definition: Label | None = None
    smiles: Text | None = None
    template: DefinitionText | None = None

    @model_validator(mode="after")
    def one_source(self) -> FragmentExpression:
        if sum(v is not None for v in (self.definition, self.smiles, self.template)) != 1:
            raise ValueError("Specify exactly one of definition, smiles or template")
        return self


class AttachOperation(StrictModel):
    kind: Literal["attach"]
    target: Target
    fragment: FragmentExpression


class ReplaceAtomOperation(StrictModel):
    kind: Literal["replace_atom"]
    target: Target
    definition: Label


Operation = Annotated[AttachOperation | ReplaceAtomOperation, Field(discriminator="kind")]
MapNumber = Annotated[int, Field(ge=1, le=999999)]


class AdaptationPlan(StrictModel):
    source_esmiles_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    base_smiles: Text
    reason: Annotated[str, Field(min_length=1, max_length=2000)]
    evidence_refs: list[Evidence] = Field(min_length=1, max_length=32)
    position_map: dict[Label, MapNumber | Annotated[list[MapNumber], Field(min_length=1, max_length=16)]] = (
        Field(default_factory=dict, max_length=128)
    )
    operations: list[Operation] = Field(min_length=1, max_length=32)


Definition = (
    DefinitionText
    | Annotated[int, Field(ge=1, le=64)]
    | Annotated[list[DefinitionText], Field(min_length=1, max_length=16)]
    | FragmentRef
)


class Member(StrictModel):
    member_id: Identifier
    definitions: dict[Label, Definition] = Field(default_factory=dict, max_length=32)
    evidence_refs: list[Evidence] = Field(default_factory=list, max_length=16)
    positions: dict[Identifier, Label] = Field(default_factory=dict, max_length=32)

    @model_validator(mode="after")
    def unique_labels(self) -> Member:
        normalized = [key.replace("[", "").replace("]", "").strip() for key in self.definitions]
        if any(not key for key in normalized) or len(normalized) != len(set(normalized)):
            raise ValueError("Definition labels must be nonempty and unique after R[1]/R1 normalization")
        return self


class AssemblyInput(StrictModel):
    scaffold_esmiles: Text
    members: list[Member] = Field(min_length=1, max_length=32)
    fragments: dict[Identifier, Fragment] = Field(default_factory=dict, max_length=32)
    max_outputs_per_member: int = Field(default=16, ge=1, le=32)
    max_total_outputs: int = Field(default=128, ge=1, le=256)
    repeat_policy: Literal["best_effort", "strict", "preserve"] = "best_effort"
    terminal_policy: Literal["preserve", "hydrogen"] = "preserve"
    adaptation: AdaptationPlan | None = None

    @model_validator(mode="after")
    def unique_members(self) -> AssemblyInput:
        ids = [m.member_id for m in self.members]
        if len(ids) != len(set(ids)):
            raise ValueError("member_id must be unique within one assembly")
        return self


class Diagnostic(StrictModel):
    code: str
    message: str
    label: str | None = None


class Candidate(StrictModel):
    esmiles: str
    smiles: str | None
    atom_count: int
    graph_validated: bool
    is_concrete: bool
    residual_annotations: str
    operations: list[dict[str, str | int | bool | None]] = Field(default_factory=list)


class MemberResult(StrictModel):
    member_id: str
    status: MemberStatus
    definitions: dict[str, str | int | list[str]]
    evidence_refs: list[str]
    candidates: list[Candidate]
    diagnostics: list[Diagnostic]
    positions: dict[str, str] = Field(default_factory=dict)


class AssemblyOutput(StrictModel):
    schema_version: Literal["2.0"] = "2.0"
    status: AssemblyStatus
    engine: dict[str, str]
    scaffold_esmiles: str
    members: list[MemberResult]
    candidate_count: int
    chemistry_verified: Literal[False] = False
    adaptation: AdaptationPlan | None = None
