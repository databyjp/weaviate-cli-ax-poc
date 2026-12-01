import pytest
from weaviate.rbac.models import Permissions, RoleScope

from weaviate_cli.rbac_permissions import parse_permission

VALID = {
    "read_collections:Movies": Permissions.collections(
        collection="Movies", read_config=True
    ),
    "create_collections:Movies,Books,Films": Permissions.collections(
        collection=["Movies", "Books", "Films"], create_collection=True
    ),
    "crud_collections:Movies": Permissions.collections(
        collection="Movies",
        create_collection=True,
        read_config=True,
        update_config=True,
        delete_collection=True,
    ),
    "create_tenants:Movies": Permissions.tenants(collection="Movies", create=True),
    "read_tenants:Movies": Permissions.tenants(collection="Movies", read=True),
    "crud_tenants:Movies,Books,Films*": Permissions.tenants(
        collection=["Movies", "Books", "Films*"],
        create=True,
        read=True,
        update=True,
        delete=True,
    ),
    "read_tenants:Books:MyTenant*,YourTenant*": Permissions.tenants(
        collection="Books", tenant=["MyTenant*", "YourTenant*"], read=True
    ),
    "crd_tenants:Books,Movies:MyTenant*,YourTenant*": Permissions.tenants(
        collection=["Books", "Movies"],
        tenant=["MyTenant*", "YourTenant*"],
        create=True,
        read=True,
        delete=True,
    ),
    "read_data:Movies": Permissions.data(collection="Movies", read=True),
    "create_data:Movies,Books,Films": Permissions.data(
        collection=["Movies", "Books", "Films"], create=True
    ),
    "crud_data:Movies": Permissions.data(
        collection="Movies", create=True, read=True, update=True, delete=True
    ),
    "read_data:Movies:tenant-a": Permissions.data(
        collection="Movies", tenant="tenant-a", read=True
    ),
    "crud_data:Movies,Books:tenant-a,tenant-b": Permissions.data(
        collection=["Movies", "Books"],
        tenant=["tenant-a", "tenant-b"],
        create=True,
        read=True,
        update=True,
        delete=True,
    ),
    "read_roles:custom": Permissions.roles(role="custom", read=True),
    "read_roles:custom,viewer": Permissions.roles(role=["custom", "viewer"], read=True),
    "read_roles:custom,editor,viewer": Permissions.roles(
        role=["custom", "editor", "viewer"], read=True
    ),
    "read_roles:custom:all": Permissions.roles(
        role="custom", read=True, scope=RoleScope.ALL
    ),
    "update_roles:custom": Permissions.roles(role="custom", update=True),
    "update_roles:*:match": Permissions.roles(
        role="*", update=True, scope=RoleScope.MATCH
    ),
    "delete_roles:CustomMovies:all": Permissions.roles(
        role="CustomMovies", delete=True, scope=RoleScope.ALL
    ),
    "create_roles:admin1,admin2,admin3:match": Permissions.roles(
        role=["admin1", "admin2", "admin3"], create=True, scope=RoleScope.MATCH
    ),
    "rucd_roles:CustomMovies:all": Permissions.roles(
        role="CustomMovies",
        create=True,
        read=True,
        update=True,
        delete=True,
        scope=RoleScope.ALL,
    ),
    "cr_roles:admin,admin1,admin2": Permissions.roles(
        role=["admin", "admin1", "admin2"],
        create=True,
        read=True,
        update=False,
        delete=False,
    ),
    "create_users:admin": Permissions.users(user="admin", create=True),
    "crud_users:admin": Permissions.users(
        user="admin", create=True, read=True, update=True, delete=True
    ),
    "assign_and_revoke_users:admin": Permissions.users(
        user="admin", assign_and_revoke=True
    ),
    "cr_users:admin1,admin2,viewer1": Permissions.users(
        user=["admin1", "admin2", "viewer1"],
        create=True,
        read=True,
        update=False,
        delete=False,
    ),
    "assign_and_revoke_users:admin,admin1,admin2": Permissions.users(
        user=["admin", "admin1", "admin2"], assign_and_revoke=True
    ),
    "assign_and_revoke_users": Permissions.users(user="*", assign_and_revoke=True),
    "read_users:admin": Permissions.users(user="admin", read=True),
    "read_users:admin,admin1,admin2": Permissions.users(
        user=["admin", "admin1", "admin2"], read=True
    ),
    "read_users": Permissions.users(user="*", read=True),
    "manage_backups:Movies": Permissions.backup(collection="Movies", manage=True),
    "manage_backups:Movies,Books,Films": Permissions.backup(
        collection=["Movies", "Books", "Films"], manage=True
    ),
    "read_backups": Permissions.backup(collection="*", read=True),
    "read_backups:Movies,Books": Permissions.backup(
        collection=["Movies", "Books"], read=True
    ),
    "read_mcp": Permissions.mcp(read=True),
    "create_mcp": Permissions.mcp(create=True),
    "update_mcp": Permissions.mcp(update=True),
    "cru_mcp": Permissions.mcp(create=True, read=True, update=True),
    "cr_mcp": Permissions.mcp(create=True, read=True),
    "read_replicate": Permissions.replicate(collection="*", shard="*", read=True),
    "crud_replicate:Articles": Permissions.replicate(
        collection="Articles",
        shard="*",
        create=True,
        read=True,
        update=True,
        delete=True,
    ),
    "cr_replicate:Articles,Books:shard-1,shard-2": Permissions.replicate(
        collection=["Articles", "Books"],
        shard=["shard-1", "shard-2"],
        create=True,
        read=True,
    ),
    "read_groups": Permissions.Groups.oidc(group="*", read=True),
    "read_groups:eng,ops": Permissions.Groups.oidc(group=["eng", "ops"], read=True),
    "read_groups:eng:oidc": Permissions.Groups.oidc(group="eng", read=True),
    "assign_and_revoke_groups:eng": Permissions.Groups.oidc(
        group="eng", assign_and_revoke=True
    ),
    "read_nodes:minimal:*": Permissions.Nodes.minimal(read=True),
    "read_nodes:verbose:Movies": Permissions.Nodes.verbose(
        collection="Movies", read=True
    ),
    "read_nodes:verbose:Movies,Books,Films": Permissions.Nodes.verbose(
        collection=["Movies", "Books", "Films"], read=True
    ),
    "crud_aliases:Movies": Permissions.alias(
        alias="*", collection="Movies", create=True, read=True, update=True, delete=True
    ),
    "cud_aliases:Movies": Permissions.alias(
        alias="*", collection="Movies", create=True, update=True, delete=True
    ),
    "rd_aliases:Movies*": Permissions.alias(
        alias="*", collection="Movies*", read=True, delete=True
    ),
    "cr_aliases:Movies,Books,Films*": Permissions.alias(
        alias="*",
        collection=["Movies", "Books", "Films*"],
        create=True,
        read=True,
        update=False,
        delete=False,
    ),
    "cr_aliases": Permissions.alias(
        alias="*", collection="*", create=True, read=True, update=False, delete=False
    ),
    "create_aliases:Movies,Books:Alias*": Permissions.alias(
        alias="Alias*", collection=["Movies", "Books"], create=True
    ),
    "cru_aliases:*:Alias*,MyAlias*,Forget": Permissions.alias(
        alias=["Alias*", "MyAlias*", "Forget"],
        collection="*",
        create=True,
        read=True,
        update=True,
    ),
    "create_aliases:Banks": Permissions.alias(
        alias="*", collection="Banks", create=True
    ),
    "read_cluster": Permissions.cluster(read=True),
}


@pytest.mark.parametrize("expr,expected", VALID.items(), ids=list(VALID))
def test_parse_permission_valid(expr, expected):
    assert parse_permission(expr) == expected


INVALID = {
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


def test_minimal_node_permission_is_silent(capsys):
    assert parse_permission("read_nodes:minimal") == Permissions.Nodes.minimal(
        read=True
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
