{% set actual_json = codegen.get_existing_source_schemas(
    source_names=['codegen_integration_tests__data_source_schema'],
    table_names=['codegen_integration_tests__data_source_table_case_sensitive'],
    case_sensitive_cols=True,
    include_data_types=False
) %}

{% set sep = '/' if codegen.is_os_mac_or_linux() else '\\' %}
{% set expected_path = 'models' ~ sep ~ 'source.yml' %}
{% set expected_schema = target.schema ~ '__data_source_schema' %}

{% set expected_payload = {
    'schema_version': 1,
    'sources': [
        {
            'unique_id': 'source.codegen_integration_tests.codegen_integration_tests__data_source_schema.codegen_integration_tests__data_source_table_case_sensitive',
            'package_name': 'codegen_integration_tests',
            'original_file_path': expected_path,
            'source_name': 'codegen_integration_tests__data_source_schema',
            'name': 'codegen_integration_tests__data_source_table_case_sensitive',
            'database': target.database,
            'schema': expected_schema,
            'identifier': 'codegen_integration_tests__data_source_table_case_sensitive',
            'relation_found': true,
            'columns': [
                {'name': 'My_Integer_Col'},
                {'name': 'My_Bool_Col'},
            ],
        },
    ],
} %}

{{ assert_equal(actual_json | trim, tojson(expected_payload, sort_keys=True) | trim) }}
