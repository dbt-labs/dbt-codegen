select
    *
from {{ source('codegen_integration_tests__renamed_table_source', 'codegen_integration_tests__data_source_table_with_identifier') }}
