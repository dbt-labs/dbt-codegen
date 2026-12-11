{%- macro boolean_type_value() -%}
{%- if target.type == "bigquery" -%}
bool
{%- else -%}
boolean
{%- endif -%}
{%- endmacro -%}
