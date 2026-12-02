import pytest
from weaviate.rbac.models import Permissions, RoleScope

from weaviate_cli.rbac_permissions import parse_permission

VALID = {
    "read_collections:Movies": lambda: Permissions.collections(
        collection="Movies", read_config=True
    ),
    "create_collections:Movies,Books,Films": lambda: Permissions.collections(
        collection=["Movies", "Books", "Films"], create_collection=True
    ),
    "crud_collections:Movies": lambda: Permissions.collections(
        collection="Movies",
        create_collection=True,
        read_config=True,
        update_config=True,
        delete_collection=True,
    ),
    "create_tenants:Movies": lambda: Permissions.tenants(
        collection="Movies", create=True
    ),
    "read_tenants:Movies": lambda: Permissions.tenants(collection="Movies", read=True),
    "crud_tenants:Movies,Books,Films*": lambda: Permissions.tenants(
        collection=["Movies", "Books", "Films*"],
        create=True,
        read=True,
        update=True,
        delete=True,
    ),
    "read_tenants:Books:MyTenant*,YourTenant*": lambda: Permissions.tenants(
        collection="Books", tenant=["MyTenant*", "YourTenant*"], read=True
    ),
    "crd_tenants:Books,Movies:MyTenant*,YourTenant*": lambda: Permissions.tenants(
        collection=["Books", "Movies"],
        tenant=["MyTenant*", "YourTenant*"],
        create=True,
        read=True,
        delete=True,
    ),
    "read_data:Movies": lambda: Permissions.data(collection="Movies", read=True),
    "create_data:Movies,Books,Films": lambda: Permissions.data(
        collection=["Movies", "Books", "Films"], create=True
    ),
    "crud_data:Movies": lambda: Permissions.data(
        collection="Movies", create=True, read=True, update=True, delete=True
    ),
    "read_data:Movies:tenant-a": lambda: Permissions.data(
        collection="Movies", tenant="tenant-a", read=True
    ),
    "crud_data:Movies,Books:tenant-a,tenant-b": lambda: Permissions.data(
        collection=["Movies", "Books"],
        tenant=["tenant-a", "tenant-b"],
        create=True,
        read=True,
        update=True,
        delete=True,
    ),
    "read_roles:custom": lambda: Permissions.roles(role="custom", read=True),
    "read_roles:custom,viewer": lambda: Permissions.roles(
        role=["custom", "viewer"], read=True
    ),
    "read_roles:custom,editor,viewer": lambda: Permissions.roles(
        role=["custom", "editor", "viewer"], read=True
    ),
    "read_roles:custom:all": lambda: Permissions.roles(
        role="custom", read=True, scope=RoleScope.ALL
    ),
    "update_roles:custom": lambda: Permissions.roles(role="custom", update=True),
    "update_roles:*:match": lambda: Permissions.roles(
        role="*", update=True, scope=RoleScope.MATCH
    ),
    "delete_roles:CustomMovies:all": lambda: Permissions.roles(
        role="CustomMovies", delete=True, scope=RoleScope.ALL
    ),
    "create_roles:admin1,admin2,admin3:match": lambda: Permissions.roles(
        role=["admin1", "admin2", "admin3"], create=True, scope=RoleScope.MATCH
    ),
    "rucd_roles:CustomMovies:all": lambda: Permissions.roles(
        role="CustomMovies",
        create=True,
        read=True,
        update=True,
        delete=True,
        scope=RoleScope.ALL,
    ),
    "cr_roles:admin,admin1,admin2": lambda: Permissions.roles(
        role=["admin", "admin1", "admin2"],
        create=True,
        read=True,
        update=False,
        delete=False,
    ),
    "create_users:admin": lambda: Permissions.users(user="admin", create=True),
    "crud_users:admin": lambda: Permissions.users(
        user="admin", create=True, read=True, update=True, delete=True
    ),
    "assign_and_revoke_users:admin": lambda: Permissions.users(
        user="admin", assign_and_revoke=True
    ),
    "cr_users:admin1,admin2,viewer1": lambda: Permissions.users(
        user=["admin1", "admin2", "viewer1"],
        create=True,
        read=True,
        update=False,
        delete=False,
    ),
    "assign_and_revoke_users:admin,admin1,admin2": lambda: Permissions.users(
        user=["admin", "admin1", "admin2"], assign_and_revoke=True
    ),
    "assign_and_revoke_users": lambda: Permissions.users(
        user="*", assign_and_revoke=True
    ),
    "read_users:admin": lambda: Permissions.users(user="admin", read=True),
    "read_users:admin,admin1,admin2": lambda: Permissions.users(
        user=["admin", "admin1", "admin2"], read=True
    ),
    "read_users": lambda: Permissions.users(user="*", read=True),
    "manage_backups:Movies": lambda: Permissions.backup(
        collection="Movies", manage=True
    ),
    "manage_backups:Movies,Books,Films": lambda: Permissions.backup(
        collection=["Movies", "Books", "Films"], manage=True
    ),
    "read_backups": lambda: Permissions.backup(collection="*", read=True),
    "read_backups:Movies,Books": lambda: Permissions.backup(
        collection=["Movies", "Books"], read=True
    ),
    "read_mcp": lambda: Permissions.mcp(read=True),
    "create_mcp": lambda: Permissions.mcp(create=True),
    "update_mcp": lambda: Permissions.mcp(update=True),
    "cru_mcp": lambda: Permissions.mcp(create=True, read=True, update=True),
    "cr_mcp": lambda: Permissions.mcp(create=True, read=True),
    "read_replicate": lambda: Permissions.replicate(
        collection="*", shard="*", read=True
    ),
    "crud_replicate:Articles": lambda: Permissions.replicate(
        collection="Articles",
        shard="*",
        create=True,
        read=True,
        update=True,
        delete=True,
    ),
    "cr_replicate:Articles,Books:shard-1,shard-2": lambda: Permissions.replicate(
        collection=["Articles", "Books"],
        shard=["shard-1", "shard-2"],
        create=True,
        read=True,
    ),
    "read_groups": lambda: Permissions.Groups.oidc(group="*", read=True),
    "read_groups:eng,ops": lambda: Permissions.Groups.oidc(
        group=["eng", "ops"], read=True
    ),
    "read_groups:eng:oidc": lambda: Permissions.Groups.oidc(group="eng", read=True),
    "assign_and_revoke_groups:eng": lambda: Permissions.Groups.oidc(
        group="eng", assign_and_revoke=True
    ),
    "read_nodes:minimal:*": lambda: Permissions.Nodes.minimal(read=True),
    "read_nodes:verbose:Movies": lambda: Permissions.Nodes.verbose(
        collection="Movies", read=True
    ),
    "read_nodes:verbose:Movies,Books,Films": lambda: Permissions.Nodes.verbose(
        collection=["Movies", "Books", "Films"], read=True
    ),
    "crud_aliases:Movies": lambda: Permissions.alias(
        alias="*", collection="Movies", create=True, read=True, update=True, delete=True
    ),
    "cud_aliases:Movies": lambda: Permissions.alias(
        alias="*", collection="Movies", create=True, update=True, delete=True
    ),
    "rd_aliases:Movies*": lambda: Permissions.alias(
        alias="*", collection="Movies*", read=True, delete=True
    ),
    "cr_aliases:Movies,Books,Films*": lambda: Permissions.alias(
        alias="*",
        collection=["Movies", "Books", "Films*"],
        create=True,
        read=True,
        update=False,
        delete=False,
    ),
    "cr_aliases": lambda: Permissions.alias(
        alias="*", collection="*", create=True, read=True, update=False, delete=False
    ),
    "create_aliases:Movies,Books:Alias*": lambda: Permissions.alias(
        alias="Alias*", collection=["Movies", "Books"], create=True
    ),
    "cru_aliases:*:Alias*,MyAlias*,Forget": lambda: Permissions.alias(
        alias=["Alias*", "MyAlias*", "Forget"],
        collection="*",
        create=True,
        read=True,
        update=True,
    ),
    "create_aliases:Banks": lambda: Permissions.alias(
        alias="*", collection="Banks", create=True
    ),
    "read_cluster": lambda: Permissions.cluster(read=True),
}


@pytest.mark.parametrize("expr,expected", VALID.items(), ids=list(VALID))
def test_parse_permission_valid(expr, expected):
    assert parse_permission(expr) == expected()


INVALID = {
    "read_data:Books,": "empty items",
    "_collections": "Invalid crud combination",
    "read_roles:custom:bogus": "Invalid role scope",
    "read_cluster:extra": "does not accept a target",
    "read_nodes:minimal:Movies": "cluster-wide",
    "invalid_action:Movies": "Invalid permission action: invalid_action",
    "xyz_collections:Movies": "Invalid crud combination: xyz",
    "read_nodes:invalid:Movies": "Input should be 'minimal' or 'verbose'",
    "read_nodes:Movies": "Input should be 'minimal' or 'verbose'",
    "read_nodes:minimal:Movies:custom": "Invalid permission format",
    "create_cluster": "Invalid permission action: create_cluster",
    "delete_backups": "Invalid permission action: delete_backups",
    "update_nodes": "Invalid permission action: update_nodes",
    "read_mcp:Articles": "MCP permissions do not accept a target",
    "crud_mcp": "Invalid MCP permission action: crud_mcp",
    "delete_mcp": "Invalid MCP permission action: delete_mcp",
    "read_groups:eng:ldap": "Unsupported group type 'ldap'",
}


@pytest.mark.parametrize("expr,match", INVALID.items(), ids=list(INVALID))
def test_parse_permission_invalid(expr, match):
    with pytest.raises(ValueError, match=match):
        parse_permission(expr)
