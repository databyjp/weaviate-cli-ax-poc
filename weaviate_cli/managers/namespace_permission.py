"""SDK permission adapter for the server's GA namespace action."""

from enum import Enum
from typing import cast

from weaviate.rbac.models import WeaviatePermission, _Permission


class NamespaceAction(str, Enum):
    MANAGE = "manage_namespaces"


class NamespacePermission(_Permission[NamespaceAction]):
    """Serialize one explicit namespace selector in the SDK's ordinary permission batch."""

    namespace: str

    def _to_weaviate(self) -> list[WeaviatePermission]:
        # SDK 4.25 lacks the namespaces field in both its model and its TypedDict.
        return [
            cast(
                WeaviatePermission,
                {
                    "action": NamespaceAction.MANAGE.value,
                    "namespaces": {"namespace": self.namespace},
                },
            )
        ]
