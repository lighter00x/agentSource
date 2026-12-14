"""Evidence-bound graph operation plans, independent of documents and image types."""

from __future__ import annotations

import hashlib
import importlib
import itertools
import math
import re
import string
import unicodedata
from dataclasses import dataclass
from typing import Any

from .contracts import (
    AssemblyInput,
    Candidate,
    Diagnostic,
    Fragment,
    FragmentExpression,
    FragmentRef,
    Member,
    MemberResult,
    MemberStatus,
    Target,
)

_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_PREFIXES = (
    ("SO2", "S(=O)(=O)"),
    ("CO2", "C(=O)O"),
    ("CO", "C(=O)"),
    ("SO", "S(=O)"),
    ("CH2", "C"),
    ("CF2", "C(F)(F)"),
    ("NH", "N"),
    ("N", "N"),
    ("O", "O"),
    ("S", "S"),
)


def normalized(text: str) -> str:
    return unicodedata.normalize("NFC", text.translate(_SUBSCRIPTS)).strip()


def locant(text: str) -> str:
    return normalized(text).replace("'", "′").replace("’", "′")


def chain(text: str, chem: Any, helpers: Any, *, depth: int = 0) -> str:
    """Known abbreviations, explicit SMILES and bounded conventional prefixes."""
    from .worker import AssemblyIssue, parse_mol

    text = normalized(text)
    if depth > 8:
        raise AssemblyIssue("DEFINITION_DEPTH", "Condensed fragment nesting exceeds 8")
    known = helpers.get_abbrev_smi().get(text)
    if known is not None:
        return str(known)
    try:
        parse_mol(chem, text)
        return text
    except AssemblyIssue:
        pass
    # A terminal halomethyl group has one external bond: H + halogens = 3.
    # Resolve condensed formulas deterministically, including mixed halogens.
    halo = re.fullmatch(r"C(H([1-3])?)?((?:(?:Cl|Br|F|I)[1-3]?)+)", text)
    if halo:
        hydrogens = int(halo[2] or "1") if halo[1] else 0
        atoms = [
            element
            for element, count in re.findall(r"(Cl|Br|F|I)([1-3]?)", halo[3])
            for _ in range(int(count or "1"))
        ]
        if hydrogens + len(atoms) != 3:
            raise AssemblyIssue(
                "UNSUPPORTED_DEFINITION", "A terminal halomethyl group requires H + halogens = 3"
            )
        result = "C" + "".join(f"({element})" for element in atoms)
        parse_mol(chem, result)
        return result
    # Conventional sulfoximine imino notation specifies a double bond to N.
    # Unknown branch grammar is rejected rather than treated as a single bond.
    match = re.fullmatch(r"SO\((N[^()]*)\)([^()]+)", text)
    if match:
        imino, tail = match.groups()
        imine = "N" if imino == "NH" else chain(imino, chem, helpers, depth=depth + 1)
        suffix = chain(tail, chem, helpers, depth=depth + 1)
        result = f"S(=O)(={imine}){suffix}"
        parse_mol(chem, result)
        return result
    for prefix, value in _PREFIXES:
        if text.startswith(prefix) and len(text) > len(prefix):
            suffix = chain(text[len(prefix) :], chem, helpers, depth=depth + 1)
            if "*" in suffix or "." in suffix:
                raise AssemblyIssue("UNSUPPORTED_DEFINITION", "Composite suffix needs one implicit anchor")
            result = value + suffix
            parse_mol(chem, result)
            return result
    raise AssemblyIssue(
        "UNSUPPORTED_DEFINITION", "Unknown condensed group; supply an explicit ported fragment"
    )


def ported(text: str, chem: Any, helpers: Any) -> str:
    from .worker import AssemblyIssue, fragment_smiles, parse_mol

    smiles = chain(text, chem, helpers)
    mol = parse_mol(chem, smiles)
    if mol.GetNumAtoms() > 512:
        raise AssemblyIssue("ATOM_LIMIT", "Fragment exceeds 512 atoms")
    if any(a.GetAtomMapNum() for a in mol.GetAtoms()):
        raise AssemblyIssue("FRAGMENT_MAP_CONFLICT", "Fragment maps belong to a different namespace")
    if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        return fragment_smiles(Fragment(smiles=smiles), chem)
    if len(chem.GetMolFrags(mol)) != 1:
        raise AssemblyIssue("UNSUPPORTED_ATTACHMENT", "A substituent must be one connected fragment")
    editable = chem.RWMol(mol)
    anchor = editable.GetAtomWithIdx(0)
    if anchor.GetNumExplicitHs():
        anchor.SetNumExplicitHs(anchor.GetNumExplicitHs() - 1)
    dummy = editable.AddAtom(chem.Atom(0))
    editable.AddBond(0, dummy, chem.BondType.SINGLE)
    try:
        chem.SanitizeMol(editable)
    except (ValueError, RuntimeError) as exc:
        raise AssemblyIssue("INVALID_ATTACHMENT", "Definition cannot accept its external bond") from exc
    return str(chem.MolToSmiles(editable, canonical=False, isomericSmiles=True))


def atom_state(value: str, chem: Any) -> tuple[int, int, int]:
    """Element/hydrogen/charge state: not an appended substituent."""
    from .worker import AssemblyIssue

    value = normalized(value)
    match = re.fullmatch(r"([A-Z][a-z]?)(?:H([0-3])?)?([+-])?", value)
    if not match:
        raise AssemblyIssue("UNSUPPORTED_ATOM_TYPE", "Expected an element with optional H count and charge")
    element, count, sign = match.groups()
    try:
        number = int(chem.GetPeriodicTable().GetAtomicNumber(element))
    except RuntimeError as exc:
        raise AssemblyIssue("UNSUPPORTED_ATOM_TYPE", "Unknown element") from exc
    if not number:
        raise AssemblyIssue("UNSUPPORTED_ATOM_TYPE", "A real element is required")
    hydrogens = int(count or 1) if "H" in value[len(element) :] else 0
    return number, hydrogens, {None: 0, "+": 1, "-": -1}[sign]


def field_name(text: str) -> str:
    return text.replace("[", "").replace("]", "").strip()


def lookup(values: dict[str, str | int], label: str, used: set[str]) -> str:
    from .worker import AssemblyIssue

    key = field_name(label)
    if key not in values:
        raise AssemblyIssue("MISSING_DEFINITION", "Operation needs a member definition", label)
    used.add(key)
    value = values[key]
    if not isinstance(value, str):
        raise AssemblyIssue("UNSUPPORTED_DEFINITION", "Graph operations require text or a fragment", label)
    return value


def expression(
    spec: FragmentExpression, values: dict[str, str | int], used: set[str], chem: Any, helpers: Any
) -> str:
    from .worker import AssemblyIssue, fragment_smiles

    if spec.smiles is not None:
        result = fragment_smiles(Fragment(smiles=spec.smiles), chem)
        return ported(result, chem, helpers)
    if spec.definition is not None:
        return ported(lookup(values, spec.definition, used), chem, helpers)
    if spec.template is None:
        raise AssemblyIssue("INVALID_EXPRESSION", "Fragment expression has no source")
    rendered = []
    for literal, label, format_spec, conversion in string.Formatter().parse(spec.template):
        rendered.append(literal)
        if label is None:
            continue
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", label) or format_spec or conversion:
            raise AssemblyIssue("INVALID_TEMPLATE", "Only simple atom-token placeholders are allowed")
        value = normalized(lookup(values, label, used))
        if value == "H":
            rendered.append("[H]")
        elif re.fullmatch(r"[A-Z][a-z]?", value):
            atom_state(value, chem)
            rendered.append(value)
        else:
            raise AssemblyIssue(
                "UNSUPPORTED_TEMPLATE_VALUE", "Template variables must be element tokens", label
            )
    return ported(fragment_smiles(Fragment(smiles="".join(rendered)), chem), chem, helpers)


def target_maps(target: Target, member: Member, request: AssemblyInput) -> list[int]:
    from .worker import AssemblyIssue

    plan = request.adaptation
    assert plan is not None
    if target.atom_map is not None:
        return [target.atom_map]
    assert target.position_key is not None
    position = member.positions.get(target.position_key)
    if position is None:
        raise AssemblyIssue("POSITION_REQUIRED", "Member position is missing", target.position_key)
    mapping = {locant(k): v for k, v in plan.position_map.items()}
    value = mapping.get(locant(position))
    if value is None:
        raise AssemblyIssue("POSITION_MAPPING_REQUIRED", "No verified atom map for the locant", position)
    return [value] if isinstance(value, int) else list(dict.fromkeys(value))


def validate_plan(request: AssemblyInput, chem: Any) -> Any:
    from .worker import AssemblyIssue, parse_mol

    plan = request.adaptation
    assert plan is not None
    if hashlib.sha256(request.scaffold_esmiles.encode()).hexdigest() != plan.source_esmiles_sha256:
        raise AssemblyIssue("STALE_ADAPTATION", "Plan is not bound to this source E-SMILES")
    if request.repeat_policy != "best_effort" or request.terminal_policy != "preserve":
        raise AssemblyIssue(
            "ADAPTATION_POLICY_CONFLICT",
            "Repeat/terminal policies apply to legacy E-SMILES mode; planned operations must express their own topology",
        )
    source_base = request.scaffold_esmiles.split("<sep>", 1)[0]
    if (
        any(token in request.scaffold_esmiles for token in ("<x>", "<g>", "<v>", "<s>", "|Sg:"))
        or any(token in source_base for token in ("@", "/", "\\"))
        or re.search(r"\[\d+[A-Za-z]", request.scaffold_esmiles)
    ):
        raise AssemblyIssue(
            "ANNOTATION_MIGRATION_REQUIRED",
            "Adaptation cannot silently discard source stereo, isotope, repeat or virtual annotations; use legacy mode or explicit future migration support",
        )
    mol = parse_mol(chem, plan.base_smiles)
    if mol.GetNumAtoms() > 512:
        raise AssemblyIssue("ATOM_LIMIT", "Adapted scaffold exceeds 512 atoms")
    maps = [a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomMapNum()]
    if not maps or len(maps) != len(set(maps)):
        raise AssemblyIssue("INVALID_ATOM_MAPS", "Scaffold needs unique nonzero atom maps")
    positions = [locant(k) for k in plan.position_map]
    if len(positions) != len(set(positions)):
        raise AssemblyIssue("AMBIGUOUS_POSITION_MAP", "Locant aliases collide")
    for choices in plan.position_map.values():
        if not set([choices] if isinstance(choices, int) else choices) <= set(maps):
            raise AssemblyIssue("INVALID_POSITION_MAP", "Position map references an absent atom")
    return mol


def apply_atom(mol: Any, index: int, value: str, chem: Any) -> None:
    from .worker import AssemblyIssue

    number, hydrogens, charge = atom_state(value, chem)
    atom = mol.GetAtomWithIdx(index)
    if atom.GetIsotope():
        raise AssemblyIssue(
            "ISOTOPE_REPLACEMENT_REQUIRES_REVIEW", "Do not implicitly transfer isotopes between elements"
        )
    atom.SetAtomicNum(number)
    atom.SetFormalCharge(charge)
    atom.SetNumExplicitHs(hydrogens)
    atom.SetNoImplicit(True)
    atom.UpdatePropertyCache(strict=False)


@dataclass
class Prepared:
    kind: str
    value: str
    maps: list[int]
    skip: bool


Trace = list[dict[str, str | int | bool | None]]


def prepare(
    member: Member, request: AssemblyInput, values: dict[str, str | int], chem: Any, helpers: Any
) -> tuple[list[Prepared], list[Diagnostic]]:
    from .worker import AssemblyIssue, parse_mol

    assert request.adaptation is not None
    operations = []
    diagnostics = []
    used: set[str] = set()
    for i, op in enumerate(request.adaptation.operations):
        try:
            if op.kind == "replace_atom":
                value = lookup(values, op.definition, used)
                atom_state(value, chem)
                skip = False
            else:
                value = expression(op.fragment, values, used, chem, helpers)
                fragment = parse_mol(chem, value)
                skip = sorted(a.GetAtomicNum() for a in fragment.GetAtoms()) == [0, 1] and not any(
                    a.GetIsotope() for a in fragment.GetAtoms()
                )
            maps = [] if skip else target_maps(op.target, member, request)
            operations.append(Prepared(op.kind, value, maps, skip))
        except (ValueError, RuntimeError) as exc:
            diagnostics.append(
                Diagnostic(
                    code=exc.code if isinstance(exc, AssemblyIssue) else "INVALID_EXPRESSION",
                    message=f"operation {i}: {exc}",
                    label=exc.label if isinstance(exc, AssemblyIssue) else None,
                )
            )
    unused = set(values) - used
    if unused:
        diagnostics.append(
            Diagnostic(
                code="UNUSED_DEFINITIONS", message="No operation consumes: " + ", ".join(sorted(unused))
            )
        )
    position_keys = {op.target.position_key for op in request.adaptation.operations}
    if unused_positions := set(member.positions) - position_keys:
        diagnostics.append(
            Diagnostic(
                code="UNUSED_POSITIONS",
                message="No operation consumes positions: " + ", ".join(sorted(unused_positions)),
            )
        )
    return operations, diagnostics


def execute(base: Any, prepared: list[Prepared], chem: Any, maximum: int) -> list[tuple[Any, Trace]]:
    from .worker import AssemblyIssue

    if math.prod(max(1, len(p.maps)) for p in prepared) > maximum:
        raise AssemblyIssue("OUTPUT_LIMIT", "Position alternatives exceed member budget")
    states: list[tuple[Any, Trace]] = [(chem.RWMol(base), [])]
    glue = importlib.import_module("molparser.utils.markush")._attach_fragment
    for op in prepared:
        next_states = []
        for mol, trace in states:
            if op.skip:
                next_states.append(
                    (mol, trace + [{"kind": op.kind, "target_atom_map": None, "value": "H", "skipped": True}])
                )
                continue
            for atom_map in op.maps:
                copy = chem.RWMol(mol)
                atoms = [a for a in copy.GetAtoms() if a.GetAtomMapNum() == atom_map]
                if len(atoms) != 1:
                    raise AssemblyIssue("ATOM_MAP_REQUIRED", "Operation map does not exist uniquely")
                atom = atoms[0]
                if op.kind == "replace_atom":
                    apply_atom(copy, atom.GetIdx(), op.value, chem)
                else:
                    if atom.GetTotalNumHs() < 1:
                        raise AssemblyIssue("SITE_OCCUPIED", "Attachment site has no replaceable hydrogen")
                    if atom.GetNumExplicitHs():
                        atom.SetNumExplicitHs(atom.GetNumExplicitHs() - 1)
                    glue(copy, atom.GetIdx(), op.value)
                copy.UpdatePropertyCache(strict=False)
                next_states.append(
                    (
                        copy,
                        trace
                        + [
                            {
                                "kind": op.kind,
                                "target_atom_map": atom_map,
                                "value": op.value,
                                "skipped": False,
                            }
                        ],
                    )
                )
        states = next_states
    return states


def assemble_planned(
    member: Member, request: AssemblyInput, base: Any, utils: Any, chem: Any, helpers: Any
) -> MemberResult:
    from .worker import AssemblyIssue, candidate, fragment_smiles

    assert request.adaptation is not None
    values: dict[str, str | int | list[str]] = {}
    evidence = list(dict.fromkeys(member.evidence_refs + request.adaptation.evidence_refs))
    diagnostics: list[Diagnostic] = []
    candidates: dict[str, Candidate] = {}
    status: MemberStatus
    expanded_states = 0
    try:
        for label, definition in member.definitions.items():
            if isinstance(definition, FragmentRef):
                fragment = request.fragments.get(definition.fragment_id)
                if fragment is None:
                    raise AssemblyIssue("FRAGMENT_NOT_FOUND", "Referenced fragment is absent", label)
                values[field_name(label)] = fragment_smiles(fragment, chem)
                evidence.extend(fragment.evidence_refs)
            elif isinstance(definition, list):
                values[field_name(label)] = [normalized(v) for v in definition]
            else:
                values[field_name(label)] = (
                    normalized(definition) if isinstance(definition, str) else definition
                )
        choices = [v if isinstance(v, list) else [v] for v in values.values()]
        if math.prod(map(len, choices)) > request.max_outputs_per_member:
            raise AssemblyIssue("OUTPUT_LIMIT", "Definition combinations exceed member budget")
        for combination in itertools.product(*choices):
            branch = dict(zip(values, combination, strict=True))
            operations, errors = prepare(member, request, branch, chem, helpers)
            diagnostics.extend(errors)
            if errors:
                continue
            expanded_states += math.prod(max(1, len(op.maps)) for op in operations)
            if expanded_states > request.max_outputs_per_member:
                raise AssemblyIssue(
                    "OUTPUT_LIMIT", "Combined definition/position expansion exceeds member budget"
                )
            try:
                states = execute(base, operations, chem, request.max_outputs_per_member)
                for mol, trace in states:
                    chem.SanitizeMol(mol)
                    for atom in mol.GetAtoms():
                        atom.SetAtomMapNum(0)
                    mol = chem.RemoveHs(mol)
                    item = candidate(
                        str(chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)), utils, chem
                    )
                    item.operations = trace
                    candidates[item.esmiles] = item
                    if len(candidates) > request.max_outputs_per_member:
                        raise AssemblyIssue("OUTPUT_LIMIT", "Distinct candidates exceed member budget")
            except (ValueError, RuntimeError) as exc:
                diagnostics.append(
                    Diagnostic(
                        code=exc.code if isinstance(exc, AssemblyIssue) else "INVALID_RESULT",
                        message=str(exc)[:1000],
                    )
                )
        if diagnostics:
            missing = {
                "POSITION_REQUIRED",
                "POSITION_MAPPING_REQUIRED",
                "MISSING_DEFINITION",
                "FRAGMENT_NOT_FOUND",
                "ATTACHMENT_REQUIRED",
                "ATOM_MAP_REQUIRED",
            }
            status = "needs_input" if all(d.code in missing for d in diagnostics) else "unsupported"
            if any(d.code in {"OUTPUT_LIMIT", "ATOM_LIMIT", "INVALID_RESULT"} for d in diagnostics):
                status = "failed"
        elif not candidates or any(not c.is_concrete for c in candidates.values()):
            status = "needs_input"
            diagnostics.append(
                Diagnostic(
                    code="RESIDUAL_STRUCTURE", message="Adapted result is not a complete concrete structure"
                )
            )
        elif len(candidates) > 1:
            status = "ambiguous"
            diagnostics.append(
                Diagnostic(code="MULTIPLE_CANDIDATES", message="Position/definition alternatives remain")
            )
        else:
            status = "resolved"
    except (ValueError, RuntimeError) as exc:
        code = exc.code if isinstance(exc, AssemblyIssue) else "GRAPH_OPERATION_FAILED"
        if code in {"FRAGMENT_NOT_FOUND", "ATTACHMENT_REQUIRED"}:
            status = "needs_input"
        elif code in {"OUTPUT_LIMIT", "ATOM_LIMIT", "GRAPH_OPERATION_FAILED"}:
            status = "failed"
        else:
            status = "unsupported"
        diagnostics.append(Diagnostic(code=code, message=str(exc)[:1000]))
    return MemberResult(
        member_id=member.member_id,
        status=status,
        definitions=values,
        evidence_refs=list(dict.fromkeys(evidence)),
        candidates=sorted(candidates.values(), key=lambda c: c.esmiles),
        diagnostics=diagnostics,
        positions=member.positions,
    )
