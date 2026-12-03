"""Parse collection command inputs without consulting a server schema."""

from .common import parse_json_object as parse_json_object
from .schema import get_collection_template as get_collection_template
from .schema import parse_collection_json as parse_collection_json
from .schema import require_name as require_name
