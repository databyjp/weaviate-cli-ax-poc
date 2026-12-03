"""Send native permission documents over the SDK's authenticated REST connection."""

from typing import Any, Literal
from urllib.parse import quote

from weaviate import WeaviateClient
from weaviate.connect import executor
from weaviate.connect.v4 import _ExpectedStatusCodes


def create_role(client: WeaviateClient, definition: dict[str, Any]) -> None:
    """Submit one complete role definition without SDK permission-model translation."""
    executor.result(
        client._connection.post(
            path="/authz/roles",
            weaviate_object=definition,
            status_codes=_ExpectedStatusCodes(ok_in=201, error="Create role"),
        )
    )


def change_permissions(
    client: WeaviateClient,
    role_name: str,
    permissions: list[dict[str, Any]],
    *,
    operation: Literal["add", "remove"],
) -> None:
    """Submit the entire permission list in one role mutation request."""
    executor.result(
        client._connection.post(
            path=f"/authz/roles/{quote(role_name, safe='')}/{operation}-permissions",
            weaviate_object={"permissions": permissions},
            status_codes=_ExpectedStatusCodes(
                ok_in=200, error=f"{operation.title()} permissions"
            ),
        )
    )


def has_permissions(
    client: WeaviateClient, role_name: str, permissions: list[dict[str, Any]]
) -> bool:
    """Check each permission using the single-permission endpoint, stopping on a miss."""
    path = f"/authz/roles/{quote(role_name, safe='')}/has-permission"
    for permission in permissions:
        response = executor.result(
            client._connection.post(
                path=path,
                weaviate_object=permission,
                status_codes=_ExpectedStatusCodes(
                    ok_in=[200, 404], error="Check permission"
                ),
            )
        )
        if response.status_code != 200 or response.json() is not True:
            return False
    return True
