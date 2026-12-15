"""Compare explicit review requirements across immutable snapshots; no domain labels."""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from drugpaper.json_files.patch import JsonFileError, resolve, tokens


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def evidence_binding(value: dict[str, Any]) -> str:
    return digest({key: item for key, item in value.items() if key != "text"})


def matches(document: Any, issue: dict[str, Any]) -> bool:
    if issue.get("removed_pointer"):
        try:
            resolve(document, issue["removed_pointer"])
        except (ValueError, JsonFileError):
            pass
        else:
            return False
    try:
        value = resolve(document, issue["pointer"])
    except (ValueError, JsonFileError):
        return not issue.get("expected_exists", True)
    return bool(issue.get("expected_exists", True)) and digest(value) == digest(issue["expected_value"])


def renamed_substituent_pointer(
    reviewed: dict[str, Any], current: dict[str, Any], issue: dict[str, Any]
) -> str | None:
    """Recognize a key named after its text value moving within the same member map."""
    pointer = issue["pointer"]
    if not isinstance(pointer, str):
        return None
    parts = tokens(pointer)
    if (
        len(parts) != 7
        or parts[:2] != ["route", "nodes"]
        or parts[3] != "groups"
        or parts[5] != "substituents"
        or not issue.get("expected_exists", True)
    ):
        return None
    old = issue["current_value"]
    expected = issue.get("expected_value")
    if (
        old != {"kind": "text", "text": parts[-1]}
        or not isinstance(expected, dict)
        or expected.get("kind") != "text"
        or not isinstance(name := expected.get("text"), str)
        or name == parts[-1]
    ):
        return None
    parent_pointer = pointer.rsplit("/", 1)[0]
    try:
        prior = resolve(reviewed, parent_pointer)
        after = resolve(current, parent_pointer)
        old_member = resolve(reviewed, parent_pointer.rsplit("/", 1)[0])
        new_member = resolve(current, parent_pointer.rsplit("/", 1)[0])
    except (ValueError, JsonFileError):
        return None
    if (
        not isinstance(prior, dict)
        or not isinstance(after, dict)
        or not isinstance(old_member, dict)
        or not isinstance(new_member, dict)
        or not old_member.get("variant_id")
        or old_member.get("variant_id") != new_member.get("variant_id")
        or prior.get(parts[-1]) != old
        or name in prior
        or after != {**{key: value for key, value in prior.items() if key != parts[-1]}, name: expected}
    ):
        return None
    return parent_pointer + "/" + name.replace("~", "~0").replace("/", "~1")


def active_requirements(reports: list[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    active: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for report in reports:
        if report["kind"] == "issue_pointer_rebinding":
            key = report["issue_key"]
            if key in active:
                original, issue = active[key]
                active[key] = (
                    original,
                    {**issue, "removed_pointer": issue["pointer"], "pointer": report["replacement_pointer"]},
                )
        if report["kind"] != "structure_review":
            continue
        for item in report["result"].get("retractions", []):
            active.pop(f"{item['review_round']}:{item['issue_id']}", None)
        for issue in report["result"]["issues"]:
            active[f"{report['round']}:{issue['issue_id']}"] = (report, issue)
    return active


def review_ledger(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"key": key, "review_round": report["round"], **issue}
        for key, (report, issue) in active_requirements(reports).items()
    ]


def consistency_errors(
    document: dict[str, Any], result: dict[str, Any], reports: list[dict[str, Any]]
) -> list[str]:
    errors: list[str] = []
    active = active_requirements(reports)
    evidence = document["route"]["evidence"]
    seen: set[str] = set()
    for item in result.get("retractions", []):
        key = f"{item['review_round']}:{item['issue_id']}"
        if key not in active or key in seen:
            errors.append(f"INVALID_RETRACTION: unknown or duplicate active issue {key}")
            continue
        seen.add(key)
        old = active[key][0]
        if any(e not in evidence for e in item["evidence"]) or not any(
            evidence_binding(evidence[e]) not in set(old.get("evidence_bindings", {}).values())
            for e in item["evidence"]
            if e in evidence
        ):
            errors.append(f"RETRACTION_REQUIRES_NEW_EVIDENCE: {key}")
            continue
        del active[key]
    for issue in result["issues"]:
        if matches(document, issue):
            errors.append(f"NO_OP_REVIEW: {issue['issue_id']} already satisfies expected_value")
            continue
        proposed = copy.deepcopy(document)
        try:
            path = tokens(issue["pointer"])
            parent = (
                resolve(proposed, "/" + "/".join(p.replace("~", "~0").replace("/", "~1") for p in path[:-1]))
                if len(path) > 1
                else proposed
            )
            key_part: Any = int(path[-1]) if isinstance(parent, list) else path[-1]
            if issue.get("expected_exists", True):
                parent[key_part] = copy.deepcopy(issue["expected_value"])
            else:
                del parent[key_part]
        except (ValueError, JsonFileError, KeyError, IndexError, TypeError):
            errors.append(f"INVALID_PROPOSAL: {issue['issue_id']} cannot apply to its existing pointer")
            continue
        new_path = tokens(issue["pointer"])
        for key, (_, previous) in active.items():
            old_paths = [tokens(previous["pointer"])]
            if previous.get("removed_pointer"):
                old_paths.append(tokens(previous["removed_pointer"]))
            overlaps = any(
                new_path[: len(old_path)] == old_path or old_path[: len(new_path)] == new_path
                for old_path in old_paths
            )
            if overlaps and not matches(proposed, previous):
                errors.append(
                    f"CONTRADICTORY_REVIEW: {issue['issue_id']} reverses {key}; explicitly retract it with new source evidence"
                )
    if result["verdict"] == "pass":
        for key, (_, issue) in active.items():
            if not matches(document, issue):
                errors.append(
                    f"UNRESOLVED_REQUIREMENT: {key}; a pass cannot silently abandon an earlier finding"
                )
    return errors
