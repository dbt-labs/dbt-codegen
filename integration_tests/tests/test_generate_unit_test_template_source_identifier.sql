{% set actual_model_yaml = codegen.generate_unit_test_template(
    model_name='child_of_source_with_identifier',
  )
%}

-- depends_on: {{ ref('child_of_source_with_identifier') }}

{% set expected_model_yaml %}
unit_tests:
  - name: unit_test_child_of_source_with_identifier
    model: child_of_source_with_identifier

    given:
      - input: source("codegen_integration_tests__renamed_table_source", "codegen_integration_tests__data_source_table_with_identifier")
        rows:
          - my_integer_col: 
            my_bool_col: 

    expect:
      rows:
        - my_integer_col: 
          my_bool_col:

{% endset %}

{{ assert_equal (actual_model_yaml | trim, expected_model_yaml | trim) }}
