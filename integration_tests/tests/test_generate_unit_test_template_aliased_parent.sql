{% set actual_model_yaml = codegen.generate_unit_test_template(
    model_name='child_of_aliased_parent',
  )
%}

-- depends_on: {{ ref('aliased_parent') }}
-- depends_on: {{ ref('child_of_aliased_parent') }}

{% set expected_model_yaml %}
unit_tests:
  - name: unit_test_child_of_aliased_parent
    model: child_of_aliased_parent

    given:
      - input: ref("aliased_parent")
        rows:
          - col_a: 
            col_b: 

    expect:
      rows:
        - col_a: 
          col_b:

{% endset %}

{{ assert_equal (actual_model_yaml | trim, expected_model_yaml | trim) }}
