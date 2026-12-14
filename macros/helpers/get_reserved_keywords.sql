{% macro get_reserved_keywords() %}
  {{ return(adapter.dispatch('get_reserved_keywords', 'codegen')()) }}
{% endmacro %}

{#-
    One list for every warehouse: the reserved words of all four pages below, combined.
    A word only some warehouses reserve is quoted on all of them, which is still valid SQL.
    Entries are uppercase because callers compare them with `column | upper`.

    https://docs.snowflake.com/en/sql-reference/reserved-keywords
    https://www.postgresql.org/docs/current/sql-keywords-appendix.html
    https://cloud.google.com/bigquery/docs/reference/standard-sql/lexical#reserved_keywords
    https://docs.aws.amazon.com/redshift/latest/dg/r_pg_keywords.html
-#}
{% macro default__get_reserved_keywords() %}
  {{ return([
    'ACCOUNT', 'AES128', 'AES256', 'ALL', 'ALLOWOVERWRITE', 'ALTER', 'ANALYSE', 'ANALYZE',
    'AND', 'ANY', 'ARRAY', 'AS', 'ASC', 'ASSERT_ROWS_MODIFIED', 'ASYMMETRIC', 'AT',
    'AUTHORIZATION', 'AZ64', 'BACKUP', 'BETWEEN', 'BINARY', 'BLANKSASNULL', 'BOTH', 'BY',
    'BYTEDICT', 'BZIP2', 'CASE', 'CAST', 'CHECK', 'COLLATE', 'COLLATION', 'COLUMN',
    'CONCURRENTLY', 'CONNECT', 'CONNECTION', 'CONSTRAINT', 'CONTAINS', 'CREATE',
    'CREDENTIALS', 'CROSS', 'CUBE', 'CURRENT', 'CURRENT_CATALOG', 'CURRENT_DATE',
    'CURRENT_ROLE', 'CURRENT_SCHEMA', 'CURRENT_TIME', 'CURRENT_TIMESTAMP', 'CURRENT_USER',
    'CURRENT_USER_ID', 'DATABASE', 'DEFAULT', 'DEFERRABLE', 'DEFINE', 'DEFLATE', 'DEFRAG',
    'DELETE', 'DELTA', 'DELTA32K', 'DESC', 'DISABLE', 'DISTINCT', 'DO', 'DROP', 'ELSE',
    'EMPTYASNULL', 'ENABLE', 'ENCODE', 'ENCRYPT', 'ENCRYPTION', 'END', 'ENUM', 'ESCAPE',
    'EXCEPT', 'EXCLUDE', 'EXISTS', 'EXPLICIT', 'EXTRACT', 'FALSE', 'FETCH', 'FOLLOWING',
    'FOR', 'FOREIGN', 'FREEZE', 'FROM', 'FULL', 'GLOBALDICT256', 'GLOBALDICT64K', 'GRANT',
    'GRAPH_TABLE', 'GROUP', 'GROUPING', 'GROUPS', 'GSCLUSTER', 'GZIP', 'HASH', 'HAVING',
    'IDENTITY', 'IF', 'IGNORE', 'ILIKE', 'IN', 'INCREMENT', 'INITIALLY', 'INNER', 'INSERT',
    'INTERSECT', 'INTERVAL', 'INTO', 'IS', 'ISNULL', 'ISSUE', 'JOIN', 'LATERAL', 'LEADING',
    'LEFT', 'LIKE', 'LIMIT', 'LOCALTIME', 'LOCALTIMESTAMP', 'LOOKUP', 'LUN', 'LUNS', 'LZO',
    'LZOP', 'MERGE', 'MINUS', 'MOSTLY16', 'MOSTLY32', 'MOSTLY8', 'NATURAL', 'NEW', 'NO',
    'NOT', 'NOTNULL', 'NULL', 'NULLS', 'OF', 'OFF', 'OFFLINE', 'OFFSET', 'OID', 'OLD', 'ON',
    'ONLY', 'OPEN', 'OR', 'ORDER', 'ORGANIZATION', 'OUTER', 'OVER', 'OVERLAPS', 'PARALLEL',
    'PARTITION', 'PERCENT', 'PERMISSIONS', 'PIVOT', 'PLACING', 'PRECEDING', 'PRIMARY',
    'PROTO', 'QUALIFY', 'RANGE', 'RAW', 'READRATIO', 'RECOVER', 'RECURSIVE', 'REFERENCES',
    'REGEXP', 'REJECTLOG', 'RESORT', 'RESPECT', 'RESTORE', 'RETURNING', 'REVOKE', 'RIGHT',
    'RLIKE', 'ROLLUP', 'ROW', 'ROWS', 'SAMPLE', 'SCHEMA', 'SELECT', 'SESSION_USER', 'SET',
    'SIMILAR', 'SNAPSHOT', 'SOME', 'START', 'STRUCT', 'SYMMETRIC', 'SYSDATE', 'SYSTEM',
    'SYSTEM_USER', 'TABLE', 'TABLESAMPLE', 'TAG', 'TDES', 'TEXT255', 'TEXT32K', 'THEN',
    'TIMESTAMP', 'TO', 'TOP', 'TRAILING', 'TREAT', 'TRIGGER', 'TRUE', 'TRUNCATECOLUMNS',
    'TRY_CAST', 'UNBOUNDED', 'UNION', 'UNIQUE', 'UNNEST', 'UNPIVOT', 'UPDATE', 'USER',
    'USING', 'VALUES', 'VARIADIC', 'VERBOSE', 'VIEW', 'WALLET', 'WHEN', 'WHENEVER', 'WHERE',
    'WINDOW', 'WITH', 'WITHIN', 'WITHOUT'
  ]) }}
{% endmacro %}
