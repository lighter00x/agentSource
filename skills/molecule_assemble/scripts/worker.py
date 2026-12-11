"""Bounded child process for the pinned MolParser chemical graph operations.

This process is a cancellation boundary, not a security sandbox.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import itertools
import json
import math
import re
import sys
from typing import Any

from .contracts import (
    AssemblyInput,
    AssemblyOutput,
    AssemblyStatus,
    Candidate,
    Diagnostic,
    Fragment,
    FragmentRef,
    Member,
    MemberResult,
    MemberStatus,
)

MOLPARSER_COMMIT = "380367c87d8b5fbbaed492cc8cab0c605908aa6b"
MAX_INPUT_ATOMS = 512
MAX_RESULT_ATOMS = 4096


class AssemblyIssue(ValueError):
    def __init__(self, code: str, message: str, label: str | None = None) -> None:
        super().__init__(message)
        self.code, self.label = code, label


def parse_mol(chem: Any, smiles: str) -> Any:
    params = chem.SmilesParserParams()
    params.removeHs = False
    params.parseName = False
    if any(c.isspace() for c in smiles):
        raise AssemblyIssue("INVALID_SMILES", "SMILES must not contain names or whitespace")
    mol = chem.MolFromSmiles(smiles, params)
    if mol is None or mol.GetNumAtoms() == 0:
        raise AssemblyIssue("INVALID_SMILES", "SMILES cannot be parsed and sanitized")
    return mol


def check_extension(caption: str, translator: Any, *, nested: bool = False) -> None:
    """Reject annotations the upstream permissive parser could silently ignore."""
    if "<sep>" not in caption:
        return
    _, trailing = caption.split("<sep>", 1)
    for match in re.finditer(r"<s>(.*?)</s>", trailing, re.DOTALL):
        if nested or "<s>" in match.group(1):
            raise AssemblyIssue("UNSUPPORTED_ANNOTATION", "Nested <s> records are unsupported")
        check_extension(match.group(1), translator, nested=True)
    remainder = re.sub(r"<s>.*?</s>", "", trailing, flags=re.DOTALL)
    pattern = r"<(a|c|d|r|g|v|x)>(.*?)</\1>"
    for match in re.finditer(pattern, remainder, re.DOTALL):
        tag, value = match.group(1), match.group(2)
        if tag in {"a", "c", "d", "r"} and not translator.parse_groups(match.group(0)):
            raise AssemblyIssue("INVALID_ANNOTATION", "An atom/ring annotation cannot be interpreted")
        if not value:
            raise AssemblyIssue("INVALID_ANNOTATION", "Empty annotation payload")
    remainder = re.sub(pattern, "", remainder, flags=re.DOTALL)
    remainder = re.sub(r"\|Sg:[^|]+\|", "", remainder)
    if remainder.strip():
        raise AssemblyIssue("UNSUPPORTED_ANNOTATION", "Unrecognized or malformed E-SMILES annotation")


def engine() -> tuple[Any, Any, Any, dict[str, str]]:
    try:
        distribution = importlib.metadata.distribution("molparser")
        direct = json.loads(distribution.read_text("direct_url.json") or "{}")
        actual_commit = direct.get("vcs_info", {}).get("commit_id")
        if actual_commit != MOLPARSER_COMMIT:
            raise RuntimeError("ENGINE_VERSION_MISMATCH: install uv sync --extra molecule-assembly")
        utils = importlib.import_module("molparser.utils")
        chem = importlib.import_module("rdkit.Chem")
        helpers = importlib.import_module("molparser.utils.chem_utils")
    except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
        raise RuntimeError("ASSEMBLY_DEPENDENCY_MISSING: run uv sync --extra molecule-assembly") from exc
    return (
        utils,
        chem,
        helpers,
        {
            "name": "MolParser",
            "version": distribution.version,
            "commit": MOLPARSER_COMMIT,
            "rdkit_version": importlib.metadata.version("rdkit"),
        },
    )


def fragment_smiles(fragment: Fragment, chem: Any) -> str:
    mol = parse_mol(chem, fragment.smiles)
    if mol.GetNumAtoms() > MAX_INPUT_ATOMS:
        raise AssemblyIssue("ATOM_LIMIT", "Fragment exceeds 512 atoms")
    dummies = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    if dummies:
        if fragment.attachment_atom is not None:
            raise AssemblyIssue("AMBIGUOUS_ATTACHMENT", "Use either one '*' port or attachment_atom")
        if len(dummies) != 1 or dummies[0].GetDegree() != 1:
            raise AssemblyIssue("UNSUPPORTED_ATTACHMENT", "A fragment needs exactly one terminal '*' port")
        bond = next(iter(dummies[0].GetBonds()))
        if bond.GetBondType() != chem.BondType.SINGLE:
            raise AssemblyIssue("UNSUPPORTED_ATTACHMENT", "Fragment '*' port must have one single bond")
        return fragment.smiles
    if fragment.attachment_atom is None:
        raise AssemblyIssue(
            "ATTACHMENT_REQUIRED", "Provide attachment_atom or one explicit '*' fragment port"
        )
    if fragment.attachment_atom >= mol.GetNumAtoms():
        raise AssemblyIssue("ATTACHMENT_OUT_OF_RANGE", "attachment_atom does not exist in fragment")
    anchor = mol.GetAtomWithIdx(fragment.attachment_atom)
    if anchor.GetTotalNumHs() < 1:
        raise AssemblyIssue(
            "UNSUPPORTED_ATTACHMENT", "Explicit attachment_atom must have a replaceable hydrogen"
        )
    editable = chem.RWMol(mol)
    anchor = editable.GetAtomWithIdx(fragment.attachment_atom)
    if anchor.GetNumExplicitHs():
        anchor.SetNumExplicitHs(anchor.GetNumExplicitHs() - 1)
    port = editable.AddAtom(chem.Atom(0))
    editable.AddBond(fragment.attachment_atom, port, chem.BondType.SINGLE)
    try:
        chem.SanitizeMol(editable)
    except (ValueError, RuntimeError) as exc:
        raise AssemblyIssue("INVALID_ATTACHMENT", "Fragment cannot accept a bond at attachment_atom") from exc
    # Keep original atom order. The added port must not silently reverse stereo.
    return str(chem.MolToSmiles(editable, canonical=False, isomericSmiles=True))


def resolved_definitions(
    member: Member, request: AssemblyInput, chem: Any, helpers: Any
) -> tuple[dict[str, str | int | list[str]], list[str]]:
    from .adaptation import chain, normalized

    definitions: dict[str, str | int | list[str]] = {}
    evidence = list(member.evidence_refs)
    extension = request.scaffold_esmiles.partition("<sep>")[2].replace("[", "").replace("]", "")
    for label, value in member.definitions.items():
        normalized_label = label.replace("[", "").replace("]", "").strip()
        if normalized_label not in extension:
            raise AssemblyIssue(
                "DEFINITION_NOT_IN_SCAFFOLD", "Definition label is absent from scaffold annotations", label
            )
        if isinstance(value, FragmentRef):
            fragment = request.fragments.get(value.fragment_id)
            if fragment is None:
                raise AssemblyIssue("FRAGMENT_NOT_FOUND", f"No fragment named {value.fragment_id}", label)
            definitions[label] = fragment_smiles(fragment, chem)
            evidence.extend(fragment.evidence_refs)
        else:
            definitions[label] = value
        resolved = definitions[label]
        if isinstance(resolved, int):
            continue
        converted: list[str] = []
        for text in [resolved] if isinstance(resolved, str) else resolved:
            text = normalized(text)
            if text.isdigit():  # A count used by ?n / |Sg:n|, not a molecular fragment.
                if not 1 <= int(text) <= 64:
                    raise AssemblyIssue("REPEAT_LIMIT", "Repeat counts must be in 1..64", label)
                converted.append(text)
                continue
            if re.fullmatch(r"\d+(?:-\d+)?", text):
                if max(map(int, text.split("-"))) > 64:
                    raise AssemblyIssue("REPEAT_LIMIT", "Repeat count ranges cannot exceed 64", label)
                converted.append(text)
                continue
            try:
                concrete = chain(text, chem, helpers)
                mol = parse_mol(chem, concrete)
            except AssemblyIssue as exc:
                raise AssemblyIssue(
                    "UNSUPPORTED_DEFINITION",
                    "Unknown abbreviation or invalid SMILES; supply an explicit fragment with a known port",
                    label,
                ) from exc
            converted.append(text if text in helpers.get_abbrev_smi() else concrete)
            if mol.GetNumAtoms() > MAX_INPUT_ATOMS:
                raise AssemblyIssue("ATOM_LIMIT", "Definition exceeds 512 atoms", label)
            dummies = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
            if dummies and (len(dummies) != 1 or dummies[0].GetDegree() != 1):
                raise AssemblyIssue(
                    "UNSUPPORTED_ATTACHMENT", "Definition is not a single-port fragment", label
                )
        definitions[label] = converted[0] if isinstance(resolved, str) else converted
    return definitions, list(dict.fromkeys(evidence))


def check_repeats(request: AssemblyInput, definitions: dict[str, str | int | list[str]]) -> None:
    bounds = []
    for match in re.finditer(r"\?([^<]+)|\|Sg:([^|]+)\|", request.scaffold_esmiles):
        label = match.group(1) or match.group(2)
        value = definitions.get(label, label)
        choices = value if isinstance(value, list) else [str(value)]
        numbers = [int(n) for text in choices for n in re.findall(r"\d+", text)]
        if any(n > 64 for n in numbers):
            raise AssemblyIssue("REPEAT_LIMIT", "A repeat count exceeds 64")
        if numbers:
            bounds.append(max(numbers))
    if math.prod(bounds) > 64:
        raise AssemblyIssue("REPEAT_LIMIT", "Combined physical repeat bound exceeds 64")


def candidate(raw: str, utils: Any, chem: Any) -> Candidate:
    if len(raw.encode()) > 16384:
        raise AssemblyIssue("OUTPUT_LIMIT", "One candidate exceeds 16 KiB")
    base, _, trailing = raw.partition("<sep>")
    mol = parse_mol(chem, base)
    if mol.GetNumAtoms() > MAX_RESULT_ATOMS:
        raise AssemblyIssue("ATOM_LIMIT", "Result exceeds 4096 atoms")
    # Do not use best-effort postprocess to turn a residual result into success.
    concrete = not trailing and all(a.GetAtomicNum() != 0 and not a.HasQuery() for a in mol.GetAtoms())
    concrete = concrete and all(
        not b.HasQuery() and b.GetBondType() != chem.BondType.UNSPECIFIED for b in mol.GetBonds()
    )
    concrete = concrete and not any(a.GetNumRadicalElectrons() for a in mol.GetAtoms())
    smiles = str(chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)) if concrete else None
    return Candidate(
        esmiles=f"{smiles}<sep>" if concrete else raw,
        smiles=smiles,
        atom_count=mol.GetNumAtoms(),
        graph_validated=True,
        is_concrete=concrete,
        residual_annotations=trailing,
    )


def assemble_member(
    member: Member, request: AssemblyInput, utils: Any, chem: Any, helpers: Any
) -> MemberResult:
    definitions: dict[str, str | int | list[str]] = {}
    evidence = member.evidence_refs
    candidates: dict[str, Candidate] = {}
    diagnostics = []
    status: MemberStatus
    try:
        if member.positions:
            raise AssemblyIssue(
                "ADAPTATION_REQUIRED", "Position constraints need an explicit adaptation plan"
            )
        definitions, evidence = resolved_definitions(member, request, chem, helpers)
        check_repeats(request, definitions)
        labels = list(definitions)
        choices = [value if isinstance(value, list) else [value] for value in definitions.values()]
        if math.prod(map(len, choices)) > request.max_outputs_per_member:
            raise AssemblyIssue("OUTPUT_LIMIT", "Definition combinations exceed max_outputs_per_member")
        # Run explicit alternatives independently: one invalid branch must not be
        # silently discarded by the upstream library's best-effort collection.
        for values in itertools.product(*choices):
            branch = dict(zip(labels, values, strict=True))
            try:
                output = utils.substitute_markush(
                    request.scaffold_esmiles,
                    branch,
                    max_outputs=request.max_outputs_per_member,
                    repeat_policy=request.repeat_policy,
                    terminal_policy=request.terminal_policy,
                )
                raw_candidates = [output] if isinstance(output, str) else output
                if not raw_candidates:
                    raise AssemblyIssue("NO_CANDIDATE", "Engine produced no candidate")
                for raw in raw_candidates:
                    item = candidate(raw, utils, chem)
                    candidates[item.esmiles] = item
                    if len(candidates) > request.max_outputs_per_member:
                        raise AssemblyIssue("OUTPUT_LIMIT", "Distinct results exceed max_outputs_per_member")
            except (ValueError, RuntimeError) as exc:
                code = exc.code if isinstance(exc, AssemblyIssue) else "ENGINE_REJECTED_BRANCH"
                diagnostics.append(Diagnostic(code=code, message=str(exc)[:1000]))
                # Preserve every branch failure; never label survivors as resolved.
        if diagnostics:
            status = "failed"
        elif any(not c.is_concrete for c in candidates.values()):
            status = "needs_input"
            diagnostics.append(
                Diagnostic(
                    code="RESIDUAL_STRUCTURE",
                    message="Unresolved annotations, ports, atom types, query bonds or radicals remain; inspect E-SMILES and provide explicit attachment/definition evidence",
                )
            )
        elif len(candidates) > 1:
            status = "ambiguous"
            diagnostics.append(
                Diagnostic(
                    code="MULTIPLE_CANDIDATES",
                    message="More than one distinct structure; do not choose a candidate without source evidence",
                )
            )
        else:
            status = "resolved"
    except AssemblyIssue as exc:
        status = (
            "needs_input"
            if exc.code
            in {
                "ATTACHMENT_REQUIRED",
                "FRAGMENT_NOT_FOUND",
                "DEFINITION_NOT_IN_SCAFFOLD",
                "ADAPTATION_REQUIRED",
            }
            else "unsupported"
        )
        if exc.code in {"OUTPUT_LIMIT", "REPEAT_LIMIT", "ATOM_LIMIT"}:
            status = "failed"
        diagnostics.append(Diagnostic(code=exc.code, message=str(exc), label=exc.label))
    return MemberResult(
        member_id=member.member_id,
        status=status,
        definitions=definitions,
        evidence_refs=evidence,
        candidates=sorted(candidates.values(), key=lambda c: c.esmiles),
        diagnostics=diagnostics,
        positions=member.positions,
    )


def assemble(request: AssemblyInput) -> AssemblyOutput:
    from .adaptation import assemble_planned, validate_plan

    utils, chem, helpers, provenance = engine()
    if request.adaptation is None:
        check_extension(request.scaffold_esmiles, utils.Translator)
        base = request.scaffold_esmiles.split("<sep>", 1)[0]
        if parse_mol(chem, base).GetNumAtoms() > MAX_INPUT_ATOMS:
            raise AssemblyIssue("ATOM_LIMIT", "Scaffold exceeds 512 atoms")
    adapted_base = validate_plan(request, chem) if request.adaptation is not None else None
    members = []
    total = 0
    for member in request.members:
        result = (
            assemble_planned(member, request, adapted_base, utils, chem, helpers)
            if request.adaptation is not None
            else assemble_member(member, request, utils, chem, helpers)
        )
        total += len(result.candidates)
        if total > request.max_total_outputs:
            raise AssemblyIssue("TOTAL_OUTPUT_LIMIT", "Candidate budget exceeded; no partial delivery")
        members.append(result)
    status: AssemblyStatus = "resolved" if all(m.status == "resolved" for m in members) else "needs_review"
    if all(m.status == "failed" for m in members):
        status = "failed"
    return AssemblyOutput(
        status=status,
        engine=provenance,
        scaffold_esmiles=request.scaffold_esmiles,
        members=members,
        candidate_count=total,
        adaptation=request.adaptation,
    )


def main() -> None:
    try:
        raw = sys.stdin.buffer.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise AssemblyIssue("INPUT_LIMIT", "Request exceeds 256 KiB")
        request = AssemblyInput.model_validate_json(raw)
        print(assemble(request).model_dump_json())
    except Exception as exc:
        print(
            json.dumps(
                {
                    "code": exc.code if isinstance(exc, AssemblyIssue) else type(exc).__name__,
                    "message": str(exc)[:1000],
                }
            ),
            file=sys.stderr,
        )
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
