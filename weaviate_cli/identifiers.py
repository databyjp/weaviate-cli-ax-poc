"""Click argument types for literal Weaviate resource identifiers."""

import re

import click


def nonblank_selector(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """Preserve an omitted filter but reject an explicitly blank one."""
    if value is not None and not value.strip():
        raise click.BadParameter("The filter must name a resource.")
    return value


def resource_names(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> list[str] | None:
    """Parse a comma-separated option without turning an explicit empty selector into no filter."""
    if value is None:
        return None
    names = [name.strip() for name in value.split(",")]
    if not all(names):
        raise click.BadParameter("Each list item must name a resource.")
    return names


def unqualified_collections(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> list[str] | None:
    """Reject qualified backup/export selectors before the SDK capitalizes their namespace."""
    names = resource_names(ctx, param, value)
    if names and any(":" in name for name in names):
        raise click.BadParameter(
            "Namespace-qualified collection filters are unsupported because the SDK rewrites the namespace."
        )
    return names


class Identifier(click.ParamType[str, str]):
    """Validate the entire argument before client acquisition; never rewrite its value."""

    def __init__(self, name: str, pattern: str):
        self.name = name
        self._pattern = re.compile(pattern)

    def convert(self, value, param, ctx):
        if not self._pattern.fullmatch(value):
            self.fail(
                f"Expected a literal {self.name} matching {self._pattern.pattern}.",
                param,
                ctx,
            )
        return value


# Collection mutations in the SDK capitalize the first character of the whole
# string. Do not forward namespace-qualified names through that interface.
COLLECTION = Identifier("collection name", r"[A-Z][_0-9A-Za-z]{0,254}")
_QUALIFIED_NAME = r"(?:[a-z0-9][a-z0-9-]{1,34}[a-z0-9]:)?[A-Za-z][_0-9A-Za-z]{0,254}"
QUALIFIED_COLLECTION = Identifier("collection name", _QUALIFIED_NAME)
ALIAS = Identifier("alias name", _QUALIFIED_NAME)
PROPERTY = Identifier("property name", r"[_A-Za-z][_0-9A-Za-z]{0,230}")
VECTOR = Identifier("vector name", r"[_A-Za-z][_0-9A-Za-z]{0,229}")
BACKUP_OR_EXPORT_ID = Identifier("job ID", r"[a-z0-9_-]+")
TENANT = Identifier("tenant name", r"[A-Za-z0-9_-]{1,64}")
ROLE = Identifier("role name", r"[A-Za-z][-_0-9A-Za-z]{0,63}")
DB_USER = Identifier("DB username", r"[A-Za-z][-_0-9A-Za-z@.]{0,127}")
