select
    *
from {{ ref('aliased_parent') }}
