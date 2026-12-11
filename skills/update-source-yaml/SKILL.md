---
name: update-source-yaml
description: "Backfill or refresh column names and data_types on existing dbt source YAML files using codegen.generate_source without losing descriptions, data_tests, freshness, comments, formatting, or Jinja expressions. Use when adding data_type to existing sources (e.g., for schema_origin: local in dbt v2) or syncing source YAML schemas with the warehouse."
---

# Update Existing Source YAML Files

Deterministically enrich existing dbt source `.yml` files with warehouse column names and `data_type` values by calling `codegen.generate_source` and merging its output with the bundled PEP 723 round-trip YAML script (`scripts/merge_source_yaml.py`).

Never hand-edit or overwrite existing source `.yml` files directly with `generate_source` output—always use `merge_source_yaml.py` so comments, `data_tests`, descriptions, freshness, `identifier` overrides, formatting, and Jinja (`{{ doc(...) }}`, `{{ env_var(...) }}`) are preserved losslessly.

## Prerequisites

- The `dbt-labs/codegen` package is installed (`dbt deps`).
- A working dbt profile/target that can read metadata for the target source tables.
- `uv` is available to run the bundled PEP 723 script (installs `ruamel.yaml` automatically).

Let `<SCRIPT>` be `scripts/merge_source_yaml.py` inside this skill's directory.

## Workflow

### 1. Parse the project and generate a batch plan

Run `dbt parse` to resolve Jinja `database`/`schema` values and table `identifier` overrides into `target/manifest.json`, then plan the `codegen.generate_source` calls:

```bash
dbt parse
uv run <SCRIPT> plan --manifest target/manifest.json
```

Optional filters for `plan`:
- `--source <source_name>` (repeatable) to scope to specific sources.
- `--table <table_name>` (repeatable) to scope to specific YAML tables.
- `--case-sensitive-cols` to preserve warehouse column casing instead of lowercasing.
- `--all-packages` or `--package <name>` to include non-root packages (defaults to root project only).

### 2. Preview changes (`--dry-run`) or apply in place

For each batch in the plan, run `codegen.generate_source` with the batch's `generate_source_args` and pipe it directly into `merge`:

```bash
dbt --quiet run-operation codegen.generate_source --args '<generate_source_args>' \
  | uv run <SCRIPT> merge \
      --target <original_file_path> \
      --source-name <source_name> \
      --dry-run
```

Remove `--dry-run` to write updates in place. You can also emit ready-to-run shell commands directly with `uv run <SCRIPT> plan --format shell`.

### 3. Review options and warnings

Useful `merge` flags:
- `--stale-columns {flag,keep,remove}` (default: `flag`): How to handle columns present in YAML that were not found in the warehouse.
  - `flag`: Keep them in YAML and emit a warning (default).
  - `keep`: Silently keep them in YAML.
  - `remove`: Delete them from YAML.
- `--overwrite-data-types`: Overwrite existing non-empty `data_type` values when they differ from the warehouse (default: fill missing only and warn on mismatches).
- `--case-sensitive-match`: Match existing YAML table/column names case-sensitively (default: case-insensitive match preserving existing YAML casing).
- `--add-missing-tables`: Append warehouse tables not yet listed in the YAML file (default: only update tables already defined in the project).
- `--check`: Dry-run mode that exits with code `1` if any file would be modified.

Always report warnings emitted on `stderr` to the user:
- **`[stale column]`**: Columns still in YAML that no longer exist in the warehouse—ask the user if they want to re-run with `--stale-columns remove` or keep them.
- **`[data_type mismatch]`**: Existing `data_type` differs from the warehouse—confirm before passing `--overwrite-data-types` (especially when precision/scale like `decimal(18, 2)` was curated by hand).
- **`[relation not found]`**: Table was missing or inaccessible in the warehouse target—skipped safely without modifying existing columns.

### 4. Verify

Re-run `dbt parse` (or `dbt compile` if enabling `schema_origin: local`) to confirm the updated source YAML files parse and validate cleanly.
