"""Unit tests for skills/update-source-yaml/scripts/merge_source_yaml.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = (
    Path(__file__).resolve().parent.parent / "skills" / "update-source-yaml" / "scripts"
)
sys.path.insert(0, str(SCRIPTS_DIR))

import merge_source_yaml as merger


class TestParseGeneratedYaml:
    def test_parses_clean_generate_source_output(self) -> None:
        raw = """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
            data_type: integer
          - name: status
            data_type: varchar
"""
        sources = merger.parse_generated_source_yaml(raw)
        assert len(sources) == 1
        assert sources[0].name == "raw_shop"
        assert len(sources[0].tables) == 1
        assert sources[0].tables[0].relation_found is True
        assert sources[0].tables[0].columns == (
            merger.ColumnSchema("id", "integer"),
            merger.ColumnSchema("status", "varchar"),
        )

    def test_extracts_yaml_from_noisy_dbt_logs(self) -> None:
        noisy = """10:00:01  Running with dbt=1.12.8
10:00:02  Registered adapter: postgres=1.9.0
version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
            data_type: bigint

============================== Execution Summary ===============================
Finished 'run-operation' successfully for target 'dev' [420ms]
"""
        sources = merger.parse_generated_source_yaml(noisy)
        assert len(sources) == 1
        assert sources[0].tables[0].columns == (merger.ColumnSchema("id", "bigint"),)

    def test_marks_table_with_empty_columns_as_not_found(self) -> None:
        raw = """version: 2

sources:
  - name: raw_shop
    tables:
      - name: missing_table
        columns:

      - name: orders
        columns:
          - name: id
            data_type: integer
"""
        sources = merger.parse_generated_source_yaml(raw)
        assert sources[0].tables[0].name == "missing_table"
        assert sources[0].tables[0].relation_found is False
        assert sources[0].tables[0].columns == ()
        assert sources[0].tables[1].relation_found is True

    def test_rejects_empty_or_invalid_input(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            merger.parse_generated_source_yaml("   \n")
        with pytest.raises(ValueError, match="Could not find"):
            merger.parse_generated_source_yaml("no yaml here")


class TestLosslessMerge:
    def test_preserves_metadata_comments_tests_jinja_and_identifier(
        self, tmp_path: Path
    ) -> None:
        source_file = tmp_path / "models" / "staging" / "_sources.yml"
        source_file.parent.mkdir(parents=True)
        original = """# Top-level comment about raw sources
version: 2

sources:
  - name: raw_shop
    description: '{{ doc("raw_shop_desc") }}'
    database: "{{ env_var('RAW_DATABASE') }}"
    schema: "{{ target.schema ~ '__raw' }}"
    loader: fivetran
    config:
      freshness:
        warn_after: {count: 12, period: hour}
    tables:
      # Orders table with custom identifier
      - name: orders
        identifier: raw_orders_v2
        description: Customer orders
        loaded_at_field: _fivetran_synced
        meta:
          owner: data-eng
        columns:
          - name: id # primary key
            description: Unique order ID
            data_tests:
              - unique
              - not_null
          - name: status
            description: "Order status"
"""
        source_file.write_text(original, encoding="utf-8")

        # Note: generate_source emits the warehouse identifier (`raw_orders_v2`) as table name
        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: raw_orders_v2
        columns:
          - name: id
            data_type: integer
          - name: status
            data_type: varchar
          - name: order_total
            data_type: numeric
"""
        )

        report = merger.merge_source_file(source_file, generated, merger.MergeOptions())

        assert len(report.files_modified) == 1
        assert len(report.data_types_added) == 2
        assert len(report.columns_added) == 1
        assert not report.stale_columns_flagged

        expected = """# Top-level comment about raw sources
version: 2

sources:
  - name: raw_shop
    description: '{{ doc("raw_shop_desc") }}'
    database: "{{ env_var('RAW_DATABASE') }}"
    schema: "{{ target.schema ~ '__raw' }}"
    loader: fivetran
    config:
      freshness:
        warn_after: {count: 12, period: hour}
    tables:
      # Orders table with custom identifier
      - name: orders
        identifier: raw_orders_v2
        description: Customer orders
        loaded_at_field: _fivetran_synced
        meta:
          owner: data-eng
        columns:
          - name: id # primary key
            data_type: integer
            description: Unique order ID
            data_tests:
              - unique
              - not_null
          - name: status
            data_type: varchar
            description: "Order status"
          - name: order_total
            data_type: numeric
"""
        assert source_file.read_text(encoding="utf-8") == expected

        # Idempotent on second run
        report2 = merger.merge_source_file(source_file, generated, merger.MergeOptions())
        assert not report2.has_changes
        assert source_file.read_text(encoding="utf-8") == expected

    def test_adds_columns_key_when_missing_or_empty_flow_list(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yml"
        source_file.write_text(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: customers
      - name: payments
        columns: []
""",
            encoding="utf-8",
        )

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: customers
        columns:
          - name: customer_id
            data_type: integer
      - name: payments
        columns:
          - name: payment_id
            data_type: varchar
"""
        )

        report = merger.merge_source_file(source_file, generated, merger.MergeOptions())
        assert len(report.columns_added) == 2
        assert (
            source_file.read_text(encoding="utf-8")
            == """version: 2

sources:
  - name: raw_shop
    tables:
      - name: customers
        columns:
          - name: customer_id
            data_type: integer
      - name: payments
        columns:
          - name: payment_id
            data_type: varchar
"""
        )

    @pytest.mark.parametrize("policy", ["flag", "keep", "remove"])
    def test_stale_column_policies(self, tmp_path: Path, policy: str) -> None:
        source_file = tmp_path / "sources.yml"
        source_file.write_text(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
            data_type: integer
          - name: legacy_removed_col
            description: Old column no longer in warehouse
            data_type: text
          - name: status
            data_type: varchar
""",
            encoding="utf-8",
        )

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
            data_type: integer
          - name: status
            data_type: varchar
"""
        )

        opts = merger.MergeOptions(stale_columns=policy)  # type: ignore[arg-type]
        report = merger.merge_source_file(source_file, generated, opts)
        updated = source_file.read_text(encoding="utf-8")

        if policy == "flag":
            assert not report.has_changes
            assert len(report.stale_columns_flagged) == 1
            assert report.stale_columns_flagged[0].column_name == "legacy_removed_col"
            assert "legacy_removed_col" in updated
        elif policy == "keep":
            assert not report.has_changes
            assert not report.stale_columns_flagged
            assert not report.stale_columns_removed
            assert "legacy_removed_col" in updated
        elif policy == "remove":
            assert report.has_changes
            assert len(report.stale_columns_removed) == 1
            assert "legacy_removed_col" not in updated
            assert "name: id" in updated
            assert "name: status" in updated

    def test_existing_data_type_preserve_vs_overwrite(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yml"
        source_file.write_text(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: amount
            data_type: decimal(18, 2)
          - name: status
            data_type: VARCHAR
""",
            encoding="utf-8",
        )

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: amount
            data_type: numeric
          - name: status
            data_type: varchar
"""
        )

        # Default preserves curated data_type, warns on real diff, ignores case-only diff
        report_default = merger.merge_source_file(
            source_file, generated, merger.MergeOptions(overwrite_data_types=False)
        )
        assert not report_default.has_changes
        assert len(report_default.data_type_mismatches) == 1
        assert report_default.data_type_mismatches[0].column_name == "amount"

        # --overwrite-data-types updates mismatched value
        report_overwrite = merger.merge_source_file(
            source_file, generated, merger.MergeOptions(overwrite_data_types=True)
        )
        assert report_overwrite.has_changes
        assert len(report_overwrite.data_types_updated) == 1
        assert "data_type: numeric" in source_file.read_text(encoding="utf-8")

    def test_ignores_extra_warehouse_tables_unless_opted_in(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yml"
        source_file.write_text(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
""",
            encoding="utf-8",
        )

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
            data_type: integer
      - name: unrelated_warehouse_table
        columns:
          - name: x
            data_type: text
"""
        )

        report = merger.merge_source_file(source_file, generated, merger.MergeOptions())
        assert not report.tables_added
        assert "unrelated_warehouse_table" not in source_file.read_text(encoding="utf-8")

        report_add = merger.merge_source_file(
            source_file, generated, merger.MergeOptions(add_missing_tables=True)
        )
        assert len(report_add.tables_added) == 1
        assert "unrelated_warehouse_table" in source_file.read_text(encoding="utf-8")

    def test_skips_missing_relation_without_wiping_columns(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yml"
        original = """version: 2

sources:
  - name: raw_shop
    tables:
      - name: missing_in_dev
        columns:
          - name: id
            description: Keep me!
"""
        source_file.write_text(original, encoding="utf-8")

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: missing_in_dev
        columns:
"""
        )

        report = merger.merge_source_file(
            source_file, generated, merger.MergeOptions(stale_columns="remove")
        )
        assert not report.has_changes
        assert len(report.missing_relations) == 1
        assert source_file.read_text(encoding="utf-8") == original

    def test_case_insensitive_vs_sensitive_matching(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yml"
        original = """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: Customer_ID
            description: Mixed case name in YAML
"""
        source_file.write_text(original, encoding="utf-8")

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: customer_id
            data_type: integer
"""
        )

        report = merger.merge_source_file(
            source_file, generated, merger.MergeOptions(case_sensitive_match=False)
        )
        assert len(report.data_types_added) == 1
        assert not report.columns_added
        updated = source_file.read_text(encoding="utf-8")
        assert "name: Customer_ID" in updated
        assert "name: customer_id" not in updated

        source_file.write_text(original, encoding="utf-8")
        report_cs = merger.merge_source_file(
            source_file, generated, merger.MergeOptions(case_sensitive_match=True)
        )
        assert len(report_cs.columns_added) == 1
        assert len(report_cs.stale_columns_flagged) == 1

    def test_preserves_flush_indent_and_untouched_sources(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yml"
        source_file.write_text(
            """version: 2

sources:
- name: raw_shop
  tables:
  - name: orders
    columns:
    - name: id
- name: untouched_source
  tables:
  - name: events
""",
            encoding="utf-8",
        )

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: id
            data_type: integer
"""
        )

        merger.merge_source_file(source_file, generated, merger.MergeOptions())
        assert (
            source_file.read_text(encoding="utf-8")
            == """version: 2

sources:
- name: raw_shop
  tables:
  - name: orders
    columns:
    - name: id
      data_type: integer
- name: untouched_source
  tables:
  - name: events
"""
        )

    def test_fills_null_and_empty_data_types_and_complex_dialect_types(
        self, tmp_path: Path
    ) -> None:
        source_file = tmp_path / "sources.yml"
        source_file.write_text(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: amount
            data_type: null
          - name: payload
            data_type: ""
""",
            encoding="utf-8",
        )

        generated = merger.parse_generated_source_yaml(
            """version: 2

sources:
  - name: raw_shop
    tables:
      - name: orders
        columns:
          - name: amount
            data_type: "number(38, 2)"
          - name: payload
            data_type: "struct<id int64, tags array<string>>"
"""
        )

        report = merger.merge_source_file(source_file, generated, merger.MergeOptions())
        assert len(report.data_types_added) == 2

        yaml = merger.make_yaml()
        reparsed = yaml.load(source_file.read_text(encoding="utf-8"))
        cols = reparsed["sources"][0]["tables"][0]["columns"]
        assert cols[0]["data_type"] == "number(38, 2)"
        assert cols[1]["data_type"] == "struct<id int64, tags array<string>>"


class TestPlanFromManifest:
    def test_groups_root_project_sources_and_resolves_identifiers(self) -> None:
        manifest = {
            "metadata": {"project_name": "my_proj"},
            "sources": {
                "source.my_proj.raw_shop.orders": {
                    "package_name": "my_proj",
                    "original_file_path": r"models\staging\_sources.yml",
                    "source_name": "raw_shop",
                    "name": "orders",
                    "database": "RAW_DB",
                    "schema": "SHOP",
                    "identifier": "raw_orders_v2",
                    "quoting": {"database": False, "schema": False, "identifier": True},
                },
                "source.my_proj.raw_shop.customers": {
                    "package_name": "my_proj",
                    "original_file_path": r"models\staging\_sources.yml",
                    "source_name": "raw_shop",
                    "name": "customers",
                    "database": "RAW_DB",
                    "schema": "SHOP",
                    "identifier": "customers",
                    "quoting": {"database": False, "schema": False, "identifier": False},
                },
                "source.other_pkg.ext.tbl": {
                    "package_name": "other_pkg",
                    "original_file_path": "models/ext.yml",
                    "source_name": "ext",
                    "name": "tbl",
                    "database": "EXT",
                    "schema": "EXT",
                    "identifier": "tbl",
                },
            },
        }

        plan = merger.build_plan_from_manifest(manifest, case_sensitive_cols=True)
        # Only root project sources; quoting difference splits into 2 batches
        assert len(plan) == 2
        assert all(b["original_file_path"] == "models/staging/_sources.yml" for b in plan)

        quoted_batch = next(b for b in plan if b["generate_source_args"].get("case_sensitive_tables"))
        assert quoted_batch["generate_source_args"] == {
            "schema_name": "SHOP",
            "database_name": "RAW_DB",
            "name": "raw_shop",
            "table_names": ["raw_orders_v2"],
            "generate_columns": True,
            "include_data_types": True,
            "case_sensitive_tables": True,
            "case_sensitive_cols": True,
        }

        all_pkg_plan = merger.build_plan_from_manifest(manifest, all_packages=True)
        assert len(all_pkg_plan) == 3

        filtered = merger.build_plan_from_manifest(manifest, table_names=["customers"])
        assert len(filtered) == 1
        assert filtered[0]["generate_source_args"]["table_names"] == ["customers"]


class TestCli:
    def test_merge_dry_run_and_check_exit_codes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source_file = tmp_path / "sources.yml"
        original = (
            "version: 2\n\nsources:\n  - name: raw_shop\n    tables:\n"
            "      - name: orders\n        columns:\n          - name: id\n"
        )
        source_file.write_text(original, encoding="utf-8")

        gen_file = tmp_path / "generated.yml"
        gen_file.write_text(
            "version: 2\nsources:\n  - name: raw_shop\n    tables:\n"
            "      - name: orders\n        columns:\n"
            "          - name: id\n            data_type: integer\n",
            encoding="utf-8",
        )

        rc_dry = merger.main(
            ["merge", "--target", str(source_file), "--generated", str(gen_file), "--dry-run"]
        )
        assert rc_dry == 0
        assert source_file.read_text(encoding="utf-8") == original
        assert "+            data_type: integer" in capsys.readouterr().out

        rc_check = merger.main(
            ["merge", "--target", str(source_file), "--generated", str(gen_file), "--check"]
        )
        assert rc_check == 1

        rc_apply = merger.main(
            ["merge", "--target", str(source_file), "--generated", str(gen_file)]
        )
        assert rc_apply == 0
        assert "data_type: integer" in source_file.read_text(encoding="utf-8")

        rc_check_after = merger.main(
            ["merge", "--target", str(source_file), "--generated", str(gen_file), "--check"]
        )
        assert rc_check_after == 0

    def test_plan_cli_json_and_shell(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "metadata": {"project_name": "demo"},
                    "sources": {
                        "source.demo.raw.orders": {
                            "package_name": "demo",
                            "original_file_path": "models/_sources.yml",
                            "source_name": "raw",
                            "name": "orders",
                            "database": "raw_db",
                            "schema": "raw_schema",
                            "identifier": "raw_orders",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        assert merger.main(["plan", "--manifest", str(manifest_path)]) == 0
        parsed = json.loads(capsys.readouterr().out)
        assert parsed[0]["generate_source_args"]["table_names"] == ["raw_orders"]

        assert (
            merger.main(["plan", "--manifest", str(manifest_path), "--format", "shell"]) == 0
        )
        shell_out = capsys.readouterr().out
        assert "codegen.generate_source" in shell_out
        assert "merge --target models/_sources.yml --source-name raw" in shell_out


class TestSkillMetadata:
    def test_skill_frontmatter_matches_agentskills_spec(self) -> None:
        skill_dir = (
            Path(__file__).resolve().parent.parent / "skills" / "update-source-yaml"
        )
        content = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        assert content.startswith("---\n")
        _, frontmatter, _ = content.split("---\n", 2)
        parsed = merger.YAML(typ="safe").load(frontmatter)
        assert isinstance(parsed, dict)
        assert parsed["name"] == skill_dir.name
        assert isinstance(parsed["description"], str) and parsed["description"].strip()
