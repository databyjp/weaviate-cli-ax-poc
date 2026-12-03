import pytest

from weaviate_cli.errors import CLIError
from weaviate_cli.specs.collection import parse_collection_json


@pytest.mark.parametrize(
    "raw,code",
    [
        ("{", "INVALID_JSON"),
        ('{"class":"Books","x":NaN}', "INVALID_JSON"),
        ("[]", "INVALID_COLLECTION_SPEC"),
    ],
)
def test_collection_definition_requires_json_object(raw, code):
    with pytest.raises(CLIError) as exc:
        parse_collection_json(raw)
    assert exc.value.code == code
