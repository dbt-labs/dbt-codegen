{% macro get_existing_source_schemas(
    source_names=None,
    table_names=None,
    case_sensitive_cols=False,
    include_data_types=True,
    package_name=None
) %}
    {{ return(adapter.dispatch('get_existing_source_schemas', 'codegen')(
        source_names,
        table_names,
        case_sensitive_cols,
        include_data_types,
        package_name
    )) }}
{% endmacro %}

{% macro default__get_existing_source_schemas(
    source_names,
    table_names,
    case_sensitive_cols,
    include_data_types,
    package_name
) %}

{% if execute %}

    {% if source_names is string %}
        {% set source_names = [source_names] %}
    {% endif %}

    {% if table_names is string %}
        {% set table_names = [table_names] %}
    {% endif %}

    {% set target_package = project_name if package_name is none else package_name %}
    {% set sources_output = [] %}

    {% for source_node in graph.sources.values() | sort(attribute='unique_id') %}
        {% set matches_package = (target_package == '*' or source_node.package_name == target_package) %}
        {% set matches_source = (source_names is none or source_node.source_name in source_names) %}
        {% set matches_table = (table_names is none or source_node.name in table_names) %}

        {% if matches_package and matches_source and matches_table %}
            {% set quote_policy = {} %}
            {% if source_node.quoting is defined and source_node.quoting is mapping %}
                {% for part in ['database', 'schema', 'identifier'] %}
                    {% if source_node.quoting.get(part) is not none %}
                        {% do quote_policy.update({part: source_node.quoting.get(part)}) %}
                    {% endif %}
                {% endfor %}
            {% endif %}

            {% if quote_policy | length > 0 %}
                {% set table_relation = api.Relation.create(
                    database=source_node.database,
                    schema=source_node.schema,
                    identifier=source_node.identifier,
                    quote_policy=quote_policy
                ) %}
            {% else %}
                {% set table_relation = api.Relation.create(
                    database=source_node.database,
                    schema=source_node.schema,
                    identifier=source_node.identifier
                ) %}
            {% endif %}

            {% set columns = adapter.get_columns_in_relation(table_relation) %}
            {% set columns_output = [] %}
            {% for column in columns %}
                {% set col_entry = {
                    'name': (column.name if case_sensitive_cols else column.name | lower)
                } %}
                {% if include_data_types %}
                    {% do col_entry.update({'data_type': codegen.data_type_format_source(column)}) %}
                {% endif %}
                {% do columns_output.append(col_entry) %}
            {% endfor %}

            {% do sources_output.append({
                'unique_id': source_node.unique_id,
                'package_name': source_node.package_name,
                'original_file_path': source_node.original_file_path,
                'source_name': source_node.source_name,
                'name': source_node.name,
                'database': source_node.database,
                'schema': source_node.schema,
                'identifier': source_node.identifier,
                'relation_found': (columns | length > 0),
                'columns': columns_output
            }) %}
        {% endif %}
    {% endfor %}

    {% set payload = {
        'schema_version': 1,
        'sources': sources_output
    } %}

    {% set output_json = tojson(payload, sort_keys=True) %}
    {{ print(output_json) }}
    {% do return(output_json) %}

{% endif %}

{% endmacro %}
