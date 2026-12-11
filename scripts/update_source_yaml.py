#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = [
#   "ruamel.yaml>=0.18",
# ]
# ///
"""Deterministically update existing dbt source YAML files with warehouse column schemas.

Consumes the JSON output of `codegen.get_existing_source_schemas` and updates
existing source `.yml` files in place while preserving comments, formatting,
`data_tests`, descriptions, freshness, `identifier` overrides, and Jinja
expressions.

Example:
    dbt --quiet run-operation codegen.get_existing_source_schemas \\
      | uv run dbt_packages/codegen/scripts/update_source_yaml.py --project-dir .
"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

StaleColumnPolicy = Literal["flag", "keep", "remove"]
SUPPORTED_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ColumnSchema:
    name: str
    data_type: str | None = None


@dataclass(frozen=True)
class SourceTableSchema:
    unique_id: str
    package_name: str
    original_file_path: str
    source_name: str
    name: str
    database: str | None
    schema: str | None
    identifier: str | None
    relation_found: bool
    columns: tuple[ColumnSchema, ...]


@dataclass(frozen=True)
class UpdateOptions:
    stale_columns: StaleColumnPolicy = "flag"
    overwrite_data_types: bool = False
    case_sensitive_match: bool = False
    dry_run: bool = False
    check: bool = False


@dataclass(frozen=True)
class TableRef:
    file_path: str
    source_name: str
    table_name: str


@dataclass(frozen=True)
class ColumnRef:
    file_path: str
    source_name: str
    table_name: str
    column_name: str


@dataclass(frozen=True)
class ColumnChange:
    file_path: str
    source_name: str
    table_name: str
    column_name: str
    data_type: str | None
    previous_data_type: str | None = None


@dataclass
class UpdateReport:
    files_modified: list[Path] = field(default_factory=list)
    columns_added: list[ColumnChange] = field(default_factory=list)
    data_types_added: list[ColumnChange] = field(default_factory=list)
    data_types_updated: list[ColumnChange] = field(default_factory=list)
    data_type_mismatches: list[ColumnChange] = field(default_factory=list)
    stale_columns_flagged: list[ColumnRef] = field(default_factory=list)
    stale_columns_removed: list[ColumnRef] = field(default_factory=list)
    missing_relations: list[TableRef] = field(default_factory=list)
    unmatched_tables: list[TableRef] = field(default_factory=list)
    diffs: dict[Path, str] = field(default_factory=dict)

    @property
    def has_changes(self) -> bool:
        return bool(self.files_modified)


def parse_schema_payload(raw_text: str) -> list[SourceTableSchema]:
    """Parse JSON emitted by `codegen.get_existing_source_schemas`.

    Tolerates leading or trailing non-JSON dbt log lines around the payload.
    """
    payload = _extract_json_payload(raw_text)
    if not isinstance(payload, dict):
        raise TypeError("Expected a JSON object from get_existing_source_schemas.")

    version = payload.get("schema_version")
    if version != SUPPORTED_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported schema_version {version!r}; expected {SUPPORTED_SCHEMA_VERSION}."
        )

    raw_sources = payload.get("sources")
    if not isinstance(raw_sources, list):
        raise TypeError("Expected 'sources' to be a JSON list.")

    parsed: list[SourceTableSchema] = []
    for entry in raw_sources:
        if not isinstance(entry, dict):
            raise TypeError(f"Expected source entry to be an object, got {type(entry).__name__}.")
        raw_columns = entry.get("columns") or []
        if not isinstance(raw_columns, list):
            raise TypeError(
                f"Expected 'columns' for {entry.get('unique_id')!r} to be a list."
            )
        columns = tuple(
            ColumnSchema(
                name=str(col["name"]),
                data_type=str(col["data_type"]) if col.get("data_type") is not None else None,
            )
            for col in raw_columns
        )
        parsed.append(
            SourceTableSchema(
                unique_id=str(entry["unique_id"]),
                package_name=str(entry.get("package_name", "")),
                original_file_path=str(entry["original_file_path"]),
                source_name=str(entry["source_name"]),
                name=str(entry["name"]),
                database=entry.get("database"),
                schema=entry.get("schema"),
                identifier=entry.get("identifier"),
                relation_found=bool(entry.get("relation_found", bool(columns))),
                columns=columns,
            )
        )
    return parsed


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("Input is empty; expected JSON from get_existing_source_schemas.")

    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict) and "schema_version" in obj and "sources" in obj:
            return obj
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    idx = 0
    while True:
        start = raw_text.find("{", idx)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(raw_text, start)
        except json.JSONDecodeError:
            idx = start + 1
            continue
        if isinstance(obj, dict) and "schema_version" in obj and "sources" in obj:
            return obj
        idx = end

    raise ValueError(
        "Could not find a valid get_existing_source_schemas JSON payload in input."
    )


def detect_yaml_indent(raw_text: str) -> tuple[int, int, int]:
    """Detect `(mapping, sequence, offset)` indentation from an existing YAML file.

    Defaults to standard dbt indentation `(2, 4, 2)`:
        sources:
          - name: my_source
            tables:
              - name: my_table
    """
    lines = raw_text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^sources\s*:", line):
            for follow in lines[i + 1 :]:
                stripped = follow.lstrip(" ")
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith("- ") or stripped == "-":
                    offset = len(follow) - len(stripped)
                    # Determine mapping indent from the next key line inside the item
                    mapping = 2
                    for nested in lines[i + 2 :]:
                        n_stripped = nested.lstrip(" ")
                        if not n_stripped or n_stripped.startswith("#"):
                            continue
                        n_indent = len(nested) - len(n_stripped)
                        if n_indent > offset and not n_stripped.startswith("- "):
                            mapping = n_indent - offset
                            break
                        if n_indent <= offset:
                            break
                    sequence = offset + mapping
                    return (mapping, sequence, offset)
                break
    return (2, 4, 2)


def make_yaml(mapping: int = 2, sequence: int = 4, offset: int = 2) -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.indent(mapping=mapping, sequence=sequence, offset=offset)
    return yaml


def update_yaml_document(
    data: Any,
    table_schemas: list[SourceTableSchema],
    options: UpdateOptions,
    display_file_path: str,
    report: UpdateReport,
) -> bool:
    """Apply warehouse column schemas to a parsed ruamel.yaml document in place.

    Returns True if the document was modified.
    """
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        for ts in table_schemas:
            report.unmatched_tables.append(
                TableRef(display_file_path, ts.source_name, ts.name)
            )
        return False

    modified = False
    key_fn = (lambda s: s) if options.case_sensitive_match else (lambda s: s.lower())

    for ts in table_schemas:
        if not ts.relation_found:
            report.missing_relations.append(
                TableRef(display_file_path, ts.source_name, ts.name)
            )
            continue

        table_map = _find_table_entry(data["sources"], ts.source_name, ts.name)
        if table_map is None:
            report.unmatched_tables.append(
                TableRef(display_file_path, ts.source_name, ts.name)
            )
            continue

        wh_by_key: dict[str, ColumnSchema] = {}
        for col in ts.columns:
            wh_by_key.setdefault(key_fn(col.name), col)

        existing_cols = table_map.get("columns")
        if existing_cols is None:
            if not ts.columns:
                continue
            cols_seq = CommentedSeq()
            table_map["columns"] = cols_seq
            existing_cols = cols_seq
            modified = True
        elif not isinstance(existing_cols, list):
            report.unmatched_tables.append(
                TableRef(display_file_path, ts.source_name, ts.name)
            )
            continue

        seen_keys: set[str] = set()
        indices_to_remove: list[int] = []

        for idx, col_entry in enumerate(existing_cols):
            if not isinstance(col_entry, dict) or "name" not in col_entry:
                continue
            col_name = str(col_entry["name"])
            col_key = key_fn(col_name)

            if col_key in wh_by_key:
                seen_keys.add(col_key)
                wh_col = wh_by_key[col_key]
                if wh_col.data_type is not None:
                    existing_dt = col_entry.get("data_type")
                    if existing_dt is None or str(existing_dt).strip() == "":
                        _set_data_type(col_entry, wh_col.data_type)
                        report.data_types_added.append(
                            ColumnChange(
                                file_path=display_file_path,
                                source_name=ts.source_name,
                                table_name=ts.name,
                                column_name=col_name,
                                data_type=wh_col.data_type,
                            )
                        )
                        modified = True
                    elif str(existing_dt).strip().lower() != wh_col.data_type.strip().lower():
                        if options.overwrite_data_types:
                            prev_dt = str(existing_dt)
                            col_entry["data_type"] = wh_col.data_type
                            report.data_types_updated.append(
                                ColumnChange(
                                    file_path=display_file_path,
                                    source_name=ts.source_name,
                                    table_name=ts.name,
                                    column_name=col_name,
                                    data_type=wh_col.data_type,
                                    previous_data_type=prev_dt,
                                )
                            )
                            modified = True
                        else:
                            report.data_type_mismatches.append(
                                ColumnChange(
                                    file_path=display_file_path,
                                    source_name=ts.source_name,
                                    table_name=ts.name,
                                    column_name=col_name,
                                    data_type=wh_col.data_type,
                                    previous_data_type=str(existing_dt),
                                )
                            )
            else:
                col_ref = ColumnRef(
                    file_path=display_file_path,
                    source_name=ts.source_name,
                    table_name=ts.name,
                    column_name=col_name,
                )
                if options.stale_columns == "remove":
                    indices_to_remove.append(idx)
                    report.stale_columns_removed.append(col_ref)
                    modified = True
                elif options.stale_columns == "flag":
                    report.stale_columns_flagged.append(col_ref)
                # "keep": do nothing

        for idx in reversed(indices_to_remove):
            existing_cols.pop(idx)

        for wh_col in ts.columns:
            col_key = key_fn(wh_col.name)
            if col_key in seen_keys:
                continue
            seen_keys.add(col_key)
            if isinstance(existing_cols, CommentedSeq) and existing_cols.fa.flow_style():
                existing_cols.fa.set_block_style()
            new_col = CommentedMap()
            new_col["name"] = wh_col.name
            if wh_col.data_type is not None:
                new_col["data_type"] = wh_col.data_type
            existing_cols.append(new_col)
            report.columns_added.append(
                ColumnChange(
                    file_path=display_file_path,
                    source_name=ts.source_name,
                    table_name=ts.name,
                    column_name=wh_col.name,
                    data_type=wh_col.data_type,
                )
            )
            modified = True

    return modified


def _find_table_entry(
    sources_list: list[Any], source_name: str, table_name: str
) -> CommentedMap | None:
    for src in sources_list:
        if not isinstance(src, dict) or src.get("name") != source_name:
            continue
        tables = src.get("tables")
        if not isinstance(tables, list):
            continue
        for tbl in tables:
            if isinstance(tbl, dict) and tbl.get("name") == table_name:
                return tbl
    return None


def _set_data_type(col_entry: dict[str, Any], data_type: str) -> None:
    if "data_type" in col_entry:
        col_entry["data_type"] = data_type
        return
    if isinstance(col_entry, CommentedMap):
        keys = list(col_entry.keys())
        insert_pos = keys.index("name") + 1 if "name" in keys else 0
        col_entry.insert(insert_pos, "data_type", data_type)
    else:
        col_entry["data_type"] = data_type


def update_source_files(
    table_schemas: list[SourceTableSchema],
    project_dir: Path,
    options: UpdateOptions,
) -> UpdateReport:
    """Update all referenced source YAML files under `project_dir`."""
    report = UpdateReport()
    grouped: dict[str, list[SourceTableSchema]] = {}
    for ts in table_schemas:
        normalized_rel = ts.original_file_path.replace("\\", "/")
        grouped.setdefault(normalized_rel, []).append(ts)

    for rel_path in sorted(grouped.keys()):
        file_path = (project_dir / rel_path).resolve()
        if not file_path.is_file():
            for ts in grouped[rel_path]:
                report.unmatched_tables.append(TableRef(rel_path, ts.source_name, ts.name))
            continue

        original_text = file_path.read_text(encoding="utf-8")
        mapping, sequence, offset = detect_yaml_indent(original_text)
        yaml = make_yaml(mapping=mapping, sequence=sequence, offset=offset)
        data = yaml.load(original_text)

        modified = update_yaml_document(
            data=data,
            table_schemas=grouped[rel_path],
            options=options,
            display_file_path=rel_path,
            report=report,
        )
        if not modified:
            continue

        buf = io.StringIO()
        yaml.dump(data, buf)
        updated_text = buf.getvalue()

        if updated_text == original_text:
            continue

        report.files_modified.append(file_path)
        if options.dry_run or options.check:
            diff = "".join(
                difflib.unified_diff(
                    original_text.splitlines(keepends=True),
                    updated_text.splitlines(keepends=True),
                    fromfile=f"a/{rel_path}",
                    tofile=f"b/{rel_path}",
                )
            )
            report.diffs[file_path] = diff
        else:
            file_path.write_text(updated_text, encoding="utf-8")

    return report


def format_report(report: UpdateReport, options: UpdateOptions) -> tuple[str, str]:
    """Return `(stdout_text, stderr_text)` summarizing the update."""
    out_lines: list[str] = []
    err_lines: list[str] = []

    if options.dry_run or options.check:
        for diff in report.diffs.values():
            if diff:
                out_lines.append(diff.rstrip("\n"))

    verb = "Would update" if (options.dry_run or options.check) else "Updated"
    out_lines.append(
        f"{verb} {len(report.files_modified)} file(s): "
        f"{len(report.data_types_added)} data_type(s) added, "
        f"{len(report.data_types_updated)} data_type(s) updated, "
        f"{len(report.columns_added)} column(s) added, "
        f"{len(report.stale_columns_removed)} stale column(s) removed."
    )

    for ref in report.stale_columns_flagged:
        err_lines.append(
            f"WARNING [stale column]: {ref.file_path}: "
            f"{ref.source_name}.{ref.table_name}.{ref.column_name} "
            "exists in YAML but was not found in the warehouse."
        )

    for mismatch in report.data_type_mismatches:
        err_lines.append(
            f"WARNING [data_type mismatch]: {mismatch.file_path}: "
            f"{mismatch.source_name}.{mismatch.table_name}.{mismatch.column_name} "
            f"has data_type={mismatch.previous_data_type!r} in YAML, "
            f"warehouse has {mismatch.data_type!r} "
            "(pass --overwrite-data-types to overwrite)."
        )

    for missing in report.missing_relations:
        err_lines.append(
            f"WARNING [relation not found]: {missing.file_path}: "
            f"{missing.source_name}.{missing.table_name} "
            "was not found in the warehouse (or returned 0 columns) — skipped."
        )

    for unmatched in report.unmatched_tables:
        err_lines.append(
            f"WARNING [table not found in YAML]: {unmatched.file_path}: "
            f"{unmatched.source_name}.{unmatched.table_name} "
            "could not be located in the YAML file — skipped."
        )

    return ("\n".join(out_lines), "\n".join(err_lines))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Update existing dbt source YAML files with warehouse column names and "
            "data_types from `codegen.get_existing_source_schemas` while preserving "
            "existing metadata, comments, tests, and formatting."
        )
    )
    parser.add_argument(
        "--input",
        "-i",
        default="-",
        help="Path to JSON output from `codegen.get_existing_source_schemas` (default: stdin).",
    )
    parser.add_argument(
        "--project-dir",
        default=".",
        help="Root directory of the dbt project (default: current directory).",
    )
    parser.add_argument(
        "--stale-columns",
        choices=("flag", "keep", "remove"),
        default="flag",
        help=(
            "How to handle columns present in YAML but absent in the warehouse: "
            "'flag' keeps them and emits warnings (default), "
            "'keep' silently keeps them, "
            "'remove' deletes them from YAML."
        ),
    )
    parser.add_argument(
        "--overwrite-data-types",
        action="store_true",
        help=(
            "Overwrite existing non-empty `data_type` values when they differ from "
            "the warehouse (default: only fill missing `data_type`s and warn on mismatches)."
        ),
    )
    parser.add_argument(
        "--case-sensitive-match",
        action="store_true",
        help=(
            "Match existing YAML column names against warehouse columns case-sensitively "
            "(default: case-insensitive match preserving existing YAML column name casing)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show diffs and summary without modifying any files.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Dry-run mode that exits with code 1 if any files would be modified.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress summary output on stdout (warnings and errors still print to stderr).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.input == "-":
        raw_text = sys.stdin.read()
    else:
        input_path = Path(args.input)
        if not input_path.is_file():
            print(f"ERROR: Input file not found: {input_path}", file=sys.stderr)
            return 2
        raw_text = input_path.read_text(encoding="utf-8")

    try:
        table_schemas = parse_schema_payload(raw_text)
    except (TypeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    options = UpdateOptions(
        stale_columns=args.stale_columns,
        overwrite_data_types=args.overwrite_data_types,
        case_sensitive_match=args.case_sensitive_match,
        dry_run=args.dry_run,
        check=args.check,
    )

    report = update_source_files(
        table_schemas=table_schemas,
        project_dir=Path(args.project_dir),
        options=options,
    )

    stdout_text, stderr_text = format_report(report, options)
    if stdout_text and not args.quiet:
        print(stdout_text)
    if stderr_text:
        print(stderr_text, file=sys.stderr)

    if options.check and report.has_changes:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
