{% set actual_json = codegen.get_existing_source_schemas(
    source_names=['raw_data_source']
) %}

{% set sep = '/' if codegen.is_os_mac_or_linux() else '\\' %}
{% set expected_path = 'models' ~ sep ~ 'source_raw_data.yml' %}
{% set expected_schema = target.schema ~ '_raw_data' %}

{% set expected_payload = {
    'schema_version': 1,
    'sources': [
        {
            'unique_id': 'source.codegen_integration_tests.raw_data_source.aliased_a_relation',
            'package_name': 'codegen_integration_tests',
            'original_file_path': expected_path,
            'source_name': 'raw_data_source',
            'name': 'aliased_a_relation',
            'database': target.database,
            'schema': expected_schema,
            'identifier': 'data__a_relation',
            'relation_found': true,
            'columns': [
                {'name': 'col_a', 'data_type': integer_type_value() | trim},
                {'name': 'col_b', 'data_type': text_type_value() | trim},
            ],
        },
        {
            'unique_id': 'source.codegen_integration_tests.raw_data_source.nonexistent_table',
            'package_name': 'codegen_integration_tests',
            'original_file_path': expected_path,
            'source_name': 'raw_data_source',
            'name': 'nonexistent_table',
            'database': target.database,
            'schema': expected_schema,
            'identifier': 'nonexistent_table',
            'relation_found': false,
            'columns': [],
        },
    ],
} %}

{{ assert_equal(actual_json | trim, tojson(expected_payload, sort_keys=True) | trim) }}
