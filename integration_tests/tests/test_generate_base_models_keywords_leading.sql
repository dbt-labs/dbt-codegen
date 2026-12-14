{#- Reserved-keyword columns must come out quoted with their stored case, and other columns unchanged (dbt-codegen#261). #}
{% set order_col = "ORDER" if target.type == "snowflake" else "order" %}
{% set group_col = "GROUP" if target.type == "snowflake" else "group" %}

{% set actual_base_model = codegen.generate_base_model(
    source_name='codegen_integration_tests__data_source_schema',
    table_name='codegen_integration_tests__data_source_table_keywords',
    leading_commas=True
  )
%}

{% set expected_base_model %}

with source as (

    select * from {%raw%}{{ source('codegen_integration_tests__data_source_schema', 'codegen_integration_tests__data_source_table_keywords') }}{%endraw%}

),

renamed as (

    select
        my_integer_col
        , {{ adapter.quote(order_col) }}
        , {{ adapter.quote(group_col) }}

    from source

)

select * from renamed
{% endset %}

{{ assert_equal (actual_base_model | trim, expected_base_model | trim) }}
