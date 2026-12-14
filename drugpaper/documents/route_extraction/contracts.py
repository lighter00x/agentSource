"""Reusable route drafts, evidence-bound reviews and deterministic submission gates."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TextValue(Strict):
    kind: Literal["text"]
    text: str = Field(min_length=1, max_length=2000)


class MoleculeLink(Strict):
    molecule_index: int | None = Field(ge=0)
    catalog_ref: str | None = None


class MoleculeValue(MoleculeLink):
    kind: Literal["molecule"]


class UnknownValue(Strict):
    kind: Literal["unresolved"]
    reason: str = Field(min_length=1, max_length=2000)


Value = Annotated[TextValue | MoleculeValue | UnknownValue, Field(discriminator="kind")]


class Member(Strict):
    variant_id: str = Field(min_length=1, max_length=100)
    reference: str = Field(min_length=1, max_length=200)
    scaffold: MoleculeLink
    positions: dict[str, str] = Field(
        description="Scaffold locants only, keyed by the source site/variable; preserve primes and numbering convention. E.g. X: 3′, not 3′-Cl. Omit unknown positions and record a gap."
    )
    substituents: dict[str, Value] = Field(
        description="Group identity or molecule link only, without scaffold locants. Internal locants in group names remain part of the group."
    )
    source_row: dict[str, str] = Field(
        description="Verbatim original cells/labels including locants, primes and punctuation; never rewrite them to match normalization."
    )
    evidence: list[str]


class Variables(Strict):
    raw_text: str
    domains: dict[str, list[Value]]
    member_mapping_status: Literal[
        "not_required", "unresolved", "partial", "resolved_from_target", "resolved_from_supplementary_source"
    ]
    evidence: list[str]


class Node(Strict):
    kind: Literal["concrete", "generic", "reference_only", "unresolved"]
    molecule_index: int | None = Field(ge=0)
    catalog_ref: str | None = None
    references: list[str] = Field(
        description="Verbatim source compound labels, series ranges or names; [] if unlabeled. Never evidence IDs or internal node IDs. Evidence keys must use a distinct namespace."
    )
    description: str
    evidence: list[str]
    variable_definitions: Variables | None = None
    groups: list[Member] = Field(default_factory=list, max_length=512)


def has_required_members(node: Node) -> bool:
    """Use the same approved member policy at structure and delivery boundaries."""
    return (
        node.kind != "generic"
        or bool(node.groups)
        or bool(
            node.variable_definitions and node.variable_definitions.member_mapping_status == "not_required"
        )
    )


class Condition(Strict):
    label: str | None
    text: str = Field(min_length=1)
    evidence: list[str]


class Step(Strict):
    reactants: list[str] = Field(min_length=1)
    products: list[str] = Field(min_length=1)
    label: str | None
    display_order: int = Field(ge=0)
    relation_kind: Literal["reaction", "optimization", "unspecified"]
    conditions_status: Literal["reported", "not_reported", "unreadable"]
    conditions: list[Condition]
    evidence: list[str]
    direction: Literal["forward", "reversible", "unknown"] = "forward"


class ImageEvidence(Strict):
    kind: Literal["image_region"]
    source_image_blob_ref: str
    bbox: list[float] = Field(min_length=4, max_length=4)
    text: str | None


class TextEvidence(Strict):
    kind: Literal["text"]
    source_ref: str
    source_payload_sha256: str
    source_pointer: str
    text: str


Evidence = Annotated[ImageEvidence | TextEvidence, Field(discriminator="kind")]


class Gap(Strict):
    code: str
    detail: str
    issue_id: str | None = None
    category: Literal[
        "source_missing",
        "recognition_uncertain",
        "mapping_missing",
        "capability_unsupported",
        "source_conflict",
    ] = "source_missing"
    targets: list[str] = Field(default_factory=list)
    status: Literal["open", "searching", "resolved", "blocked"] = "open"
    evidence: list[str] = Field(default_factory=list)
    node_id: str | None = None
    variant_id: str | None = None
    step_id: str | None = None


class CatalogRole(Strict):
    role: Literal["route_node", "reagent", "catalyst", "substituent", "duplicate", "uncertain"]
    node_id: str | None = None
    evidence: list[str] = Field(default_factory=list)


class Route(Strict):
    nodes: dict[str, Node] = Field(default_factory=dict)
    steps: dict[str, Step] = Field(default_factory=dict)
    catalog_roles: dict[str, CatalogRole] = Field(default_factory=dict)
    evidence: dict[str, Evidence] = Field(default_factory=dict)
    unresolved: list[Gap] = Field(default_factory=list)


class Structure(Strict):
    format: Literal["smiles", "esmiles"]
    value: str = Field(min_length=1)


class Diagnostic(Strict):
    code: str
    message: str
    target_pointer: str | None = None


class Candidate(Strict):
    candidate_id: str
    structure: Structure
    operation_trace_ref: str | None = None


class Hydrated(Strict):
    status: Literal["pending", "resolved", "ambiguous", "needs_input", "unsupported", "failed"]
    source_molecule: MoleculeLink | None = None
    raw_structure: Structure | None = None
    normalized_structure: Structure | None = None
    preparation_ref: str | None = None
    assembly_result_ref: str | None = None
    candidates: list[Candidate] = Field(default_factory=list)
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    node_id: str | None = None
    reference: str | None = None
    source_route_pointer: str | None = None
    source_route_sha256: str | None = None


class Hydration(Strict):
    nodes: dict[str, Hydrated] = Field(default_factory=dict)
    members: dict[str, Hydrated] = Field(default_factory=dict)
    unresolved: list[Gap] = Field(default_factory=list)


class ExtractionInput(Strict):
    file_id: str = Field(min_length=1, max_length=64)
    mode: Literal["structure_only", "with_hydration"] = "structure_only"
    format_check_limit: int | None = Field(default=None, ge=1, le=20)
    max_actions: int = Field(default=30, ge=1, le=160)

    @model_validator(mode="after")
    def explicit_limit(self) -> ExtractionInput:
        if self.mode == "with_hydration" and self.format_check_limit is None:
            raise ValueError("with_hydration requires an explicit format_check_limit")
        return self


class Action(Strict):
    action: Literal[
        "tool",
        "patch",
        "request_structure_review",
        "request_format_check",
        "request_structure_revision",
        "address_review_issues",
        "report_blocked",
    ]
    reason: str = Field(min_length=1, max_length=1500)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ReviewIssue(Strict):
    issue_id: str = Field(min_length=1, max_length=100)
    pointer: str = Field(pattern=r"^/route(?:/|$)")
    current_value: Any = Field(
        description="Exact JSON value at pointer in the reviewed snapshot. For a missing item, point to its existing parent."
    )
    criterion: Literal[
        "coverage",
        "endpoint",
        "direction",
        "conditions",
        "reference",
        "member_mapping",
        "position",
        "evidence",
    ]
    reason: str = Field(min_length=1, max_length=3000)
    requested_change: str = Field(min_length=1, max_length=3000)
    evidence: list[str] = Field(min_length=1, max_length=24)


class IssueResponse(Strict):
    issue_id: str = Field(min_length=1, max_length=100)
    disposition: Literal["corrected", "disputed", "blocked"]
    reason: str = Field(min_length=1, max_length=3000)
    evidence: list[str] = Field(min_length=1, max_length=24)


class IssueResponses(Strict):
    review_round: int = Field(ge=1, le=3)
    responses: list[IssueResponse] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def unique(self) -> IssueResponses:
        if len({r.issue_id for r in self.responses}) != len(self.responses):
            raise ValueError("duplicate issue response")
        return self


class ReviewRequirement(ReviewIssue):
    expected_value: Any = Field(
        description="Exact value required after correction, not natural-language instructions"
    )
    expected_exists: bool = True


class ReviewRetraction(Strict):
    review_round: int = Field(ge=1, le=3)
    issue_id: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=3000)
    evidence: list[str] = Field(min_length=1, max_length=24)


class Review(Strict):
    verdict: Literal["pass", "revise"]
    issues: list[ReviewIssue]
    coverage: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def passing(self) -> Review:
        if self.verdict == "pass" and self.issues:
            raise ValueError("pass cannot contain issues")
        if self.verdict == "revise" and not self.issues:
            raise ValueError("revise requires issues")
        if len({i.issue_id for i in self.issues}) != len(self.issues):
            raise ValueError("duplicate review issue_id")
        return self


class ConsistentReview(Strict):
    verdict: Literal["pass", "revise"]
    retractions: list[ReviewRetraction] = Field(default_factory=list, max_length=64)
    issues: list[ReviewRequirement]
    coverage: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def passing(self) -> ConsistentReview:
        if self.verdict == "pass" and self.issues:
            raise ValueError("pass cannot contain issues")
        if self.verdict == "revise" and not self.issues:
            raise ValueError("revise requires issues")
        if len({i.issue_id for i in self.issues}) != len(self.issues):
            raise ValueError("duplicate review issue_id")
        return self


def member_position_errors(member: Member) -> list[str]:
    """Check separation without guessing chemistry or rewriting source numbering."""
    errors: list[str] = []
    located = re.compile(r"^(\d+[a-z]?[′'″]*(?:\s*[,/]\s*\d+[a-z]?[′'″]*)*)\s*-\s*([A-Za-z].*)$")
    for site, position in member.positions.items():
        if not position.strip() or located.fullmatch(position.strip()):
            errors.append(f"{member.variant_id}: positions.{site} must contain locants only, not a group")
        value = member.substituents.get(site)
        if (
            isinstance(value, TextValue)
            and (match := located.fullmatch(value.text.strip()))
            and position.strip() == match[1]
            and member.source_row.get(site) == value.text
        ):
            errors.append(
                f"{member.variant_id}: substituents.{site} repeats its scaffold locant; split the group and preserve source_row"
            )
    return errors


def route_gate(
    route: Route, molecule_indices: set[int], catalog_indices: dict[str, set[int]] | None = None
) -> list[str]:
    errors: list[str] = []
    variants: set[str] = set()
    if not route.nodes or not route.steps:
        errors.append("route must contain nodes and steps")
    if any(g.status != "resolved" for g in route.unresolved):
        errors.append("unresolved gaps remain")
    for key, node in route.nodes.items():
        if not node.evidence:
            errors.append(f"{key}: node evidence required")
        if any(reference in route.evidence for reference in node.references):
            errors.append(
                f"{key}: references must contain source compound labels/ranges, not evidence IDs; use distinct evidence keys if a source label has the same spelling"
            )
        indices = (
            (catalog_indices or {}).get(node.catalog_ref, set()) if node.catalog_ref else molecule_indices
        )
        if node.catalog_ref and node.catalog_ref not in (catalog_indices or {}):
            errors.append(f"{key}: catalog was not registered in task materials")
        if node.molecule_index is not None and node.molecule_index not in indices:
            errors.append(f"{key}: molecule index is absent from source catalog")
        if node.kind == "unresolved":
            errors.append(f"{key}: unresolved node")
        if node.kind == "reference_only" and node.molecule_index is not None:
            errors.append(f"{key}: reference_only must not invent an index")
        if not has_required_members(node):
            errors.append(f"{key}: generic members missing")
        if node.kind == "generic" and node.references:
            expected: set[str] = set()
            numeric = True
            for reference in node.references:
                for part in re.split(r"[,，;；]", reference):
                    interval = re.fullmatch(r"\s*(\d{1,6})\s*[-–−]\s*(\d{1,6})\s*", part)
                    single = re.fullmatch(r"\s*(\d{1,6})\s*", part)
                    if interval:
                        lower, upper = sorted((int(interval[1]), int(interval[2])))
                        if upper - lower >= 512:
                            errors.append(f"{key}: member range exceeds supported budget")
                        else:
                            expected.update(str(i) for i in range(lower, upper + 1))
                    elif single:
                        expected.add(str(int(single[1])))
                    else:
                        numeric = False
            if numeric and {g.reference for g in node.groups} != expected:
                errors.append(f"{key}: explicitly numbered members are not completely expanded")
        if node.variable_definitions and node.variable_definitions.member_mapping_status in {
            "unresolved",
            "partial",
        }:
            errors.append(f"{key}: member mapping is not complete; supplement before review")
        for member in node.groups:
            errors.extend(member_position_errors(member))
            scaffold_indices = (
                (catalog_indices or {}).get(member.scaffold.catalog_ref, set())
                if member.scaffold.catalog_ref
                else molecule_indices
            )
            if (
                member.scaffold.molecule_index is not None
                and member.scaffold.molecule_index not in scaffold_indices
            ):
                errors.append(f"{member.variant_id}: scaffold index or catalog missing")
            for value in member.substituents.values():
                if isinstance(value, MoleculeValue):
                    value_indices = (
                        (catalog_indices or {}).get(value.catalog_ref, set())
                        if value.catalog_ref
                        else molecule_indices
                    )
                    if value.molecule_index is None or value.molecule_index not in value_indices:
                        errors.append(f"{member.variant_id}: substituent molecule missing from its catalog")
            if member.variant_id in variants:
                errors.append(f"duplicate variant_id: {member.variant_id}")
            variants.add(member.variant_id)
            if any(isinstance(v, UnknownValue) for v in member.substituents.values()):
                errors.append(f"{member.variant_id}: unknown substituent")
            if not member.evidence:
                errors.append(f"{member.variant_id}: member evidence required")
    for key, step in route.steps.items():
        if not step.evidence:
            errors.append(f"{key}: step evidence required")
        if any(n not in route.nodes for n in step.reactants + step.products):
            errors.append(f"{key}: dangling endpoint")
        if step.direction == "unknown" or step.conditions_status == "unreadable":
            errors.append(f"{key}: unreadable direction or conditions")
        if (step.conditions_status == "reported") != bool(step.conditions):
            errors.append(f"{key}: inconsistent conditions")

    def check(value: Any) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if k == "evidence" and isinstance(v, list):
                    errors.extend(f"missing evidence {e}" for e in v if e not in route.evidence)
                else:
                    check(v)
        elif isinstance(value, list):
            for v in value:
                check(v)

    check(route.model_dump())
    return errors
