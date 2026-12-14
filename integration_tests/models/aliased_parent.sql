{{ config(alias='aliased_parent_relation') }}

select
    *
from {{ ref('data__a_relation') }}
