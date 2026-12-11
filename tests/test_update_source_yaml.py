"""Unit tests for scripts/update_source_yaml.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Allow importing scripts/update_source_yaml.py directly without packaging it
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import update_source_yaml as updater


def _make_payload(sources: list[dict]) -> str:
    return json.dumps({"schema_version": 1, "sources": sources})


def _source_entry(
    *,
    file_path: str = "models/sources.yml",
    source_name: str = "raw_shop",
    name: str = "orders",
    identifier: str | None = None,
    columns: list[dict] | None = None,
    relation_found: bool = True,
) -> dict:
    return {
        "unique_id": f"source.my_proj.{source_name}.{name}",
        "package_name": "my_proj",
        "original_file_path": file_path,
        "source_name": source_name,
        "name": name,
        "database": "raw",
        "schema": source_name,
        "identifier": identifier or name,
        "relation_found": relation_found,
        "columns": columns if columns is not None else [],
    }


class TestParsePayload:
    def test_parses_clean_json(self) -> None:
        raw = _make_payload(
            [
                _source_entry(
                    columns=[
                        {"name": "id", "data_type": "integer"},
                        {"name": "status", "data_type": "varchar"},
                    ]
                )
            ]
        )
        parsed = updater.parse_schema_payload(raw)
        assert len(parsed) == 1
        assert parsed[0].source_name == "raw_shop"
        assert parsed[0].columns == (
            updater.ColumnSchema("id", "integer"),
            updater.ColumnSchema("status", "varchar"),
        )

    def test_extracts_json_from_noisy_dbt_logs(self) -> None:
        payload = _make_payload(
            [_source_entry(columns=[{"name": "id", "data_type": "bigint"}])]
        )
        noisy = (
            "10:00:01  Running with dbt=1.8.0\n"
            "10:00:02  Registered adapter: postgres=1.8.0\n"
            f"{payload}\n"
            "10:00:03  Done.\n"
        )
        parsed = updater.parse_schema_payload(noisy)
        assert len(parsed) == 1
        assert parsed[0].columns[0] == updater.ColumnSchema("id", "bigint")

    def test_rejects_empty_or_invalid_input(self) -> None:
        with pytest.raises(ValueError, match="empty"):
            updater.parse_schema_payload("   \n")
        with pytest.raises(ValueError, match="Could not find"):
            updater.parse_schema_payload("just some text without json")
        with pytest.raises(ValueError, match="Unsupported schema_version"):
            updater.parse_schema_payload(json.dumps({"schema_version": 99, "sources": []}))


class TestLosslessYamlUpdate:
    def test_preserves_metadata_comments_tests_and_jinja(self, tmp_path: Path) -> None:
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        file_path="models/staging/_sources.yml",
                        source_name="raw_shop",
                        name="orders",
                        identifier="raw_orders_v2",
                        columns=[
                            {"name": "id", "data_type": "integer"},
                            {"name": "status", "data_type": "varchar"},
                            {"name": "order_total", "data_type": "numeric"},
                        ],
                    )
                ]
            )
        )

        report = updater.update_source_files(schemas, tmp_path, updater.UpdateOptions())

        assert len(report.files_modified) == 1
        assert len(report.data_types_added) == 2
        assert len(report.columns_added) == 1
        assert not report.stale_columns_flagged

        updated = source_file.read_text(encoding="utf-8")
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
        assert updated == expected

        # Idempotent on second run
        report2 = updater.update_source_files(schemas, tmp_path, updater.UpdateOptions())
        assert not report2.has_changes
        assert source_file.read_text(encoding="utf-8") == expected

    def test_adds_columns_key_when_table_has_none_or_empty(self, tmp_path: Path) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        name="customers",
                        columns=[{"name": "customer_id", "data_type": "integer"}],
                    ),
                    _source_entry(
                        name="payments",
                        columns=[{"name": "payment_id", "data_type": "varchar"}],
                    ),
                ]
            )
        )

        report = updater.update_source_files(schemas, tmp_path, updater.UpdateOptions())
        assert len(report.columns_added) == 2

        updated = source_file.read_text(encoding="utf-8")
        assert (
            updated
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
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        columns=[
                            {"name": "id", "data_type": "integer"},
                            {"name": "status", "data_type": "varchar"},
                        ]
                    )
                ]
            )
        )

        opts = updater.UpdateOptions(stale_columns=policy)  # type: ignore[arg-type]
        report = updater.update_source_files(schemas, tmp_path, opts)
        updated = source_file.read_text(encoding="utf-8")

        if policy == "flag":
            assert not report.has_changes
            assert len(report.stale_columns_flagged) == 1
            assert report.stale_columns_flagged[0].column_name == "legacy_removed_col"
            assert not report.stale_columns_removed
            assert "legacy_removed_col" in updated
        elif policy == "keep":
            assert not report.has_changes
            assert not report.stale_columns_flagged
            assert not report.stale_columns_removed
            assert "legacy_removed_col" in updated
        elif policy == "remove":
            assert report.has_changes
            assert not report.stale_columns_flagged
            assert len(report.stale_columns_removed) == 1
            assert report.stale_columns_removed[0].column_name == "legacy_removed_col"
            assert "legacy_removed_col" not in updated
            assert "name: id" in updated
            assert "name: status" in updated

    def test_existing_data_type_preserve_vs_overwrite(self, tmp_path: Path) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        columns=[
                            {"name": "amount", "data_type": "numeric"},
                            {"name": "status", "data_type": "varchar"},
                        ]
                    )
                ]
            )
        )

        # Default: keep existing data_type and warn on real mismatch, ignore case-only diff
        report_default = updater.update_source_files(
            schemas, tmp_path, updater.UpdateOptions(overwrite_data_types=False)
        )
        assert not report_default.has_changes
        assert len(report_default.data_type_mismatches) == 1
        assert report_default.data_type_mismatches[0].column_name == "amount"
        assert "decimal(18, 2)" in source_file.read_text(encoding="utf-8")

        # Overwrite enabled: updates mismatched data_type
        report_overwrite = updater.update_source_files(
            schemas, tmp_path, updater.UpdateOptions(overwrite_data_types=True)
        )
        assert report_overwrite.has_changes
        assert len(report_overwrite.data_types_updated) == 1
        assert report_overwrite.data_types_updated[0].previous_data_type == "decimal(18, 2)"
        assert report_overwrite.data_types_updated[0].data_type == "numeric"
        assert "data_type: numeric" in source_file.read_text(encoding="utf-8")

    def test_case_insensitive_vs_sensitive_column_matching(self, tmp_path: Path) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [_source_entry(columns=[{"name": "customer_id", "data_type": "integer"}])]
            )
        )

        # Default case-insensitive match: preserves `Customer_ID`, no duplicate added
        report = updater.update_source_files(
            schemas, tmp_path, updater.UpdateOptions(case_sensitive_match=False)
        )
        assert len(report.data_types_added) == 1
        assert not report.columns_added
        assert not report.stale_columns_flagged
        updated = source_file.read_text(encoding="utf-8")
        assert "name: Customer_ID" in updated
        assert "data_type: integer" in updated
        assert "name: customer_id" not in updated

        # Case-sensitive match treats Customer_ID as stale and adds customer_id
        source_file.write_text(original, encoding="utf-8")
        report_cs = updater.update_source_files(
            schemas, tmp_path, updater.UpdateOptions(case_sensitive_match=True)
        )
        assert len(report_cs.columns_added) == 1
        assert len(report_cs.stale_columns_flagged) == 1

    def test_skips_missing_relation_without_wiping_columns(self, tmp_path: Path) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        name="missing_in_dev",
                        relation_found=False,
                        columns=[],
                    )
                ]
            )
        )

        report = updater.update_source_files(
            schemas, tmp_path, updater.UpdateOptions(stale_columns="remove")
        )
        assert not report.has_changes
        assert not report.stale_columns_removed
        assert len(report.missing_relations) == 1
        assert source_file.read_text(encoding="utf-8") == original

    def test_preserves_flush_indent_and_untouched_sources(self, tmp_path: Path) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [_source_entry(columns=[{"name": "id", "data_type": "integer"}])]
            )
        )

        report = updater.update_source_files(schemas, tmp_path, updater.UpdateOptions())
        assert report.has_changes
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

    def test_handles_windows_paths_and_split_source_files(self, tmp_path: Path) -> None:
        f1 = tmp_path / "models" / "src_a.yml"
        f2 = tmp_path / "models" / "src_b.yml"
        f1.parent.mkdir(parents=True)
        f1.write_text(
            "version: 2\nsources:\n  - name: shared\n    tables:\n      - name: t1\n",
            encoding="utf-8",
        )
        f2.write_text(
            "version: 2\nsources:\n  - name: shared\n    tables:\n      - name: t2\n",
            encoding="utf-8",
        )

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        file_path=r"models\src_a.yml",
                        source_name="shared",
                        name="t1",
                        columns=[{"name": "a", "data_type": "int"}],
                    ),
                    _source_entry(
                        file_path="models/src_b.yml",
                        source_name="shared",
                        name="t2",
                        columns=[{"name": "b", "data_type": "text"}],
                    ),
                ]
            )
        )

        report = updater.update_source_files(schemas, tmp_path, updater.UpdateOptions())
        assert len(report.files_modified) == 2
        assert "data_type: int" in f1.read_text(encoding="utf-8")
        assert "data_type: text" in f2.read_text(encoding="utf-8")


class TestCliModes:
    def test_dry_run_and_check_exit_codes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
        original = (
            "version: 2\n\nsources:\n  - name: raw_shop\n    tables:\n"
            "      - name: orders\n        columns:\n          - name: id\n"
        )
        source_file.write_text(original, encoding="utf-8")

        input_file = tmp_path / "schemas.json"
        input_file.write_text(
            _make_payload(
                [_source_entry(columns=[{"name": "id", "data_type": "integer"}])]
            ),
            encoding="utf-8",
        )

        # --dry-run returns 0 and leaves file untouched
        rc = updater.main(
            [
                "--input",
                str(input_file),
                "--project-dir",
                str(tmp_path),
                "--dry-run",
            ]
        )
        assert rc == 0
        assert source_file.read_text(encoding="utf-8") == original
        captured = capsys.readouterr()
        assert "+            data_type: integer" in captured.out

        # --check returns 1 when changes are needed and leaves file untouched
        rc_check = updater.main(
            [
                "--input",
                str(input_file),
                "--project-dir",
                str(tmp_path),
                "--check",
            ]
        )
        assert rc_check == 1
        assert source_file.read_text(encoding="utf-8") == original

        # Normal run applies changes and returns 0
        rc_apply = updater.main(
            [
                "--input",
                str(input_file),
                "--project-dir",
                str(tmp_path),
            ]
        )
        assert rc_apply == 0
        assert "data_type: integer" in source_file.read_text(encoding="utf-8")

        # --check now returns 0
        rc_check_after = updater.main(
            [
                "--input",
                str(input_file),
                "--project-dir",
                str(tmp_path),
                "--check",
            ]
        )
        assert rc_check_after == 0

    def test_fills_null_and_empty_data_types_and_complex_dialect_types(
        self, tmp_path: Path
    ) -> None:
        source_file = tmp_path / "models" / "sources.yml"
        source_file.parent.mkdir(parents=True)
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

        schemas = updater.parse_schema_payload(
            _make_payload(
                [
                    _source_entry(
                        columns=[
                            {"name": "amount", "data_type": "number(38, 2)"},
                            {"name": "payload", "data_type": "struct<id int64, tags array<string>>"},
                        ]
                    )
                ]
            )
        )

        report = updater.update_source_files(schemas, tmp_path, updater.UpdateOptions())
        assert len(report.data_types_added) == 2

        # Must re-parse cleanly as valid YAML with exact complex data_type strings
        yaml = updater.make_yaml()
        reparsed = yaml.load(source_file.read_text(encoding="utf-8"))
        cols = reparsed["sources"][0]["tables"][0]["columns"]
        assert cols[0]["data_type"] == "number(38, 2)"
        assert cols[1]["data_type"] == "struct<id int64, tags array<string>>"

    def test_missing_input_file_and_invalid_json_exit_code_2(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert updater.main(["--input", str(tmp_path / "does_not_exist.json")]) == 2
        assert "Input file not found" in capsys.readouterr().err

        bad_file = tmp_path / "bad.json"
        bad_file.write_text("not json at all", encoding="utf-8")
        assert updater.main(["--input", str(bad_file)]) == 2
        assert "ERROR:" in capsys.readouterr().err
