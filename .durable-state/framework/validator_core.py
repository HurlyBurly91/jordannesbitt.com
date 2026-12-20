#!/usr/bin/env python3
"""Deterministic validator for durable-state schema 2.

The validator intentionally checks repository-resident state and evidence
relationships only. It does not execute project commands or decide whether a
human judgment is correct.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Iterable, Sequence

SUPPORTED_SCHEMA_VERSION = "2"
EXPERIENCE_FIELD = "Experience-Retrieval"
GENERATED_PATHS = (
    ".dsm-scratch", ".dsm-runs", ".dsm-review", ".experience-index",
    "experience-index.sqlite", "experience-vectors.bin",
)

# A milestone may have a stable uppercase suffix, e.g. M14A.
# Use one grammar for headers, task IDs, references and request headings.
MILESTONE_PATTERN = r"M\d+[A-Z]*"
REQUEST_PATTERN = rf"{MILESTONE_PATTERN}-R\d+"
MILESTONE_RE = re.compile(rf"^{MILESTONE_PATTERN}$")
REQUEST_RE = re.compile(rf"^({REQUEST_PATTERN})$")
TASK_ID_PATTERN = rf"{REQUEST_PATTERN}(?:-F\d+)?-(?:(?:P|D|V|H)\d+|\d+(?:-\d+)*)"
TASK_ID_RE = re.compile(rf"^{TASK_ID_PATTERN}$")
TASK_REF_RE = re.compile(rf"\b({TASK_ID_PATTERN})\b")
REQUEST_HEADING_RE = re.compile(rf"^##\s+({REQUEST_PATTERN})\s+(?:—|-)\s+(.+?)\s*$")
FOLLOWUP_HEADING_RE = re.compile(rf"^###\s+({REQUEST_PATTERN}-F\d+)\s+(.+?)\s*$")
TASK_LINE_RE = re.compile(
    rf"^\s*-\s+\[([ ~?Hx-])\]\s+({TASK_ID_PATTERN})(?:\s+(.*?))?\s*$"
)
FIELD_RE = re.compile(r"^\s*(?:-\s+)?([A-Za-z][A-Za-z0-9-]*):\s*(.*?)\s*$")
LIST_ITEM_RE = re.compile(r"^\s*-\s+(.+?)\s*$")
LIST_MARKER_RE = re.compile(r"(?:[-+*]|\d{1,9}[.)]) +")
FENCE_RE = re.compile(r"(`{3,}|~{3,})")
HEADER_FIELD_RE = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):\s*(.*?)\s*$")

ALLOWED_MILESTONE_STATES = {"NOT_STARTED", "ACTIVE", "BLOCKED", "COMPLETE"}
ALLOWED_PHASES = {
    "IMPLEMENTATION",
    "AUTOMATED_VERIFICATION",
    "HUMAN_VERIFICATION",
    "FOLLOW_UP",
}
ALLOWED_GATES = {
    "FUNCTIONAL",
    "CONSTRAINT",
    "INVARIANT",
    "INTEGRATION",
    "PRESENTATION",
    "HUMAN",
}
ALLOWED_ORACLES = {
    "independent-existing-regression",
    "property-or-invariant",
    "integration-or-end-to-end",
    "static-analysis",
    "same-change-generated-test",
    "external-reference-comparison",
    "human-observation",
}
ALLOWED_CONCLUSION_STATUSES = {
    "OBSERVED",
    "DERIVED",
    "VERIFIED",
    "HUMAN_ACCEPTED",
    "UNKNOWN",
}
REFERENCE_FIELDS = {
    "Requires",
    "Blocked-By",
    "Supersedes",
    "Superseded-By",
    "Verified-By",
    "Covers",
    "Conclusion-Evidence",
}
CONCLUSION_FIELDS = {
    "Conclusion",
    "Conclusion-Status",
    "Conclusion-Scope",
    "Conclusion-Evidence",
    "Conclusion-Limitations",
    "Conclusion-Recheck-On",
}
STRONG_NEGATIVE_RE = re.compile(
    r"\b(impossible|cannot|never|exhausted|no\s+solution|does\s+not\s+work|"
    r"cannot\s+originate|ruled\s+out)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FieldValue:
    value: str
    line: int


@dataclass
class Task:
    task_id: str
    marker: str
    title: str
    request: str
    line: int
    fields: dict[str, list[FieldValue]] = field(default_factory=dict)
    continuations: dict[str, list[str]] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        suffix = self.task_id.rsplit("-", 1)[-1]
        return suffix[0] if suffix[0] in "PDVH" else "R"

    def values(self, name: str) -> list[FieldValue]:
        return self.fields.get(name, [])

    def strings(self, name: str) -> list[str]:
        return [item.value for item in self.values(name)]

    def content(self, name: str) -> tuple[list[str], list[str]]:
        """Preserve wrapped prose for comparison without interpreting it as a scalar."""
        return self.strings(name), self.continuations.get(name, [])

    def first(self, name: str) -> FieldValue | None:
        values = self.values(name)
        return values[0] if values else None


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    code: str
    path: str
    line: int
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "severity": self.severity,
            "code": self.code,
            "path": self.path,
            "line": self.line,
            "message": self.message,
        }


@dataclass
class ParsedLedger:
    path: Path
    header: dict[str, FieldValue]
    requests: dict[str, int]
    tasks: list[Task]
    # Request heading and pre-task text, independent of changing work items.
    intent: dict[str, list[str]] = field(default_factory=dict)


class Validator:
    def __init__(
        self,
        root: Path,
        *,
        strict: bool = False,
        target_schema: str | None = None,
        against: str | None = None,
    ) -> None:
        self.root = root.resolve()
        self.strict = strict
        self.target_schema = target_schema
        self.against = against
        self.compared_commit: str | None = None
        self.diagnostics: list[Diagnostic] = []
        self._experience_retrieval: str | None = None
        self._git_head: str | None = None
        self._material_dirty: bool | None = None
        self._worktree_fingerprints: dict[str, str] = {}
        self._archive_cache: dict[Path, dict[str, list[str]]] = {}

    def add(
        self,
        severity: str,
        code: str,
        path: Path | str,
        line: int,
        message: str,
    ) -> None:
        try:
            display_path = str(Path(path).resolve().relative_to(self.root))
        except (ValueError, OSError):
            display_path = str(path)
        self.diagnostics.append(
            Diagnostic(severity=severity, code=code, path=display_path, line=line, message=message)
        )

    def error(self, code: str, path: Path | str, line: int, message: str) -> None:
        self.add("ERROR", code, path, line, message)

    def warning(self, code: str, path: Path | str, line: int, message: str) -> None:
        self.add("WARNING", code, path, line, message)

    def validate(self) -> list[Diagnostic]:
        self._validate_manifest_schema()

        status_path = self.root / "STATUS.md"
        tasks_path = self.root / "TASKS.md"
        status_header = self._parse_yaml_header(status_path)
        ledger = self._parse_tasks(tasks_path)

        if status_header is None or ledger is None:
            return self._sorted_diagnostics()

        self._validate_headers(status_path, status_header, ledger)
        task_by_id = self._validate_task_identity(ledger)
        self._validate_references(ledger, task_by_id)
        self._validate_evidence_coverage(ledger, task_by_id)
        claims = self._validate_transition(ledger, task_by_id)
        self._validate_verification_tasks(ledger, task_by_id, status_header, claims)
        self._validate_conclusions(ledger, task_by_id)
        self._validate_supersession(ledger, task_by_id)
        self._validate_file_bindings(ledger)
        self._validate_completion(ledger)

        return self._sorted_diagnostics()

    def _sorted_diagnostics(self) -> list[Diagnostic]:
        return sorted(
            self.diagnostics,
            key=lambda item: (item.path, item.line, item.severity, item.code, item.message),
        )

    def failed(self) -> bool:
        if any(item.severity == "ERROR" for item in self.diagnostics):
            return True
        return self.strict and any(item.severity == "WARNING" for item in self.diagnostics)

    @property
    def experience_retrieval(self) -> str | None:
        """A failed validation never conveys permission to use precedents."""
        return None if self.failed() else self._experience_retrieval

    def _validate_manifest_schema(self) -> None:
        manifest = self.root / ".durable-state" / "MANIFEST"
        expected = self.target_schema or SUPPORTED_SCHEMA_VERSION
        if not manifest.exists():
            return
        values: dict[str, tuple[str, int]] = {}
        try:
            lines = manifest.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            self.error("E001", manifest, 1, f"cannot read manifest: {exc}")
            return
        for line_number, raw in enumerate(lines, start=1):
            if not raw or raw.lstrip().startswith("#") or "=" not in raw:
                continue
            key, value = raw.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key in values:
                self.error("E002", manifest, line_number, f"duplicate manifest field {key}")
            values[key] = (value, line_number)
        schema = values.get("SCHEMA_VERSION")
        if schema is None:
            self.error("E003", manifest, 1, "manifest is missing SCHEMA_VERSION")
        elif schema[0] != expected and self.target_schema is None:
            self.error(
                "E004",
                manifest,
                schema[1],
                f"installed schema {schema[0]} is incompatible with validator schema {expected}",
            )

    def _parse_yaml_header(self, path: Path) -> dict[str, FieldValue] | None:
        if not path.is_file():
            self.error("E010", path, 1, "required file is missing")
            return None
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            self.error("E011", path, 1, f"cannot read UTF-8 file: {exc}")
            return None

        return self._header_from_lines(path, lines)

    def _header_from_lines(self, path: Path, lines: list[str]) -> dict[str, FieldValue] | None:
        in_yaml = False
        found_yaml = False
        header: dict[str, FieldValue] = {}
        for line_number, raw in enumerate(lines, start=1):
            stripped = raw.strip()
            if not in_yaml:
                if stripped == "```yaml":
                    in_yaml = True
                    found_yaml = True
                continue
            if stripped == "```":
                break
            match = HEADER_FIELD_RE.match(stripped)
            if not match:
                if stripped:
                    self.error("E012", path, line_number, "invalid YAML-header line")
                continue
            key, value = match.groups()
            if key in header:
                self.error("E013", path, line_number, f"duplicate header field {key}")
            header[key] = FieldValue(value=value, line=line_number)

        if not found_yaml:
            self.error("E014", path, 1, "missing leading ```yaml state header")
            return None
        return header

    def _parse_tasks(self, path: Path) -> ParsedLedger | None:
        header = self._parse_yaml_header(path)
        if header is None:
            return None
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            self.error("E015", path, 1, f"cannot read UTF-8 file: {exc}")
            return None

        return self._ledger_from_lines(path, lines, header)

    @staticmethod
    def _unfenced_lines(lines: list[str]) -> Iterable[tuple[int, str]]:
        """Treat examples consistently in live state, moves and migration sources."""
        fence = ""
        # List markers establish content columns. The fence itself may start
        # on a later line, with up to three additional spaces of indentation.
        columns = [0]
        for number, line in enumerate(lines, 1):
            expanded = line.expandtabs(4)
            text = expanded.strip()
            indent = len(expanded) - len(expanded.lstrip())
            if text:
                while indent < columns[-1]:
                    columns.pop()
                    fence = ""  # A sibling outside this list ends its example.
            if fence:
                # A closing fence can be indented at most three columns
                # relative to the containing list, even inside code samples.
                if indent <= columns[-1] + 3 and text.startswith(fence) and not text.strip(fence[0]):
                    fence = ""
                continue
            pos = indent
            while marker := LIST_MARKER_RE.match(expanded, pos):
                pos = marker.end()
                columns.append(pos)
            opening = FENCE_RE.match(expanded, pos)
            if opening and not (opening[1][0] == "`" and "`" in expanded[opening.end():]):
                # Backticks in the info string indicate inline code, not a fence.
                fence = opening[1]
                continue
            yield number, line

    def _ledger_from_lines(
        self, path: Path, lines: list[str], header: dict[str, FieldValue], *, archive: bool = False
    ) -> ParsedLedger:
        requests: dict[str, int] = {}
        intent: dict[str, list[str]] = {}
        preamble: list[str] | None = None
        tasks: list[Task] = []
        current_request: str | None = None
        current_task: Task | None = None
        current_list_field: str | None = None
        field_indent = 0
        in_list = False
        in_inherited_section = False

        for line_number, raw in self._unfenced_lines(lines):
            stripped = raw.strip()

            request_match = REQUEST_HEADING_RE.match(raw) or FOLLOWUP_HEADING_RE.match(raw)
            if request_match:
                current_request = request_match.group(1)
                in_inherited_section = False
                if current_request in requests:
                    self.error(
                        "E020", path, line_number, f"duplicate request heading {current_request}"
                    )
                requests[current_request] = line_number
                preamble = intent[current_request] = [request_match.group(2)]
                current_task = None
                current_list_field = None
                continue

            if raw.startswith("## "):
                preamble = None
                in_inherited_section = raw.strip() == "## Inherited unresolved human gates"
                current_request = None
                current_task = None
                current_list_field = None
                continue

            task_match = TASK_LINE_RE.match(raw)
            if task_match:
                preamble = None
                marker, task_id, title = task_match.groups()
                request = task_id.rsplit("-", 1)[0]
                current_task = Task(
                    task_id=task_id,
                    marker=marker,
                    title=(title or "").strip(),
                    request=request,
                    line=line_number,
                )
                tasks.append(current_task)
                current_list_field = None
                in_list = False
                if archive:
                    continue  # A provenance record may contain a single task fragment.
                if current_request is None and not (in_inherited_section and current_task.kind == "H"):
                    self.error("E021", path, line_number, f"task {task_id} is outside a request group")
                elif current_request is not None and current_request != request and not (
                    current_request.startswith(request + "-F")
                ):
                    self.error(
                        "E022",
                        path,
                        line_number,
                        f"task {task_id} is under request {current_request}",
                    )
                continue

            if current_task is None:
                if preamble is not None and stripped:
                    preamble.append(stripped)
                continue

            # An annotated item belongs to its enclosing field, even if
            # its text starts with something that looks like another key.
            indent = len(raw[:len(raw) - len(raw.lstrip())].expandtabs())
            item = LIST_ITEM_RE.match(raw)
            field_match = FIELD_RE.match(raw)
            if field_match and TASK_ID_RE.fullmatch(field_match[1]):
                field_match = None  # A bare ID with a colon is still ambiguous.
            # A peer "- Requires:" starts another field. A deeper
            # "- Retention: ..." stays in the list. A wrapped label below
            # an item is prose owned by that item, not a new list parent.
            if (current_list_field and field_match and indent > field_indent
                    and (item or in_list) and field_match[1] in {"Requires", "Blocked-By", "Superseded-By"}):
                self.error("E063", path, line_number,
                           f"{current_task.task_id} ambiguous nested {field_match[1]}; align with its peer fields")
            if item and current_list_field and (
                not field_match or indent > field_indent or (
                    current_list_field == "Result" and field_match[1].upper() in {"PASS", "FAIL"}
                )
            ):
                current_task.fields[current_list_field].append(FieldValue(item[1], line_number))
                in_list = True
                continue
            if not item and in_list and indent > field_indent:
                field_match = None
            if field_match:
                key, value = field_match.groups()
                current_list_field = key
                field_indent = indent
                in_list = False
                if value:
                    current_task.fields.setdefault(key, []).append(
                        FieldValue(value=value, line=line_number)
                    )
                else:
                    current_task.fields.setdefault(key, [])
                continue

            if stripped and not raw.startswith((" ", "\t")):
                current_task = None
                current_list_field = None
            elif stripped:
                current_task.continuations.setdefault(current_list_field or "", []).append(stripped)

        return ParsedLedger(path, header, requests, tasks, intent)

    def _validate_objectives(self, ledger: ParsedLedger) -> None:
        for request, block in ledger.intent.items():
            if not any(line.startswith("Objective:") for line in block[1:]):
                continue  # Legacy request without a structured objective.
            for key in ("Objective", "Source", "Acceptance"):
                values = [line.split(":", 1)[1].strip() for line in block[1:]
                          if line.startswith(key + ":")]
                if len(values) != 1 or self._placeholder(values[0]) or values[0].upper() == "UNKNOWN":
                    self.error("E045", ledger.path, ledger.requests[request],
                               f"{request} requires one concrete {key} in its request block")

    @staticmethod
    def _placeholder(value: str) -> bool:
        normalized = value.strip()
        return (
            not normalized
            or ("<" in normalized and ">" in normalized)
            or normalized.upper() in {"TBD", "TODO", "PLACEHOLDER"}
        )

    @staticmethod
    def _kind_from_id(task_id: str) -> str:
        suffix = task_id.rsplit("-", 1)[-1]
        return suffix[0] if suffix[0] in "PDVH" else "R"

    def _required_header(
        self, path: Path, header: dict[str, FieldValue], key: str
    ) -> FieldValue | None:
        item = header.get(key)
        if item is None:
            self.error("E030", path, 1, f"missing required header field {key}")
            return None
        if self._placeholder(item.value):
            self.error("E031", path, item.line, f"header field {key} is unresolved")
        return item

    def _validate_headers(
        self,
        status_path: Path,
        status: dict[str, FieldValue],
        ledger: ParsedLedger,
    ) -> None:
        tasks_path = ledger.path
        for key in ("Milestone", "State"):
            self._required_header(status_path, status, key)
            self._required_header(tasks_path, ledger.header, key)

        # Schema 2 predates this opt-in. Never infer it from store contents.
        self._experience_retrieval = "DISABLED"
        for path, header in ((status_path, status), (tasks_path, ledger.header)):
            for name, setting in header.items():
                if name.casefold() != EXPERIENCE_FIELD.casefold():
                    continue
                if path == tasks_path:
                    self.error(
                        "E044", path, setting.line,
                        f"{EXPERIENCE_FIELD} belongs only in the STATUS.md header",
                    )
                elif name != EXPERIENCE_FIELD or setting.value not in {"ENABLED", "DISABLED"}:
                    self.error(
                        "E043", path, setting.line,
                        f"use {EXPERIENCE_FIELD}: ENABLED or DISABLED (case-sensitive)",
                    )
                else:
                    self._experience_retrieval = setting.value

        milestone = status.get("Milestone")
        state = status.get("State")
        if milestone and not MILESTONE_RE.fullmatch(milestone.value):
            self.error("E032", status_path, milestone.line, "Milestone must match M<number><optional uppercase suffix>")
        if state and state.value not in ALLOWED_MILESTONE_STATES:
            self.error(
                "E033",
                status_path,
                state.line,
                f"invalid milestone State {state.value!r}",
            )

        for key in ("Milestone", "State", "Phase", "Active-Request"):
            left = status.get(key)
            right = ledger.header.get(key)
            if (left is None) != (right is None):
                path = status_path if left is None else tasks_path
                line = 1 if left is None and right is None else (right.line if left is None else left.line)
                self.error("E034", path, line, f"{key} must appear in both STATUS.md and TASKS.md")
            elif left and right and left.value != right.value:
                self.error(
                    "E035",
                    tasks_path,
                    right.line,
                    f"{key}={right.value!r} disagrees with STATUS.md value {left.value!r}",
                )

        state_value = state.value if state else None
        phase = status.get("Phase")
        active_request = status.get("Active-Request")
        if state_value in {"ACTIVE", "BLOCKED"}:
            if phase is None:
                self.error("E036", status_path, 1, f"{state_value} state requires Phase")
            elif phase.value not in ALLOWED_PHASES:
                self.error("E037", status_path, phase.line, f"invalid Phase {phase.value!r}")
            if active_request is None:
                self.error("E038", status_path, 1, f"{state_value} state requires Active-Request")
            elif not REQUEST_RE.fullmatch(active_request.value):
                self.error(
                    "E039",
                    status_path,
                    active_request.line,
                    "Active-Request must match M<number><optional uppercase suffix>-R<number>",
                )
            elif active_request.value not in ledger.requests:
                self.error(
                    "E040",
                    status_path,
                    active_request.line,
                    f"Active-Request {active_request.value} has no request heading in TASKS.md",
                )
        elif state_value in {"NOT_STARTED", "COMPLETE"}:
            if phase is not None:
                self.warning(
                    "W030",
                    status_path,
                    phase.line,
                    f"{state_value} state normally omits Phase",
                )
            if active_request is not None:
                self.warning(
                    "W031",
                    status_path,
                    active_request.line,
                    f"{state_value} state normally omits Active-Request",
                )

        if milestone and active_request and not active_request.value.startswith(milestone.value + "-"):
            self.error(
                "E041",
                status_path,
                active_request.line,
                f"Active-Request {active_request.value} does not belong to {milestone.value}",
            )

        for key in ("Spec", "Ledger"):
            item = status.get(key)
            if not item or self._placeholder(item.value):
                continue
            target = self.root / item.value
            if not target.exists():
                self.error("E042", status_path, item.line, f"{key} target does not exist: {item.value}")

    def _validate_task_identity(self, ledger: ParsedLedger) -> dict[str, Task]:
        self._validate_objectives(ledger)
        task_by_id: dict[str, Task] = {}
        milestone = ledger.header.get("Milestone")
        state = ledger.header.get("State")

        for request, line in ledger.requests.items():
            if milestone and not request.startswith(milestone.value + "-"):
                self.error(
                    "E050",
                    ledger.path,
                    line,
                    f"request {request} does not belong to active milestone {milestone.value}",
                )

        for task in ledger.tasks:
            if task.task_id in task_by_id:
                self.error(
                    "E051",
                    ledger.path,
                    task.line,
                    f"duplicate task ID {task.task_id}; first defined on line {task_by_id[task.task_id].line}",
                )
            else:
                task_by_id[task.task_id] = task

            if task.request not in ledger.requests and not (
                task.kind == "H" and task.values("Coverage-Source")
            ):
                self.error(
                    "E052", ledger.path, task.line, f"task {task.task_id} has no matching request heading"
                )
            if milestone and not task.task_id.startswith(milestone.value + "-"):
                self.error(
                    "E053",
                    ledger.path,
                    task.line,
                    f"task {task.task_id} does not belong to active milestone {milestone.value}",
                )
            if self._placeholder(task.title):
                self.error("E054", ledger.path, task.line, f"task {task.task_id} has no concrete title")
            if task.marker == "H" and task.kind != "H":
                self.error(
                    "E055",
                    ledger.path,
                    task.line,
                    "[H] AWAITING_HUMAN is valid only for H-namespace tasks",
                )
            if task.marker == "-" and not task.values("Superseded-By"):
                self.error(
                    "E056",
                    ledger.path,
                    task.line,
                    f"superseded task {task.task_id} requires Superseded-By",
                )
            if task.marker == "?" and not task.values("Blocked-By"):
                self.error(
                    "E057",
                    ledger.path,
                    task.line,
                    f"blocked task {task.task_id} requires Blocked-By",
                )

        if state and state.value == "NOT_STARTED" and ledger.tasks:
            self.error("E058", ledger.path, ledger.tasks[0].line, "NOT_STARTED ledger must not contain live tasks")
        if state and state.value == "BLOCKED" and not any(task.marker == "?" for task in ledger.tasks):
            self.error("E059", ledger.path, state.line, "BLOCKED milestone has no blocked task")

        return task_by_id

    def _refs(self, values: Iterable[FieldValue]) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for item in values:
            for match in TASK_REF_RE.finditer(item.value):
                found.append((match.group(1), item.line))
        return found

    def _archived_task_found(
        self, source: FieldValue | None, task_id: str, *, marker: str | None = None
    ) -> bool:
        """Check an exact task declaration in an existing local archive."""
        if source is None or not source.value.startswith("records/"):
            return False
        path = self.root / source.value
        try:
            if path.resolve() != path or not path.is_file():
                return False
            if path not in self._archive_cache:
                entries: dict[str, list[str]] = {}
                for _, raw in self._unfenced_lines(path.read_text(encoding="utf-8").splitlines()):
                    match = TASK_LINE_RE.match(raw)
                    if match:
                        entries.setdefault(match[2], []).append(match[1])
                self._archive_cache[path] = entries
        except (OSError, ValueError, RuntimeError):
            return False
        markers = self._archive_cache[path].get(task_id, [])
        return len(markers) == 1 and (marker is None or markers[0] == marker)

    def _validate_references(self, ledger: ParsedLedger, task_by_id: dict[str, Task]) -> None:
        for task in ledger.tasks:
            for name in ("Requires", "Blocked-By", "Superseded-By"):
                if any(TASK_REF_RE.search(line) for line in task.continuations.get(name, [])):
                    self.error("E063", ledger.path, task.line,
                               f"{task.task_id} ambiguous {name}; use inline IDs or list items")
            for field_name in REFERENCE_FIELDS:
                for ref, line in self._refs(task.values(field_name)):
                    if ref not in task_by_id:
                        if field_name == "Covers" and task.kind == "H" and self._archived_task_found(
                            task.first("Coverage-Source"), ref
                        ):
                            continue
                        self.error(
                            "E060",
                            ledger.path,
                            line,
                            f"{task.task_id} {field_name} references unknown task {ref}",
                        )
                    if ref == task.task_id:
                        self.error(
                            "E061",
                            ledger.path,
                            line,
                            f"{task.task_id} may not reference itself through {field_name}",
                        )

    def _verified_replacements(
        self, original: Task, requirement: Task, task_by_id: dict[str, Task]
    ) -> bool:
        """Retain a superseded V and require every replacement to cover the same duty."""
        if original.kind != "V" or original.marker != "-":
            return False
        linked = {ref for ref, _ in self._refs(requirement.values("Verified-By"))}
        pending = [original]
        seen = set()
        completed = False
        while pending:
            task = pending.pop()
            if task.task_id in seen:
                continue  # The supersession graph independently rejects cycles (E113).
            seen.add(task.task_id)
            if task.marker == "x":
                if task.values("Evidence-Mode"):
                    return False
                completed = True
                continue
            replacements = self._refs(task.values("Superseded-By"))
            if task.marker != "-" or not replacements:
                return False
            for key, _ in replacements:
                new = task_by_id.get(key)
                if (not new or new.kind != "V" or key not in linked
                        or requirement.task_id not in {ref for ref, _ in self._refs(new.values("Covers"))}
                        or task.task_id not in {ref for ref, _ in self._refs(new.values("Supersedes"))}
                        or new.strings("Gate") != task.strings("Gate")):
                    return False
                if any(new.content(name) != task.content(name) for name in
                       ("Verification-Mode", "External-Provider", "Required-Checks")):
                    return False
                pending.append(new)
        return completed

    def _validate_evidence_coverage(
        self, ledger: ParsedLedger, task_by_id: dict[str, Task]
    ) -> None:
        # An execution can cover several requirements through one V. Reusing
        # it under a different V can turn a prior failure into a false success,
        # even across otherwise unrelated replacement chains.
        runs: dict[tuple[str, str], str] = {}
        for task in ledger.tasks:
            if task.kind == "V":
                provider = task.first("External-Provider")
                if provider:
                    for run in task.values("External-Run-ID"):
                        key = (provider.value, run.value)
                        if key in runs:
                            self.error("E073", ledger.path, run.line,
                                       f"{task.task_id} reuses an external execution from {runs[key]}")
                        runs[key] = task.task_id
            if task.kind in {"R", "P"}:
                verified_by = self._refs(task.values("Verified-By"))
                if task.marker == "x" and not verified_by:
                    self.error(
                        "E070",
                        ledger.path,
                        task.line,
                        f"verified requirement {task.task_id} requires Verified-By evidence",
                    )
                for target_id, line in verified_by:
                    target = task_by_id.get(target_id)
                    if target is None:
                        continue
                    if target.kind not in {"V", "H"}:
                        self.error(
                            "E071",
                            ledger.path,
                            line,
                            f"Verified-By target {target_id} is not a V/H evidence task",
                        )
                        continue
                    covers = {ref for ref, _ in self._refs(target.values("Covers"))}
                    if task.task_id not in covers:
                        self.error(
                            "E072",
                            ledger.path,
                            line,
                            f"{target_id} does not list {task.task_id} in Covers",
                        )
                    if (task.marker == "x" and target.marker != "x"
                            and not self._verified_replacements(target, task, task_by_id)):
                        self.error(
                            "E073",
                            ledger.path,
                            line,
                            f"verified requirement {task.task_id} depends on unresolved evidence {target_id}",
                        )
            elif task.values("Verified-By"):
                self.warning(
                    "W070",
                    ledger.path,
                    task.values("Verified-By")[0].line,
                    f"Verified-By is intended for R/P requirements, not {task.kind} tasks",
                )

            if task.kind == "H" and task.values("Coverage-Source"):
                archive = task.first("Coverage-Source")
                if not any(
                    ref not in task_by_id and self._archived_task_found(archive, ref)
                    for ref, _ in self._refs(task.values("Covers"))
                ):
                    self.error("E077", ledger.path, task.line,
                               f"{task.task_id} Coverage-Source requires an exact archived requirement")

            if task.kind in {"V", "H"}:
                covers = self._refs(task.values("Covers"))
                if not covers:
                    self.error(
                        "E074",
                        ledger.path,
                        task.line,
                        f"evidence task {task.task_id} requires Covers",
                    )
                for target_id, line in covers:
                    target = task_by_id.get(target_id)
                    if target is None:
                        continue
                    if target.kind not in {"R", "P"}:
                        self.error(
                            "E075",
                            ledger.path,
                            line,
                            f"Covers target {target_id} is not an R/P requirement",
                        )
                        continue
                    reverse = {ref for ref, _ in self._refs(target.values("Verified-By"))}
                    if task.task_id not in reverse:
                        self.error(
                            "E076",
                            ledger.path,
                            line,
                            f"{target_id} does not list {task.task_id} in Verified-By",
                        )
            elif task.values("Covers"):
                self.warning(
                    "W071",
                    ledger.path,
                    task.values("Covers")[0].line,
                    f"Covers is intended for V/H evidence tasks, not {task.kind} tasks",
                )

    def _require_task_field(
        self,
        ledger: ParsedLedger,
        task: Task,
        name: str,
        code: str,
    ) -> list[FieldValue]:
        values = task.values(name)
        if not values:
            self.error(code, ledger.path, task.line, f"{task.task_id} requires {name}")
            return []
        for item in values:
            if self._placeholder(item.value) or item.value.upper() == "UNKNOWN":
                self.error(code, ledger.path, item.line, f"{task.task_id} has unresolved {name}")
        return values

    @staticmethod
    def _human_gate_candidate(
        status: dict[str, FieldValue],
        ledger: ParsedLedger,
        task_by_id: dict[str, Task],
    ) -> Task | None:
        """Resolve the same pending gate for readiness and freshness checks.

        Readiness reports invalid or ambiguous selection separately. This
        helper only resolves a valid explicit selection or the sole pending
        human gate; it never silently substitutes for an invalid Next-Gate.
        """
        next_gate = status.get("Next-Gate")
        if next_gate is None:
            pending = [
                task for task in ledger.tasks
                if task.kind == "H" and task.marker == "H"
            ]
            return pending[0] if len(pending) == 1 else None
        candidate = task_by_id.get(next_gate.value)
        if candidate is not None and candidate.kind == "H" and candidate.marker == "H":
            return candidate
        return None

    def _current_evidence_ids(
        self,
        ledger: ParsedLedger,
        task_by_id: dict[str, Task],
        status_header: dict[str, FieldValue],
        claims: set[str],
    ) -> tuple[set[str], bool]:
        """Select evidence whose present-day applicability is explicitly claimed.

        Check V evidence explicitly referenced by unfinished non-human work,
        rather than every completed V task in the active request. Completed
        tasks are historical execution records, not continuously asserted
        current-candidate claims. Pending human gates are not implicitly
        selected. Dependencies on older requirements are *not* implicit
        requests to revalidate every test that established them:
        Requires/Blocked-By represent task ordering, not evidence reuse.
        A selected human gate (explicit or sole pending) contributes evidence
        only during HUMAN_VERIFICATION. Follow explicit Requires/Blocked-By
        dependencies, but never import an old requirement's Verified-By chain.
        New claims in a trusted comparison are additional roots in any phase.
        The second return value requests conservative fingerprint checks when
        the active request is unavailable, without claiming archive reuse.
        """
        all_evidence = {
            task.task_id for task in ledger.tasks
            if task.kind == "V" or (task.kind == "H" and task.marker == "x")
        }
        active = ledger.header.get("Active-Request")
        status_active = status_header.get("Active-Request")
        request_tasks = []
        if (active and status_active and active.value == status_active.value
                and REQUEST_RE.fullmatch(active.value)):
            request_tasks = [
                task for task in ledger.tasks
                if task.request == active.value or task.request.startswith(active.value + "-F")
            ]

        # Completed work, including V records in this request, is historical
        # until unfinished work explicitly cites it as currently applicable.
        # A request containing only human tasks must not trigger the
        # missing-request conservative fallback.
        current_tasks = [
            task for task in request_tasks
            if task.kind != "H" and task.marker not in {"x", "-"}
        ]
        current_tasks.extend(task for task in ledger.tasks if task.task_id in claims)

        phase = status_header.get("Phase")
        selected = None
        if phase is not None and phase.value == "HUMAN_VERIFICATION":
            selected = self._human_gate_candidate(status_header, ledger, task_by_id)
            if selected is not None:
                current_tasks.append(selected)

        current_evidence = {task.task_id for task in current_tasks if task.task_id in all_evidence}
        for task in current_tasks:
            for field_name in (
                "Requires", "Blocked-By", "Verified-By", "Conclusion-Evidence"
            ):
                for referenced_id, _ in self._refs(task.values(field_name)):
                    if referenced_id in all_evidence:
                        current_evidence.add(referenced_id)

        # A fresh summary/checkpoint must not hide a stale explicit
        # prerequisite. Traverse dependency edges, not historical coverage
        # (Verified-By/Covers), and stop at unselected human boundaries.
        pending = [*current_tasks, *(task_by_id[ref] for ref in current_evidence)]
        visited: set[str] = set()
        while pending:
            task = pending.pop()
            if task.task_id in visited:
                continue
            visited.add(task.task_id)
            if task.marker == "-":
                pending.extend(task_by_id[key] for key, _ in self._refs(task.values("Superseded-By"))
                               if key in task_by_id)
                continue
            if task.kind == "H" and task is not selected and task.task_id not in claims:
                if task.marker == "x":
                    current_evidence.add(task.task_id)
                continue
            if task.kind == "V":
                current_evidence.add(task.task_id)
            for ref, _ in self._refs([*task.values("Requires"), *task.values("Blocked-By")]):
                dependency = task_by_id.get(ref)
                if dependency is not None:
                    pending.append(dependency)

        return current_evidence, not request_tasks

    def _validate_verification_tasks(
        self,
        ledger: ParsedLedger,
        task_by_id: dict[str, Task],
        status_header: dict[str, FieldValue],
        claims: set[str],
    ) -> None:
        current_evidence_ids, conservative = self._current_evidence_ids(
            ledger, task_by_id, status_header, claims
        )
        for task in ledger.tasks:
            if task.kind not in {"V", "H"}:
                continue

            # Repeated fields and lists both produce multiple parsed values.
            # Never let their order decide the outcome or candidate identity.
            scalar_fields = (
                ("Result", "Repository-State", "Evidence-Mode")
                if task.kind == "V" else ("Human-Decision", "Human-Target", "Decision-Source")
            )
            for name in scalar_fields:
                values = task.values(name)
                if len(values) > 1:
                    self.error(
                        "E078", ledger.path, values[1].line,
                        f"{task.task_id} may record only one {name} value",
                    )

            gate_values = self._require_task_field(ledger, task, "Gate", "E080")
            gate = gate_values[0].value if gate_values else None
            if gate and gate not in ALLOWED_GATES:
                self.error("E081", ledger.path, gate_values[0].line, f"invalid Gate {gate!r}")
            if task.kind == "H" and gate and gate != "HUMAN":
                self.error("E082", ledger.path, gate_values[0].line, "H task Gate must be HUMAN")
            if task.kind == "V" and gate == "HUMAN":
                self.error("E083", ledger.path, gate_values[0].line, "V task Gate may not be HUMAN")

            if task.kind == "V":
                oracle_values = task.values("Oracle")
                if oracle_values:
                    oracle = oracle_values[0].value
                    if oracle not in ALLOWED_ORACLES:
                        self.error(
                            "E084", ledger.path, oracle_values[0].line, f"invalid Oracle {oracle!r}"
                        )
                if task.marker == "x":
                    result_values = self._require_task_field(ledger, task, "Result", "E088")
                    self._require_task_field(ledger, task, "Limitations", "E096")
                    if len(result_values) == 1 and not result_values[0].value.upper().startswith("PASS"):
                        self.error(
                            "E090", ledger.path, result_values[0].line,
                            f"verified V task {task.task_id} must record a PASS result",
                        )
                    selected = task.task_id in current_evidence_ids
                    mode = task.first("Evidence-Mode")
                    if mode is not None and mode.value == "HISTORICAL_RECORDED":
                        if selected:
                            self.error(
                                "E079", ledger.path, mode.line,
                                f"{task.task_id} HISTORICAL_RECORDED cannot qualify current work; "
                                "record and reference a new verification",
                            )
                        source_values = self._require_task_field(
                            ledger, task, "Evidence-Source", "E097"
                        )
                        if source_values and not self._archived_task_found(
                            source_values[0], task.task_id, marker="x"
                        ):
                            self.error(
                                "E098", ledger.path, source_values[0].line,
                                f"{task.task_id} is not recorded as verified in its archival source",
                            )
                    else:
                        if mode is not None:
                            self.error(
                                "E099", ledger.path, mode.line,
                                f"unsupported Evidence-Mode {mode.value!r}",
                            )
                        self._require_task_field(ledger, task, "Command", "E085")
                        self._require_task_field(ledger, task, "Oracle", "E086")
                        self._require_task_field(ledger, task, "Expected", "E087")
                        repository_values = self._require_task_field(
                            ledger, task, "Repository-State", "E089"
                        )
                        if len(repository_values) == 1 and (selected or conservative):
                            self._validate_repository_state_value(
                                ledger.path, repository_values[0], task.task_id
                            )
                elif any(
                    item.value.upper().startswith("PASS") for item in task.values("Result")
                ):
                    self.warning(
                        "W080",
                        ledger.path,
                        task.values("Result")[0].line,
                        f"{task.task_id} records PASS but is not [x] VERIFIED",
                    )

            if task.kind == "H":
                if task.marker == "x":
                    if current_evidence_ids and task.task_id in current_evidence_ids:
                        self._validate_human_target(ledger.path, task)
                    decision_values = self._require_task_field(
                        ledger, task, "Human-Decision", "E091"
                    )
                    self._require_task_field(ledger, task, "Decision-Source", "E092")
                    if len(decision_values) == 1 and decision_values[0].value != "ACCEPTED":
                        self.error(
                            "E093",
                            ledger.path,
                            decision_values[0].line,
                            "verified H task must record Human-Decision: ACCEPTED",
                        )
                elif any(item.value == "ACCEPTED" for item in task.values("Human-Decision")):
                    self.error(
                        "E094",
                        ledger.path,
                        task.values("Human-Decision")[0].line,
                        f"{task.task_id} records acceptance but is not [x] VERIFIED",
                    )

    def _validate_repository_state_value(
        self, path: Path, value: FieldValue, task_id: str, *, check_freshness: bool = True
    ) -> None:
        text = value.value.strip()
        clean_match = re.fullmatch(
            r"HEAD=([0-9a-fA-F]{7,40});\s*WORKTREE=CLEAN", text
        )
        dirty_match = re.fullmatch(
            r"HEAD=([0-9a-fA-F]{7,40});\s*DIFF-SHA256=([0-9a-fA-F]{64})", text
        )
        if not clean_match and not dirty_match:
            self.error(
                "E095",
                path,
                value.line,
                f"{task_id} Repository-State must be HEAD=<sha>; WORKTREE=CLEAN or HEAD=<sha>; DIFF-SHA256=<sha256>",
            )
            return

        if not check_freshness:
            return
        match = clean_match or dirty_match
        assert match is not None
        recorded_head = self.resolve_git_ref(match.group(1))
        if not recorded_head:
            self.warning(
                "W081",
                path,
                value.line,
                f"{task_id} evidence HEAD {match.group(1).lower()} is unavailable in this worktree",
            )
            return

        if clean_match:
            changed = self.material_changed_since(recorded_head)
            if changed is None:
                self.warning(
                    "W084", path, value.line,
                    f"{task_id} cannot verify material changes since {recorded_head}",
                )
            elif changed:
                self.warning(
                    "W082",
                    path,
                    value.line,
                    f"{task_id} evidence is stale: material files changed after recorded clean state {recorded_head}",
                )
            return

        assert dirty_match is not None
        current_diff = self.worktree_fingerprint(recorded_head)
        recorded_diff = dirty_match.group(2).lower()
        if current_diff is None:
            self.warning(
                "W084", path, value.line,
                f"{task_id} cannot calculate material-worktree fingerprint against {recorded_head}",
            )
        elif current_diff != recorded_diff:
            self.warning(
                "W083",
                path,
                value.line,
                f"{task_id} material-worktree fingerprint is stale",
            )

    def _validate_conclusions(self, ledger: ParsedLedger, task_by_id: dict[str, Task]) -> None:
        for task in ledger.tasks:
            has_conclusion = any(task.values(name) for name in CONCLUSION_FIELDS)
            if not has_conclusion:
                continue
            if task.kind != "D":
                self.error(
                    "E100",
                    ledger.path,
                    task.line,
                    f"decision-shaping conclusions belong on D tasks, not {task.kind} tasks",
                )
            for name in CONCLUSION_FIELDS:
                self._require_task_field(ledger, task, name, "E101")

            status_item = task.first("Conclusion-Status")
            if status_item and status_item.value not in ALLOWED_CONCLUSION_STATUSES:
                self.error(
                    "E102",
                    ledger.path,
                    status_item.line,
                    f"invalid Conclusion-Status {status_item.value!r}",
                )
                continue

            statement = task.first("Conclusion")
            if (
                statement
                and status_item
                and status_item.value not in {"VERIFIED", "HUMAN_ACCEPTED"}
                and STRONG_NEGATIVE_RE.search(statement.value)
            ):
                self.warning(
                    "W100",
                    ledger.path,
                    statement.line,
                    "strong negative conclusion is not independently verified; bound it to the observed scope",
                )

            evidence_refs = self._refs(task.values("Conclusion-Evidence"))
            if not status_item:
                continue
            if status_item.value == "VERIFIED":
                resolved = [task_by_id[ref] for ref, _ in evidence_refs if ref in task_by_id]
                if not any(item.kind in {"V", "H"} and item.marker == "x" for item in resolved):
                    self.error(
                        "E103",
                        ledger.path,
                        status_item.line,
                        "VERIFIED conclusion requires at least one verified V/H task in Conclusion-Evidence",
                    )
            elif status_item.value == "HUMAN_ACCEPTED":
                resolved = [task_by_id[ref] for ref, _ in evidence_refs if ref in task_by_id]
                if not any(item.kind == "H" and item.marker == "x" for item in resolved):
                    self.error(
                        "E104",
                        ledger.path,
                        status_item.line,
                        "HUMAN_ACCEPTED conclusion requires a verified H task in Conclusion-Evidence",
                    )

    def _validate_supersession(self, ledger: ParsedLedger, task_by_id: dict[str, Task]) -> None:
        replacements = TopologicalSorter()
        for task in ledger.tasks:
            supersedes = {ref for ref, _ in self._refs(task.values("Supersedes"))}
            superseded_by = {ref for ref, _ in self._refs(task.values("Superseded-By"))}
            for old_id in supersedes:
                old = task_by_id.get(old_id)
                if old is None:
                    continue
                reverse = {ref for ref, _ in self._refs(old.values("Superseded-By"))}
                if task.task_id not in reverse:
                    self.error(
                        "E110",
                        ledger.path,
                        task.line,
                        f"{task.task_id} supersedes {old_id}, but the reverse Superseded-By link is missing",
                    )
            for new_id in sorted(superseded_by):
                new = task_by_id.get(new_id)
                if new is None:
                    continue
                # Only the old -> new direction belongs in the graph. E061
                # already reports self-references.
                if new_id != task.task_id:
                    replacements.add(new_id, task.task_id)
                reverse = {ref for ref, _ in self._refs(new.values("Supersedes"))}
                if task.task_id not in reverse:
                    self.error(
                        "E111",
                        ledger.path,
                        task.line,
                        f"{task.task_id} is superseded by {new_id}, but the reverse Supersedes link is missing",
                    )
            if task.marker == "-" and not superseded_by:
                self.error(
                    "E112",
                    ledger.path,
                    task.line,
                    f"superseded task {task.task_id} lacks a task-ID Superseded-By link",
                )

        try:
            replacements.prepare()
        except CycleError as exc:
            cycle = exc.args[1]
            self.error(
                "E113", ledger.path, task_by_id[cycle[0]].line,
                f"supersession cycle: {' -> '.join(cycle)}",
            )

    def _validate_file_bindings(self, ledger: ParsedLedger) -> None:
        for task in ledger.tasks:
            # Legacy Bindings lists also carry concrete file references.
            bindings = {name: list(task.values(name)) for name in ("Doc", "Implementation")}
            for item in task.values("Bindings"):
                match = FIELD_RE.match(item.value)
                if match and match[1] in bindings:
                    bindings[match[1]].append(FieldValue(match[2], item.line))
            for item in bindings["Doc"]:
                value = item.value.split("#", 1)[0].strip()
                if self._placeholder(value):
                    continue
                if value.startswith("docs/") and not (self.root / value).exists():
                    self.error(
                        "E120",
                        ledger.path,
                        item.line,
                        f"{task.task_id} references missing canonical document {value}",
                    )
            if task.marker != "x":
                continue
            for item in bindings["Implementation"]:
                value = item.value.strip()
                if self._placeholder(value):
                    continue
                path_part = re.split(r"::|#", value, maxsplit=1)[0]
                if "/" in path_part and not (self.root / path_part).exists():
                    self.error(
                        "E121",
                        ledger.path,
                        item.line,
                        f"{task.task_id} references missing implementation path {path_part}",
                    )

    def _dependency_refs(self, task: Task) -> list[tuple[str, int]]:
        if task.marker == "-":
            return self._refs(task.values("Superseded-By"))
        return self._refs([*task.values("Requires"), *task.values("Blocked-By")])

    def _validate_completed_dependencies(self, ledger: ParsedLedger) -> None:
        """Check explicit ordering, independently of which evidence is current."""
        terminal = {t.task_id: t for t in ledger.tasks if t.marker in {"x", "-"}}
        edges = {key: [ref for ref, _ in self._dependency_refs(task)]
                 for key, task in terminal.items()}
        unresolved = {}
        try:
            for key in TopologicalSorter(edges).static_order():
                if key not in terminal:
                    unresolved[key] = key
                    continue
                for ref in edges[key]:
                    if ref in unresolved:
                        unresolved[key] = unresolved[ref]
                        if terminal[key].marker == "x":
                            self.error("E062", ledger.path, terminal[key].line,
                                       f"{key} completed before {unresolved[key]} (via {ref})")
                        break
        except CycleError as exc:
            cycle = exc.args[1]
            # E113 already diagnoses a cycle made entirely of replacements.
            if any(terminal[key].marker == "x" for key in cycle):
                self.error("E062", ledger.path, terminal[cycle[0]].line,
                           f"completed prerequisite cycle: {' -> '.join(cycle)}")

    def _validate_completion(self, ledger: ParsedLedger) -> None:
        self._validate_completed_dependencies(ledger)
        if (self.root / ".git").exists():
            tracked = self._run_git(["--literal-pathspecs", "ls-files", "-z", "--", *GENERATED_PATHS])
            if tracked is None:
                self.error("E064", ledger.path, 1, "cannot inspect Git index for generated DSM output")
            elif tracked:
                name = os.fsdecode(tracked.split(b"\0", 1)[0])
                self.error("E064", ledger.path, 1,
                           f"generated DSM output in Git index: {name!r}; review ownership and retention")
        state = ledger.header.get("State")
        phase = ledger.header.get("Phase")
        if state and state.value == "COMPLETE":
            unresolved = [task for task in ledger.tasks if task.marker not in {"x", "-"}]
            for task in unresolved:
                self.error(
                    "E130",
                    ledger.path,
                    task.line,
                    f"COMPLETE milestone contains unresolved task {task.task_id}",
                )
        if phase and phase.value == "HUMAN_VERIFICATION":
            if not any(task.kind == "H" and task.marker == "H" for task in ledger.tasks):
                self.warning(
                    "W130",
                    ledger.path,
                    phase.line,
                    "HUMAN_VERIFICATION phase has no [H] human-verification task",
                )

    def _validate_human_target(self, path: Path, gate: Task) -> None:
        targets = gate.values("Human-Target")
        if (len(targets) != 1 or self._placeholder(targets[0].value)
                or targets[0].value.casefold() in {
                    "unknown", "none", "n/a", "pending", "latest", "current", "head",
                }):
            self.error("E137", path, gate.line,
                       f"{gate.task_id} requires one concrete Human-Target (exact review identity)")
        elif targets[0].value.startswith("HEAD="):
            self._validate_repository_state_value(path, targets[0], gate.task_id)

    def _checkpoint(self) -> str:
        """Resolve an explicit object ID, never a branch, reflog or replacement."""
        ref = self.against or ""
        if not re.fullmatch(r"[0-9a-fA-F]{7,64}", ref):
            raise ValueError("supply a trusted commit ID (7–64 hexadecimal characters)")
        if self._run_git(["rev-parse", "--show-prefix"]) != b"\n":
            raise ValueError("comparison requires a Git worktree root")
        raw = self._run_git(["--no-replace-objects", "rev-parse", "--verify", f"{ref}^{{commit}}"])
        base = raw.decode("ascii").strip() if raw else ""
        if not base.startswith(ref.lower()) or self._run_git(
            ["--no-replace-objects", "merge-base", "--is-ancestor", base, "HEAD"]
        ) is None:
            raise ValueError("commit is unavailable, ambiguous or outside the current ancestry")
        return base

    def _checkpoint_lines(self, base: str, path: Path) -> list[str]:
        name = path.relative_to(self.root).as_posix()
        data = self._run_git(["--no-replace-objects", "cat-file", "blob", f"{base}:{name}"])
        if data is None:
            raise ValueError(f"cannot read {name} at {base}")
        return data.decode("utf-8").splitlines()

    def _transition_records(self, base: str) -> list[ParsedLedger]:
        """Read only changed Markdown records. Never give credit for a pre-existing copy."""
        # Inspect the union: an index-only edit can have an unchanged
        # worktree, and an unstaged addition can complete a partial move.
        changes = {}
        for options in (["--cached"], []):
            data = self._run_git([
                "--no-replace-objects", "diff", "--name-status", "--no-renames", "--no-ext-diff",
                *options, "-z", base, "--", "records/",
            ])
            if data is None:
                raise ValueError("cannot compare records/ with checkpoint")
            entries = data.split(b"\0")
            if entries[-1] or len(entries) % 2 != 1:
                raise ValueError("incomplete Git archive listing")
            changes.update(zip(entries[1::2], entries[::2]))
        records = []
        for name, status in changes.items():
            path = self.root / os.fsdecode(name)
            if path.suffix.lower() != ".md":
                continue
            current = None
            if path.exists() or path.is_symlink():
                if path.resolve() != path or not path.is_file():
                    raise ValueError(f"expected regular local archive: {path}")
                current = path.read_bytes()
            staged = self._run_git(["--no-replace-objects", "cat-file", "blob", ":" + os.fsdecode(name)])
            if staged != current:
                self.error("E164", path, 1, "archive differs from index; stage the entire reviewed file")
            lines = (current or b"").decode("utf-8").splitlines()
            record = self._ledger_from_lines(path, lines, {}, archive=True)
            if status != b"A":
                old = self._ledger_from_lines(
                    path, self._checkpoint_lines(base, path), {}, archive=True
                )
                existing = {task.task_id: task for task in record.tasks}
                if len(existing) != len(record.tasks):
                    self.error("E164", path, 1, "duplicate task ID in changed archive")
                for prior in old.tasks:
                    current = existing.get(prior.task_id)
                    if current is None:
                        self.error("E164", path, 1, f"archived {prior.task_id} removed")
                    else:
                        self._compare_task(path, prior, current, archived=True)
                for request, block in old.intent.items():
                    if record.intent.get(request) != block:
                        self.error("E164", path, 1, f"archived request {request} changed")
                old_ids = {task.task_id for task in old.tasks}
                record.tasks = [task for task in record.tasks if task.task_id not in old_ids]
                for request in old.intent:
                    record.intent.pop(request, None)
            records.append(record)
        return records

    def _compare_task(
        self, path: Path, old: Task, new: Task, *, archived: bool, reviewed: bool = False
    ) -> None:
        key = old.task_id
        if archived:
            if (old.marker not in {"x", "-"} or old.marker != new.marker
                    or old.title != new.title or old.continuations != new.continuations
                    or {k: old.strings(k) for k in old.fields} != {k: new.strings(k) for k in new.fields}):
                self.error("E164", path, new.line,
                           f"{key} must be resolved live before an unchanged archive move")
        elif old.kind == "D" and old.marker not in {"x", "-"}:
            # Additive notes are ordinary progress. Surface losses even in
            # project-specific fields, including wrapped constraints.
            lost = []
            for name in old.fields.keys() | old.continuations.keys():
                if name in REFERENCE_FIELDS:
                    before = {ref for ref, _ in self._refs(old.values(name))}
                    after = {ref for ref, _ in self._refs(new.values(name))}
                    if before - after:
                        continue  # W162 reports the specific removed link below.
                if any(Counter(a) - Counter(b) for a, b in zip(old.content(name), new.content(name))):
                    lost.append(name or "text")
            if old.title != new.title:
                lost.append("title")
            if lost:
                self.warning("W161", path, new.line,
                             f"{key} changed {', '.join(sorted(lost))}; reconcile the original duty")
        if old.kind in {"R", "P"}:
            fields = ("Requirement", "Source", "Acceptance", "Constraints", "Authorization", "Permission")
            changed = [name for name in fields if old.content(name) != new.content(name)]
            if old.title != new.title:
                changed.append("title")
            if changed:
                message = f"{key} changed {', '.join(changed)}; compare with the original instruction"
                if archived:
                    self.error("E164", path, new.line, message)
                elif changed == ["title"] and (
                    old.title + "." == new.title or new.title + "." == old.title
                ):
                    self.add("INFO", "I161", path, new.line, message)
                elif reviewed:
                    self.error("E166", path, new.line,
                               f"{message}; preserve the reviewed requirement and use a new gate")
                else:
                    self.warning("W161", path, new.line, message)

        for name in sorted(REFERENCE_FIELDS):
            before = {ref for ref, _ in self._refs(old.values(name))}
            after = {ref for ref, _ in self._refs(new.values(name))}
            removed = before - after
            if removed:
                self.warning("W162", path, new.line,
                             f"{key} removed {name}: {', '.join(sorted(removed))}; review scope")
        if (old.marker == "-") != (new.marker == "-"):
            self.warning("W163", path, new.line, f"{key} changed supersession; review replacement scope")

        if old.kind == "V":
            if old.marker == "x":
                added = ({ref for ref, _ in self._refs(new.values("Covers"))}
                         - {ref for ref, _ in self._refs(old.values("Covers"))})
                if added:
                    self.error("E165", path, new.line,
                               f"{key} extended prior coverage; record a new check for {', '.join(sorted(added))}")
            # A failed run remains evidence even while the task is unresolved.
            fields = {name for name in ("Result", "External-Conclusion", "Historical-Result")
                      if name in old.fields}
            execution = {"Command", "Oracle", "Expected", "Gate", "Verification-Mode",
                         "External-Provider", "External-Run-ID", "Target-Identity",
                         "Required-Checks", "Suspension-Checkpoint"}
            if "EXTERNAL_ASYNC" in old.strings("Verification-Mode"):
                # Progress can change wait metadata, never the execution itself.
                fields.update(execution, {"Covers"})
            if old.marker == "x" or old.values("Result") or old.values("External-Conclusion"):
                fields.update(execution, {"Limitations", "Repository-State", "Evidence-Mode",
                                          "Evidence-Source", "External-Status", "External-Conclusion"})
            for name in sorted(fields):
                if old.content(name) != new.content(name):
                    self.error("E165", path, new.line,
                               f"{key} rewrites {name}; preserve the execution and add new evidence")

        if old.kind == "H":
            if old.marker == "H" and new.marker not in {"H", "x", "-"}:
                self.error("E166", path, new.line, f"{key} lost its pending human gate")
            protected = ("Human-Target", "Verification", "Covers", "Requires", "Blocked-By")
            decided = old.marker == "x" or any(
                old.values(name) for name in ("Human-Decision", "Decision-Source", "Result")
            )
            if decided:
                protected += ("Human-Decision", "Decision-Source", "Result", "Accepted-Scope", "Limitations")
            changed = {name for name in protected if old.content(name) != new.content(name)}
            if old.title != new.title or (old.marker == "x" and new.marker != "x"):
                changed.add("gate")
            if changed:
                if decided or new.marker == "x":
                    self.error("E166", path, new.line,
                               f"{key} changed the reviewed target or scope; retain the original "
                               "decision and obtain review of the new target")
                elif old.values("Human-Target") or changed != {"Human-Target"}:
                    self.warning("W164", path, new.line, f"{key} human target or scope changed")

    def _validate_archive_moves(
        self, old: dict[str, Task], live: dict[str, Task],
        archived: dict[str, tuple[Path, Task]],
    ) -> None:
        combined = {key: task for key, (_, task) in archived.items()}
        combined.update(live)
        check_links = False
        for key, (path, task) in archived.items():
            if key in live or key not in old:
                self.error("E164", path, task.line,
                           f"{key} must move from the checkpoint without a duplicate live ID")
                continue
            fragment = ParsedLedger(path, {}, {}, [task])
            if task.marker == "-":
                self._validate_references(fragment, combined)
                check_links = True
            elif task.marker == "x" and old[key].marker != "x":
                # Do not let a fragment bypass the normal checks on closeout.
                if task.kind in {"R", "P"}:
                    self._validate_references(fragment, combined)
                    self._validate_evidence_coverage(fragment, combined)
                elif task.kind == "V":
                    self.error("E164", path, task.line,
                               f"{key} must be verified live before archival")
        if check_links:
            self._validate_supersession(
                ParsedLedger(self.root / "TASKS.md", {}, {}, list(combined.values())), combined
            )

    def _validate_transition(self, ledger: ParsedLedger, live: dict[str, Task]) -> set[str]:
        """Check preservation and return live claims requiring current evidence."""
        if self.against is None:
            return set()
        try:
            base = self._checkpoint()
            lines = self._checkpoint_lines(base, ledger.path)
            header = self._header_from_lines(ledger.path, lines)
            if (header is None or "Milestone" not in header or "State" not in header
                    or not MILESTONE_RE.fullmatch(header["Milestone"].value)
                    or header["State"].value not in ALLOWED_MILESTONE_STATES):
                raise ValueError("invalid checkpoint TASKS.md header")
            prior = self._ledger_from_lines(ledger.path, lines, header)
            old = self._validate_task_identity(prior)
            active = header.get("Active-Request")
            if header["State"].value in {"ACTIVE", "BLOCKED"} and (
                not active or active.value not in prior.requests
            ):
                raise ValueError("missing active request at checkpoint")
            records = self._transition_records(base)
            status = self.root / "STATUS.md"
            past_status = self._checkpoint_lines(base, status)
            previous = self._header_from_lines(status, past_status)
            missing = FieldValue("", 0)
            if previous is None or any(
                header.get(key, missing).value != previous.get(key, missing).value
                for key in ("Milestone", "State", "Phase", "Active-Request")
            ):
                raise ValueError("inconsistent state headers at checkpoint")
            now_status = status.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError, RuntimeError) as exc:
            self.error("E160", ledger.path, 1, f"cannot compare checkpoint: {exc}")
            return set()
        self.compared_commit = base
        if past_status != now_status:
            self.add("INFO", "I160", status, 1,
                     "status changed; reconcile the next action with the request before resuming")
        if (previous.get(EXPERIENCE_FIELD, missing).value != "ENABLED"
                and self._experience_retrieval == "ENABLED"):
            self.warning("W161", status, 1, "review newly enabled experience retrieval")

        archived: dict[str, tuple[Path, Task]] = {}
        intents = {}
        for record in records:
            for request, block in record.intent.items():
                if request in intents:
                    self.error("E164", record.path, 1, f"ambiguous archive for {request}")
                intents[request] = block
            for task in record.tasks:
                if task.task_id in archived:
                    self.error("E164", record.path, task.line, f"ambiguous archive for {task.task_id}")
                archived[task.task_id] = (record.path, task)

        for request, block in prior.intent.items():
            current = ledger.intent.get(request, intents.get(request))
            if current == block:
                continue
            if any(line.startswith("Objective:") for line in block[1:]) and (
                not current or not any(line.startswith("Objective:") for line in current[1:])
            ):
                self.error("E161", ledger.path, 1, f"{request} lost its recorded objective")
            else:
                self.warning("W161", ledger.path, ledger.requests.get(request, 1),
                             f"{request} request text changed; reconcile with the user instruction")
        for request in ledger.requests.keys() - prior.requests.keys():
            if not any(line.startswith("Objective:") for line in ledger.intent[request][1:]):
                self.warning("W161", ledger.path, ledger.requests[request],
                             f"new request {request} lacks an explicit Objective")

        destinations = dict(archived)
        destinations.update({key: (ledger.path, task) for key, task in live.items()})
        self._validate_archive_moves(old, live, archived)
        # Stable links alone cannot preserve what the human actually reviewed.
        reviewed = {
            ref for _, gate in destinations.values() if gate.kind == "H" and gate.marker == "x"
            for ref, _ in self._refs(gate.values("Covers"))
        }
        for key, task in old.items():
            if key not in destinations:
                self.error("E162", ledger.path, 1,
                           f"{key} disappeared; preserve it live or stage its records/ archive")
                continue
            path, current = destinations[key]
            self._compare_task(path, task, current, archived=key not in live, reviewed=key in reviewed)
        # A new check in the same group reduces review noise but does not
        # establish that it proves this particular derived task.
        checked_groups = {
            t.request for key, t in live.items()
            if t.kind in {"V", "H"} and t.marker == "x"
            and (key not in old or old[key].marker != "x")
        }
        for key, task in live.items():
            if task.kind != "D" or task.marker != "x" or (key in old and old[key].marker == "x"):
                continue
            if key in old and task.request not in checked_groups:
                self.warning("W167", ledger.path, task.line,
                             f"{key} closed without new verification in {task.request}; inspect evidence")
            else:
                self.add("INFO", "I167", ledger.path, task.line,
                         f"{key} newly complete; reconcile with the actual work and evidence")
        # Inspect new decisions independently of the lookup used for moves:
        # a pending live gate must never hide a conflicting archived decision.
        gates = [(ledger.path, task) for task in live.values() if task.kind == "H"]
        gates.extend((record.path, task) for record in records for task in record.tasks if task.kind == "H")
        for path, task in gates:
            key = task.task_id
            if task.marker != "x" or (key in old and old[key].marker == "x"):
                continue
            if path != ledger.path:
                self._validate_human_target(path, task)
            if (task.strings("Human-Decision") != ["ACCEPTED"] or
                    len(task.values("Decision-Source")) != 1 or
                    self._placeholder(task.strings("Decision-Source")[0])):
                self.error("E166", path, task.line, f"{key} lacks a single acceptance and source")
            self.warning("W166", path, task.line,
                         f"{key} new acceptance; independently verify the human decision, "
                         "target and scope before relying on it")
        return {
            key for key, task in live.items() if task.marker == "x" and (
                key not in old or old[key].marker != "x" or any(
                    task.content(name) != old[key].content(name)
                    for name in ("Verified-By", "Requires", "Blocked-By", "Conclusion-Evidence")
                )
            )
        }

    MATERIAL_EXCLUDES = (
        "STATUS.md",
        "TASKS.md",
        "records/**",
        "experiences/retrievals.jsonl",
        ".durable-state/**",
    )

    def _run_git(self, args: Sequence[str]) -> bytes | None:
        try:
            return subprocess.check_output(
                ["git", "-C", str(self.root), *args], stderr=subprocess.DEVNULL
            )
        except (OSError, subprocess.CalledProcessError):
            return None

    def git_head(self) -> str | None:
        if self._git_head is None:
            output = self._run_git(["rev-parse", "HEAD"])
            self._git_head = output.decode("ascii").strip().lower() if output else ""
        return self._git_head or None

    def resolve_git_ref(self, ref: str) -> str | None:
        output = self._run_git(["rev-parse", "--verify", f"{ref}^{{commit}}"])
        return output.decode("ascii").strip().lower() if output else None

    def _material_pathspec(self) -> list[str]:
        return ["--", ".", *[f":(exclude){item}" for item in self.MATERIAL_EXCLUDES]]

    def _material_diff(self, base_ref: str) -> bytes | None:
        return self._run_git(
            ["diff", "--binary", "--no-ext-diff", base_ref, *self._material_pathspec()]
        )

    def _material_untracked_paths(self) -> list[bytes] | None:
        output = self._run_git(["ls-files", "--others", "--exclude-standard", "-z"])
        if output is None:
            return None
        excluded_exact = {"STATUS.md", "TASKS.md", "experiences/retrievals.jsonl"}
        paths: list[bytes] = []
        for encoded in output.split(b"\0"):
            if not encoded:
                continue
            decoded = encoded.decode("utf-8", errors="surrogateescape")
            if (
                decoded in excluded_exact
                or decoded.startswith("records/")
                or decoded.startswith(".durable-state/")
            ):
                continue
            paths.append(encoded)
        return sorted(paths)

    def material_changed_since(self, base_ref: str) -> bool | None:
        diff = self._material_diff(base_ref)
        untracked = self._material_untracked_paths()
        if diff is None or untracked is None:
            return None
        return bool(diff or untracked)

    def material_dirty(self) -> bool | None:
        if self._material_dirty is None:
            head = self.git_head()
            if not head:
                return None
            changed = self.material_changed_since(head)
            if changed is None:
                return None
            self._material_dirty = changed
        return self._material_dirty

    def worktree_fingerprint(self, base_ref: str) -> str | None:
        resolved = self.resolve_git_ref(base_ref)
        if not resolved:
            return None
        if resolved in self._worktree_fingerprints:
            return self._worktree_fingerprints[resolved]
        digest = hashlib.sha256()
        digest.update(b"durable-state-material-worktree-v1\0")
        digest.update(resolved.encode("ascii"))
        digest.update(b"\0")
        diff = self._material_diff(resolved)
        if diff is None:
            return None
        digest.update(diff)
        digest.update(b"\0UNTRACKED\0")
        paths = self._material_untracked_paths()
        if paths is None:
            return None
        for encoded_path in paths:
            try:
                relative = encoded_path.decode("utf-8", errors="surrogateescape")
                full_path = self.root / relative
                info = full_path.lstat()
            except OSError:
                return None
            digest.update(encoded_path)
            digest.update(b"\0")
            if stat.S_ISLNK(info.st_mode):
                digest.update(b"SYMLINK\0")
                try:
                    target = os.readlink(full_path)
                except OSError:
                    return None
                digest.update(target.encode("utf-8", errors="surrogateescape"))
            elif stat.S_ISREG(info.st_mode):
                digest.update(b"FILE\0")
                try:
                    with full_path.open("rb") as handle:
                        while chunk := handle.read(1024 * 1024):
                            digest.update(chunk)
                except OSError:
                    return None
            else:
                digest.update(f"MODE={info.st_mode:o}".encode("ascii"))
            digest.update(b"\0")
        value = digest.hexdigest()
        self._worktree_fingerprints[resolved] = value
        return value

    def current_repository_state(self) -> str:
        head = self.git_head()
        if not head:
            raise RuntimeError(f"{self.root} is not a readable Git worktree")
        dirty = self.material_dirty()
        if dirty is False:
            return f"HEAD={head}; WORKTREE=CLEAN"
        fingerprint = self.worktree_fingerprint(head)
        if not fingerprint:
            raise RuntimeError("could not calculate material-worktree fingerprint")
        return f"HEAD={head}; DIFF-SHA256={fingerprint}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate durable-state schema 2 without executing project commands."
    )
    parser.add_argument("directory", nargs="?", default=".", help="project directory")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="treat warnings, including stale repository evidence, as failure",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable diagnostics")
    parser.add_argument("--against", help="compare with a trusted ancestor commit ID")
    parser.add_argument(
        "--target-schema",
        choices=[SUPPORTED_SCHEMA_VERSION],
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--print-repository-state",
        action="store_true",
        help="print the current repository-state value and exit",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.directory)
    if not root.is_dir():
        print(f"durable-state validator: directory does not exist: {root}", file=sys.stderr)
        return 2

    validator = Validator(root, strict=args.strict, target_schema=args.target_schema, against=args.against)
    if args.print_repository_state:
        try:
            print(validator.current_repository_state())
        except RuntimeError as exc:
            print(f"durable-state validator: {exc}", file=sys.stderr)
            return 2
        return 0

    diagnostics = validator.validate()
    if args.json:
        payload = {
            "schema_version": SUPPORTED_SCHEMA_VERSION,
            "project": str(validator.root),
            "valid": not validator.failed(),
            "experience_retrieval": validator.experience_retrieval,
            "strict": args.strict,
            "errors": sum(item.severity == "ERROR" for item in diagnostics),
            "warnings": sum(item.severity == "WARNING" for item in diagnostics),
            "diagnostics": [item.to_dict() for item in diagnostics],
        }
        if args.against is not None:
            payload["compared_commit"] = validator.compared_commit
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        if validator.compared_commit:
            print(f"Compared against {validator.compared_commit}")
        for item in diagnostics:
            location = f"{item.path}:{item.line}" if item.line else item.path
            print(f"{item.severity} {item.code} {location}: {item.message}")
        errors = sum(item.severity == "ERROR" for item in diagnostics)
        warnings = sum(item.severity == "WARNING" for item in diagnostics)
        status = "VALID" if not validator.failed() else "INVALID"
        print(f"{status}: {errors} error(s), {warnings} warning(s)")

    return 1 if validator.failed() else 0


if __name__ == "__main__":
    raise SystemExit(main())
