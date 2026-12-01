"""Pure collection schema template, parser, and validator for Weaviate /v1/schema JSON.

This module performs zero I/O and never constructs a Weaviate client. Canonical enum
values are borrowed directly from ``weaviate.classes.config`` so validation stays
aligned with the installed client version.
"""

from .common import VALID_DATA_TYPES as VALID_DATA_TYPES
from .common import VALID_DELETION_STRATEGIES as VALID_DELETION_STRATEGIES
from .common import VALID_DISTANCE_METRICS as VALID_DISTANCE_METRICS
from .common import VALID_FILTER_STRATEGIES as VALID_FILTER_STRATEGIES
from .common import VALID_PQ_ENCODER_DISTRIBUTIONS as VALID_PQ_ENCODER_DISTRIBUTIONS
from .common import VALID_PQ_ENCODER_TYPES as VALID_PQ_ENCODER_TYPES
from .common import VALID_STOPWORDS_PRESETS as VALID_STOPWORDS_PRESETS
from .common import VALID_TOKENIZATIONS as VALID_TOKENIZATIONS
from .common import (
    VALID_UPDATABLE_VECTOR_INDEX_TYPES as VALID_UPDATABLE_VECTOR_INDEX_TYPES,
)
from .common import VALID_VECTOR_INDEX_TYPES as VALID_VECTOR_INDEX_TYPES
from .common import check_not_cli_envelope as check_not_cli_envelope
from .common import parse_json_object as parse_json_object
from .common import validate_enabled_modules as validate_enabled_modules
from .patch import KNOWN_UPDATE_TOP_LEVEL_KEYS as KNOWN_UPDATE_TOP_LEVEL_KEYS
from .patch import referenced_update_modules as referenced_update_modules
from .patch import resolve_vector_index_type as resolve_vector_index_type
from .patch import validate_collection_update_spec as validate_collection_update_spec
from .patch import (
    validate_vector_index_update_fields as validate_vector_index_update_fields,
)
from .property_vector import VECTOR_MODULE_HINT as VECTOR_MODULE_HINT
from .property_vector import (
    is_cross_reference_data_type as is_cross_reference_data_type,
)
from .property_vector import validate_property_spec as validate_property_spec
from .property_vector import validate_vector_add_spec as validate_vector_add_spec
from .schema import COLLECTION_TEMPLATE as COLLECTION_TEMPLATE
from .schema import KNOWN_TOP_LEVEL_KEYS as KNOWN_TOP_LEVEL_KEYS
from .schema import SCHEMA_MODULE_HINT as SCHEMA_MODULE_HINT
from .schema import extract_referenced_modules as extract_referenced_modules
from .schema import get_collection_template as get_collection_template
from .schema import parse_collection_json as parse_collection_json
from .schema import validate_collection_spec as validate_collection_spec
