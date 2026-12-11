#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = [
#   "ruamel.yaml>=0.18",
# ]
# ///
"""Deterministically merge `codegen.generate_source` output into existing dbt source YAML files.

Supports two subcommands:
  - `plan`: Reads `target/manifest.json` (from `dbt parse`) and emits the exact
    `codegen.generate_source` invocations needed for all existing sources in the
    project, resolving Jinja `database`/`schema` values and table `identifier`
    overrides.
  - `merge`: Merges YAML emitted by `codegen.generate_source(..., generate_columns=true)`
    into an existing source `.yml` file in place using round-trip YAML editing
    (`ruamel.yaml`), preserving comments, formatting, `data_tests`, descriptions,
    freshness, `identifier` overrides, and Jinja expressions.

Example:
    dbt --quiet run-operation codegen.generate_source \\
      --args '{"schema_name": "raw_shop", "generate_columns": true}' \\
      | uv run merge_source_yaml.py merge --target models/staging/_sources.yml
"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

StaleColumnPolicy = Literal["flag", "keep", "remove"]

_LOG_FOOTER_RE = re.compile(
    r"^(?:"
    r"={5,}"
    r"|\d{2}:\d{2}:\d{2}\s+"
    r"|Finished\s+"
    r"|Processed:"
    r"|Summary:"
    r"|\[(?:error|warning|info)\]"
    r"|\s+dbt\s+\d+\.\d+"
    r"|\s+Loading\s+"
    r")"
)


@dataclass(frozen=True)
class ColumnSchema:
    name: str
    data_type: str | None = None


@dataclass(frozen=True)
class GeneratedTable:
    name: str
    relation_found: bool
    columns: tuple[ColumnSchema, ...]


@dataclass(frozen=True)
class GeneratedSource:
    name: str
    tables: tuple[GeneratedTable, ...]


@dataclass(frozen=True)
class MergeOptions:
    source_name: str | None = None
    stale_columns: StaleColumnPolicy = "flag"
    overwrite_data_types: bool = False
    case_sensitive_match: bool = False
    add_missing_tables: bool = False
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
class MergeReport:
    files_modified: list[Path] = field(default_factory=list)
    tables_added: list[TableRef] = field(default_factory=list)
    columns_added: list[ColumnChange] = field(default_factory=list)
    data_types_added: list[ColumnChange] = field(default_factory=list)
    data_types_updated: list[ColumnChange] = field(default_factory=list)
    data_type_mismatches: list[ColumnChange] = field(default_factory=list)
    stale_columns_flagged: list[ColumnRef] = field(default_factory=list)
    stale_columns_removed: list[ColumnRef] = field(default_factory=list)
    missing_relations: list[TableRef] = field(default_factory=list)
    unmatched_sources: list[str] = field(default_factory=list)
    diffs: dict[Path, str] = field(default_factory=dict)

    @property
    def has_changes(self) -> bool:
        return bool(self.files_modified)


def extract_generated_yaml_text(raw_text: str) -> str:
    """Extract the YAML block emitted by `codegen.generate_source` from raw stdout."""
    lines = raw_text.splitlines()
    start_idx: int | None = None

    for i, line in enumerate(lines):
        if re.match(r"^version:\s*2\s*$", line) and any(
            re.match(r"^sources:\s*$", later) for later in lines[i + 1 :]
        ):
            start_idx = i
            break
        if re.match(r"^sources:\s*$", line):
            start_idx = i
            break

    if start_idx is None:
        raise ValueError(
            "Could not find a `sources:` YAML block from `codegen.generate_source` in input."
        )

    collected: list[str] = []
    for line in lines[start_idx:]:
        if _LOG_FOOTER_RE.match(line):
            break
        collected.append(line)

    return "\n".join(collected).strip() + "\n"


def parse_generated_source_yaml(raw_text: str) -> list[GeneratedSource]:
    """Parse `codegen.generate_source` output into structured source/table/column schemas."""
    if not raw_text.strip():
        raise ValueError("Input is empty; expected YAML output from `codegen.generate_source`.")

    yaml_text = extract_generated_yaml_text(raw_text)
    yaml = YAML(typ="safe")
    parsed = yaml.load(yaml_text)

    if not isinstance(parsed, dict) or not isinstance(parsed.get("sources"), list):
        raise TypeError("Generated YAML must contain a top-level `sources:` list.")

    sources: list[GeneratedSource] = []
    for src in parsed["sources"]:
        if not isinstance(src, dict) or "name" not in src:
            raise TypeError(f"Expected source mapping with 'name', got {src!r}.")
        raw_tables = src.get("tables") or []
        if not isinstance(raw_tables, list):
            raise TypeError(f"Expected 'tables' list on source {src['name']!r}.")

        tables: list[GeneratedTable] = []
        for tbl in raw_tables:
            if not isinstance(tbl, dict) or "name" not in tbl:
                raise TypeError(f"Expected table mapping with 'name', got {tbl!r}.")
            raw_cols = tbl.get("columns")
            if raw_cols is None:
                tables.append(GeneratedTable(name=str(tbl["name"]), relation_found=False, columns=()))
                continue
            if not isinstance(raw_cols, list):
                raise TypeError(
                    f"Expected 'columns' list on table {tbl['name']!r}, got {type(raw_cols).__name__}."
                )
            cols = tuple(
                ColumnSchema(
                    name=str(c["name"]),
                    data_type=str(c["data_type"]) if c.get("data_type") is not None else None,
                )
                for c in raw_cols
                if isinstance(c, dict) and "name" in c
            )
            tables.append(
                GeneratedTable(
                    name=str(tbl["name"]),
                    relation_found=len(cols) > 0,
                    columns=cols,
                )
            )
        sources.append(GeneratedSource(name=str(src["name"]), tables=tuple(tables)))

    return sources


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


def _match_source_entry(
    existing_sources: list[Any],
    gen_source: GeneratedSource,
    explicit_source_name: str | None,
    key_fn: Any,
) -> CommentedMap | None:
    target_name = explicit_source_name or gen_source.name
    for src in existing_sources:
        if isinstance(src, dict) and "name" in src and str(src["name"]) == target_name:
            return src
    target_key = key_fn(target_name)
    for src in existing_sources:
        if isinstance(src, dict) and "name" in src and key_fn(str(src["name"])) == target_key:
            return src
    if explicit_source_name is None and len(existing_sources) == 1:
        only = existing_sources[0]
        if isinstance(only, dict):
            return only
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


def merge_into_yaml_document(
    data: Any,
    generated_sources: list[GeneratedSource],
    options: MergeOptions,
    display_file_path: str,
    report: MergeReport,
) -> bool:
    """Merge generated source schemas into a parsed ruamel.yaml document in place.

    Returns True if the document was modified.
    """
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        for gs in generated_sources:
            report.unmatched_sources.append(options.source_name or gs.name)
        return False

    modified = False
    key_fn = (lambda s: s) if options.case_sensitive_match else (lambda s: s.lower())
    existing_sources = data["sources"]

    for gs in generated_sources:
        src_entry = _match_source_entry(existing_sources, gs, options.source_name, key_fn)
        if src_entry is None:
            report.unmatched_sources.append(options.source_name or gs.name)
            continue

        resolved_source_name = str(src_entry.get("name", gs.name))
        existing_tables = src_entry.get("tables")
        if existing_tables is None:
            if not options.add_missing_tables:
                continue
            existing_tables = CommentedSeq()
            src_entry["tables"] = existing_tables
            modified = True
        elif not isinstance(existing_tables, list):
            continue

        gen_tables_by_key: dict[str, GeneratedTable] = {}
        for gt in gs.tables:
            gen_tables_by_key.setdefault(key_fn(gt.name), gt)

        matched_gen_keys: set[str] = set()

        for tbl_entry in existing_tables:
            if not isinstance(tbl_entry, dict) or "name" not in tbl_entry:
                continue
            tbl_name = str(tbl_entry["name"])
            tbl_ident = (
                str(tbl_entry["identifier"])
                if tbl_entry.get("identifier") is not None
                else tbl_name
            )

            # Prefer matching by `identifier` (what `generate_source` queries), then `name`
            gt = gen_tables_by_key.get(key_fn(tbl_ident))
            matched_key = key_fn(tbl_ident) if gt is not None else None
            if gt is None:
                gt = gen_tables_by_key.get(key_fn(tbl_name))
                matched_key = key_fn(tbl_name) if gt is not None else None

            if gt is None or matched_key is None:
                continue
            matched_gen_keys.add(matched_key)

            if not gt.relation_found:
                report.missing_relations.append(
                    TableRef(display_file_path, resolved_source_name, tbl_name)
                )
                continue

            if _merge_table_columns(
                tbl_entry=tbl_entry,
                gen_columns=gt.columns,
                options=options,
                display_file_path=display_file_path,
                source_name=resolved_source_name,
                table_name=tbl_name,
                key_fn=key_fn,
                report=report,
            ):
                modified = True

        if options.add_missing_tables:
            for gt in gs.tables:
                gk = key_fn(gt.name)
                if gk in matched_gen_keys:
                    continue
                if isinstance(existing_tables, CommentedSeq) and existing_tables.fa.flow_style():
                    existing_tables.fa.set_block_style()
                new_tbl = CommentedMap()
                new_tbl["name"] = gt.name
                if gt.columns:
                    cols_seq = CommentedSeq()
                    for col in gt.columns:
                        c_map = CommentedMap()
                        c_map["name"] = col.name
                        if col.data_type is not None:
                            c_map["data_type"] = col.data_type
                        cols_seq.append(c_map)
                    new_tbl["columns"] = cols_seq
                existing_tables.append(new_tbl)
                report.tables_added.append(
                    TableRef(display_file_path, resolved_source_name, gt.name)
                )
                modified = True

    return modified


def _merge_table_columns(
    *,
    tbl_entry: dict[str, Any],
    gen_columns: tuple[ColumnSchema, ...],
    options: MergeOptions,
    display_file_path: str,
    source_name: str,
    table_name: str,
    key_fn: Any,
    report: MergeReport,
) -> bool:
    modified = False
    wh_by_key: dict[str, ColumnSchema] = {}
    for col in gen_columns:
        wh_by_key.setdefault(key_fn(col.name), col)

    existing_cols = tbl_entry.get("columns")
    if existing_cols is None:
        if not gen_columns:
            return False
        cols_seq = CommentedSeq()
        tbl_entry["columns"] = cols_seq
        existing_cols = cols_seq
        modified = True
    elif not isinstance(existing_cols, list):
        return False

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
                            source_name=source_name,
                            table_name=table_name,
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
                                source_name=source_name,
                                table_name=table_name,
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
                                source_name=source_name,
                                table_name=table_name,
                                column_name=col_name,
                                data_type=wh_col.data_type,
                                previous_data_type=str(existing_dt),
                            )
                        )
        else:
            col_ref = ColumnRef(
                file_path=display_file_path,
                source_name=source_name,
                table_name=table_name,
                column_name=col_name,
            )
            if options.stale_columns == "remove":
                indices_to_remove.append(idx)
                report.stale_columns_removed.append(col_ref)
                modified = True
            elif options.stale_columns == "flag":
                report.stale_columns_flagged.append(col_ref)

    for idx in reversed(indices_to_remove):
        existing_cols.pop(idx)

    for wh_col in gen_columns:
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
                source_name=source_name,
                table_name=table_name,
                column_name=wh_col.name,
                data_type=wh_col.data_type,
            )
        )
        modified = True

    return modified


def merge_source_file(
    target_file: Path,
    generated_sources: list[GeneratedSource],
    options: MergeOptions,
    display_file_path: str | None = None,
) -> MergeReport:
    """Merge generated source YAML into a single target `.yml` file."""
    report = MergeReport()
    label = display_file_path or str(target_file)
    original_text = target_file.read_text(encoding="utf-8")
    mapping, sequence, offset = detect_yaml_indent(original_text)
    yaml = make_yaml(mapping=mapping, sequence=sequence, offset=offset)
    data = yaml.load(original_text)

    modified = merge_into_yaml_document(
        data=data,
        generated_sources=generated_sources,
        options=options,
        display_file_path=label,
        report=report,
    )
    if not modified:
        return report

    buf = io.StringIO()
    yaml.dump(data, buf)
    updated_text = buf.getvalue()

    if updated_text == original_text:
        return report

    report.files_modified.append(target_file)
    if options.dry_run or options.check:
        diff = "".join(
            difflib.unified_diff(
                original_text.splitlines(keepends=True),
                updated_text.splitlines(keepends=True),
                fromfile=f"a/{label}",
                tofile=f"b/{label}",
            )
        )
        report.diffs[target_file] = diff
    else:
        target_file.write_text(updated_text, encoding="utf-8")

    return report


def build_plan_from_manifest(
    manifest: dict[str, Any],
    *,
    package_name: str | None = None,
    all_packages: bool = False,
    source_names: list[str] | None = None,
    table_names: list[str] | None = None,
    case_sensitive_cols: bool = False,
) -> list[dict[str, Any]]:
    """Group existing sources from `manifest.json` into `codegen.generate_source` batches."""
    metadata = manifest.get("metadata") or {}
    root_package = metadata.get("project_name")
    target_package = None if all_packages else (package_name or root_package)

    raw_sources = manifest.get("sources") or {}
    if not isinstance(raw_sources, dict):
        raise TypeError("Expected 'sources' in manifest.json to be an object.")

    source_filter = set(source_names) if source_names else None
    table_filter = set(table_names) if table_names else None

    # Group by (original_file_path, source_name, database, schema, quoting_flags)
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for uid in sorted(raw_sources.keys()):
        node = raw_sources[uid]
        if not isinstance(node, dict):
            continue
        if target_package and node.get("package_name") != target_package:
            continue
        src_name = str(node.get("source_name", ""))
        tbl_name = str(node.get("name", ""))
        if source_filter is not None and src_name not in source_filter:
            continue
        if table_filter is not None and tbl_name not in table_filter:
            continue

        orig_path = str(node.get("original_file_path", "")).replace("\\", "/")
        database = node.get("database")
        schema = node.get("schema")
        quoting = node.get("quoting") if isinstance(node.get("quoting"), dict) else {}
        cs_db = bool(quoting.get("database"))
        cs_schema = bool(quoting.get("schema"))
        cs_table = bool(quoting.get("identifier"))

        key = (orig_path, src_name, database, schema, cs_db, cs_schema, cs_table)
        groups.setdefault(key, []).append(node)

    plan: list[dict[str, Any]] = []
    for (orig_path, src_name, database, schema, cs_db, cs_schema, cs_table), nodes in sorted(
        groups.items(), key=lambda item: (item[0][0], item[0][1], str(item[0][2]), str(item[0][3]))
    ):
        tables = [
            {
                "name": str(n["name"]),
                "identifier": str(n.get("identifier") or n["name"]),
            }
            for n in nodes
        ]
        gen_args: dict[str, Any] = {
            "schema_name": schema,
            "name": src_name,
            "table_names": [t["identifier"] for t in tables],
            "generate_columns": True,
            "include_data_types": True,
        }
        if database is not None:
            gen_args["database_name"] = database
        if cs_db:
            gen_args["case_sensitive_databases"] = True
        if cs_schema:
            gen_args["case_sensitive_schemas"] = True
        if cs_table:
            gen_args["case_sensitive_tables"] = True
        if case_sensitive_cols:
            gen_args["case_sensitive_cols"] = True

        plan.append(
            {
                "original_file_path": orig_path,
                "source_name": src_name,
                "database": database,
                "schema": schema,
                "tables": tables,
                "generate_source_args": gen_args,
            }
        )

    return plan


def format_report(report: MergeReport, options: MergeOptions) -> tuple[str, str]:
    """Return `(stdout_text, stderr_text)` summarizing the merge."""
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
        f"{len(report.stale_columns_removed)} stale column(s) removed"
        + (f", {len(report.tables_added)} table(s) added." if report.tables_added else ".")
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

    for unmatched in report.unmatched_sources:
        err_lines.append(
            f"WARNING [source not found in YAML]: source {unmatched!r} "
            "could not be located in the target YAML file — skipped."
        )

    return ("\n".join(out_lines), "\n".join(err_lines))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Plan `codegen.generate_source` calls for existing dbt sources and "
            "deterministically merge generated columns/data_types into existing "
            "source YAML files without losing metadata, tests, comments, or Jinja."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # `plan` subcommand
    plan_p = subparsers.add_parser(
        "plan",
        help="Read target/manifest.json and emit `codegen.generate_source` calls per source.",
    )
    plan_p.add_argument(
        "--manifest",
        default="target/manifest.json",
        help="Path to dbt manifest.json (default: target/manifest.json).",
    )
    plan_p.add_argument(
        "--package",
        default=None,
        help="Only include sources from this package (default: root project in manifest).",
    )
    plan_p.add_argument(
        "--all-packages",
        action="store_true",
        help="Include sources from installed packages as well as the root project.",
    )
    plan_p.add_argument(
        "--source",
        dest="sources",
        action="append",
        default=None,
        help="Filter to a specific source_name (repeatable).",
    )
    plan_p.add_argument(
        "--table",
        dest="tables",
        action="append",
        default=None,
        help="Filter to a specific YAML table name (repeatable).",
    )
    plan_p.add_argument(
        "--case-sensitive-cols",
        action="store_true",
        help="Include `case_sensitive_cols: true` in generated `generate_source` args.",
    )
    plan_p.add_argument(
        "--format",
        choices=("json", "shell"),
        default="json",
        help="Output format: structured JSON (default) or copy-pasteable shell commands.",
    )

    # `merge` subcommand
    merge_p = subparsers.add_parser(
        "merge",
        help="Merge `codegen.generate_source` YAML output into an existing source `.yml` file.",
    )
    merge_p.add_argument(
        "--target",
        "-t",
        required=True,
        help="Path to the existing source `.yml` file to update.",
    )
    merge_p.add_argument(
        "--generated",
        "-g",
        default="-",
        help="Path to YAML output from `codegen.generate_source` (default: stdin).",
    )
    merge_p.add_argument(
        "--source-name",
        default=None,
        help=(
            "Explicit `sources[].name` in the target YAML file to update "
            "(defaults to matching the `name` emitted by `generate_source`)."
        ),
    )
    merge_p.add_argument(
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
    merge_p.add_argument(
        "--overwrite-data-types",
        action="store_true",
        help=(
            "Overwrite existing non-empty `data_type` values when they differ from "
            "the warehouse (default: fill missing only and warn on mismatches)."
        ),
    )
    merge_p.add_argument(
        "--case-sensitive-match",
        action="store_true",
        help=(
            "Match existing YAML table/column names case-sensitively "
            "(default: case-insensitive match preserving existing YAML casing)."
        ),
    )
    merge_p.add_argument(
        "--add-missing-tables",
        action="store_true",
        help=(
            "Also append warehouse tables from `generate_source` that are not yet "
            "listed in the target YAML file (default: only update existing tables)."
        ),
    )
    merge_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show unified diff and summary without modifying the target file.",
    )
    merge_p.add_argument(
        "--check",
        action="store_true",
        help="Dry-run mode that exits with code 1 if the target file would be modified.",
    )
    merge_p.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress summary output on stdout (warnings and errors still print to stderr).",
    )

    return parser


def _run_plan(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest)
    if not manifest_path.is_file():
        print(
            f"ERROR: Manifest not found at {manifest_path}. Run `dbt parse` first.",
            file=sys.stderr,
        )
        return 2
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        plan = build_plan_from_manifest(
            manifest,
            package_name=args.package,
            all_packages=args.all_packages,
            source_names=args.sources,
            table_names=args.tables,
            case_sensitive_cols=args.case_sensitive_cols,
        )
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(plan, indent=2))
    else:
        script_ref = shlex.quote(str(Path(__file__)))
        for batch in plan:
            args_json = shlex.quote(json.dumps(batch["generate_source_args"]))
            target_q = shlex.quote(batch["original_file_path"])
            source_q = shlex.quote(batch["source_name"])
            print(
                f"dbt --quiet run-operation codegen.generate_source --args {args_json} "
                f"| uv run {script_ref} merge --target {target_q} --source-name {source_q}"
            )
    return 0


def _run_merge(args: argparse.Namespace) -> int:
    target_path = Path(args.target)
    if not target_path.is_file():
        print(f"ERROR: Target source YAML file not found: {target_path}", file=sys.stderr)
        return 2

    if args.generated == "-":
        raw_generated = sys.stdin.read()
    else:
        gen_path = Path(args.generated)
        if not gen_path.is_file():
            print(f"ERROR: Generated YAML file not found: {gen_path}", file=sys.stderr)
            return 2
        raw_generated = gen_path.read_text(encoding="utf-8")

    try:
        generated_sources = parse_generated_source_yaml(raw_generated)
    except (TypeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    options = MergeOptions(
        source_name=args.source_name,
        stale_columns=args.stale_columns,
        overwrite_data_types=args.overwrite_data_types,
        case_sensitive_match=args.case_sensitive_match,
        add_missing_tables=args.add_missing_tables,
        dry_run=args.dry_run,
        check=args.check,
    )

    report = merge_source_file(
        target_file=target_path,
        generated_sources=generated_sources,
        options=options,
        display_file_path=args.target,
    )

    stdout_text, stderr_text = format_report(report, options)
    if stdout_text and not args.quiet:
        print(stdout_text)
    if stderr_text:
        print(stderr_text, file=sys.stderr)

    if options.check and report.has_changes:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.command == "plan":
        return _run_plan(args)
    if args.command == "merge":
        return _run_merge(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
