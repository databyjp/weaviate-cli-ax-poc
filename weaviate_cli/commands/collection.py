"""Click commands for the 'collection' resource group."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click

from weaviate_cli.completion.complete import collection_name_complete
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.formatting import render_table
from weaviate_cli.identifiers import (
    COLLECTION,
    PROPERTY,
    QUALIFIED_COLLECTION,
    TENANT,
    VECTOR,
)
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    dry_run_option,
    validate_option,
    yes_option,
)
from weaviate_cli.sdk_warnings import prepare_sdk


def _resolve_spec_input(
    from_file: str | None,
    from_json: str | None,
    *,
    conflicting_flags: bool = False,
    conflict_message: str = "",
    conflict_hint: str | None = None,
    source_hint: str | None = None,
) -> bool:
    """Select JSON input or flag mode before reading a file or opening a client."""
    if from_file is not None and from_json is not None:
        raise CLIError(
            "CONFLICTING_OPTIONS",
            "Cannot specify both --from-file and --from-json.",
            exit_code=ExitCode.USAGE,
            hint=source_hint,
        )
    using_json = from_file is not None or from_json is not None
    if using_json and conflicting_flags:
        raise CLIError(
            "CONFLICTING_OPTIONS",
            conflict_message,
            exit_code=ExitCode.USAGE,
            hint=conflict_hint,
        )
    return using_json


def _read_schema_input(
    from_file: str | None,
    from_json: str | None,
    *,
    label: str = "Schema",
) -> tuple[str, str]:
    if from_file is not None:
        if from_file == "-":
            return sys.stdin.read(), "stdin"
        path = Path(from_file)
        if not path.is_file():
            raise CLIError(
                code="FILE_NOT_FOUND",
                message=f"{label} file '{from_file}' does not exist or is not a file.",
                exit_code=ExitCode.USAGE,
                hint="Provide an existing JSON file path, or pass '-' to read from stdin.",
            )
        return path.read_text(encoding="utf-8"), str(path)
    assert from_json is not None
    return from_json, "--from-json"


def _render_collections_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        click.echo("No collections visible to this identity.")
        return

    table_rows = []
    headers = [
        "Collection",
        "Multitenancy",
        "Repl. Factor",
        "Vector Index",
        "Named Vectors",
        "Vectorizer",
    ]
    for row in rows:
        table_rows.append(
            [
                row["name"],
                "True" if row["multitenancy"] else "False",
                row["replication_factor"],
                row["vector_index"],
                "True" if row["named_vectors"] else "False",
                row["vectorizer"],
            ]
        )
    render_table(headers, table_rows, align="l")
    click.echo(f"Visible collections: {len(rows)}")


@click.group("collection", cls=AXGroup)
def collection_group() -> None:
    """Manage Weaviate collections (DDL and operational configuration)."""


@collection_group.command(
    "create",
    requires_sdk=False,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  # Print a valid starter /v1/schema JSON template (no cluster needed)\n"
        "  weaviatectl collection create --template > schema.json\n"
        "\n\b\n"
        "  # Validate a schema file locally without creating it\n"
        "  weaviatectl collection create --from-file schema.json --validate\n"
        "\n\b\n"
        "  # Create a collection from a JSON file (or '-' for stdin)\n"
        "  weaviatectl collection create --from-file schema.json\n"
        "\n\b\n"
        '  weaviatectl collection create --from-json \'{"class": "Articles", "vectorConfig": {"default": {"vectorizer": {"none": {}}}}}\'\n'
        "\nSee 'weaviatectl guide collection' for a named transformer vector in REST JSON and Python."
    ),
)
@click.option(
    "--from-file",
    type=str,
    default=None,
    metavar="PATH|-",
    help="Path to a Weaviate /v1/schema JSON file, or '-' to read from stdin.",
)
@click.option(
    "--from-json",
    type=str,
    default=None,
    metavar="JSON",
    help="Inline Weaviate /v1/schema JSON string.",
)
@click.option(
    "--template",
    is_flag=True,
    default=False,
    help="Print a valid starter /v1/schema JSON template to stdout and exit.",
)
@validate_option
@dry_run_option
@click.option(
    "--if-not-exists",
    is_flag=True,
    default=False,
    help="Skip an existing collection. An alias does not count as the collection.",
)
def create_collection_cli(
    app: CommandContext,
    from_file: str | None,
    from_json: str | None,
    template: bool,
    dry_run: bool,
    validate: bool,
    if_not_exists: bool,
) -> None:
    """Create a collection from a Weaviate /v1/schema JSON definition."""
    from weaviate_cli.specs.collection import (
        get_collection_template,
        parse_collection_json,
    )

    # --template prints raw valid JSON directly so `... --template > schema.json`
    # composes cleanly with `... --from-file schema.json` even when redirected.
    if template:
        if from_file is not None or from_json is not None or dry_run or validate:
            app.fail(
                CLIError(
                    code="CONFLICTING_OPTIONS",
                    message="Cannot combine --template with --from-file, --from-json, --dry-run, or --validate.",
                    exit_code=ExitCode.USAGE,
                    hint="Run 'weaviatectl collection create --template' by itself.",
                )
            )
        starter = get_collection_template()
        click.echo(json.dumps(starter, indent=2))
        return

    if not _resolve_spec_input(
        from_file,
        from_json,
        source_hint="Pass either --from-file <path|-> or --from-json '<json>'.",
    ):
        app.fail(
            CLIError(
                code="MISSING_SCHEMA_INPUT",
                message="A collection schema JSON is required via --from-file or --from-json.",
                exit_code=ExitCode.USAGE,
                hint=(
                    "Run 'weaviatectl collection create --template' to generate a valid "
                    "starter JSON schema, then pass it to --from-file or --from-json."
                ),
            )
        )

    raw_json, source = _read_schema_input(from_file, from_json)
    collection_name, prepared_spec = parse_collection_json(raw_json, source=source)
    if validate:
        app.valid_input(collection=collection_name, schema=prepared_spec)
        return

    prepare_sdk()
    from weaviate_cli.managers.collection_manager import CollectionManager

    exists = None
    result = None
    # Check existence on the resolved target.
    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        if dry_run:
            collection_name, exists = collection_man.plan_create(
                prepared_spec, if_not_exists=if_not_exists
            )
        else:
            result = collection_man.create_collection(
                prepared_spec,
                if_not_exists=if_not_exists,
            )

    if result is None:
        action = "skip" if exists else "create"
        app.dry_run(
            action=action,
            collection=collection_name,
            already_exists=exists,
            schema=prepared_spec,
            text_details=prepared_spec if action == "create" else None,
            message=(
                f"Would attempt to create collection '{collection_name}'; read permission is required to check existence."
                if exists is None
                else f"Would {action} collection '{collection_name}'."
            ),
        )
        return

    def _render_create_text() -> None:
        collection_name = result["collection"]
        if result["already_exists"]:
            click.echo(
                f"Collection '{collection_name}' already exists (skipped via --if-not-exists)."
            )
        else:
            click.echo(f"Collection '{collection_name}' created successfully.")

    app.ok(result, text_renderer=_render_create_text)


@collection_group.command("list")
def list_collections_cli(app: CommandContext) -> None:
    """List collections and schema settings visible to the current identity.

    The total counts returned collections, not all collections on the cluster.
    """
    from weaviate_cli.managers.collection_manager import CollectionManager

    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        rows = collection_man.list_collections()
    app.ok(
        {"collections": rows, "total": len(rows)},
        text_renderer=lambda: _render_collections_table(rows),
    )


@collection_group.command(
    "count",
    short_help="Count objects in one collection or tenant.",
)
@click.argument("name", type=COLLECTION, shell_complete=collection_name_complete)
@click.option(
    "--tenant",
    type=TENANT,
    help="Required for multi-tenant collections; count only this tenant.",
)
def count_collection_cli(app: CommandContext, name: str, tenant: str | None) -> None:
    """Count objects in one collection or tenant. This aggregation can be expensive; for cluster-wide statistics, use 'weaviatectl node list --collections' instead.

    Node statistics sum shard counts across nodes and can include replicas. They are not a count of distinct objects.
    """
    from weaviate_cli.managers.collection_manager import CollectionManager

    with app.sdk_client() as client:
        count = CollectionManager(client).count_objects(name, tenant=tenant)
    app.ok(
        {"collection": name, "tenant": tenant, "object_count": count},
        text_renderer=lambda: click.echo(count),
    )


@collection_group.command("get")
@click.argument(
    "name", type=QUALIFIED_COLLECTION, shell_complete=collection_name_complete
)
def get_collection_cli(app: CommandContext, name: str) -> None:
    """Get the /v1/schema configuration for a specific collection."""
    from weaviate_cli.managers.collection_manager import CollectionManager

    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        config = collection_man.get_collection(collection=name)
    app.ok(config, text_renderer=lambda: click.echo(json.dumps(config, indent=2)))


@collection_group.command(
    "add-property",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  # Add a primitive property using flags\n"
        '  weaviatectl collection add-property Articles --name tags --data-type "text[]" --description "Topic tags"\n'
        "\n\b\n"
        "  # Add a single-target or multi-target cross-reference\n"
        "  weaviatectl collection add-property Articles --name hasAuthor --data-type Author\n"
        "  weaviatectl collection add-property Articles --name related --data-type Author --data-type Publisher\n"
        "\n\b\n"
        "  # Add a nested or advanced property from /v1/schema JSON\n"
        '  weaviatectl collection add-property Articles --from-json \'{"name": "meta", "dataType": ["object"], "nestedProperties": [{"name": "source", "dataType": ["text"]}]}\''
    ),
)
@click.argument("collection", type=COLLECTION, shell_complete=collection_name_complete)
@click.option(
    "--from-file",
    type=str,
    default=None,
    metavar="PATH|-",
    help="Path to a property JSON file, or '-' to read from stdin.",
)
@click.option(
    "--from-json",
    type=str,
    default=None,
    metavar="JSON",
    help="Inline /v1/schema property JSON string.",
)
@click.option(
    "--name",
    "prop_name",
    type=str,
    default=None,
    help="Property or cross-reference name (flag mode).",
)
@click.option(
    "--data-type",
    "data_types",
    type=str,
    multiple=True,
    help="Primitive dataType (e.g. text, int, text[]) or uppercase target collection name for a cross-reference. Repeat for multi-target references.",
)
@click.option(
    "--description",
    type=str,
    default=None,
    help="Property description.",
)
@click.option(
    "--tokenization",
    type=str,
    default=None,
    help="Tokenization strategy for text properties.",
)
@click.option(
    "--index-filterable/--no-index-filterable",
    default=None,
    help="Enable or disable filterable inverted index.",
)
@click.option(
    "--index-searchable/--no-index-searchable",
    default=None,
    help="Enable or disable searchable BM25 inverted index.",
)
@click.option(
    "--index-range-filters/--no-index-range-filters",
    default=None,
    help="Enable or disable range filter index (int/number/date).",
)
@click.option(
    "--if-not-exists",
    is_flag=True,
    default=False,
    help="Succeed without error if the property or cross-reference already exists.",
)
@validate_option
@dry_run_option
def add_property_cli(
    app: CommandContext,
    collection: str,
    from_file: str | None,
    from_json: str | None,
    prop_name: str | None,
    data_types: tuple[str, ...],
    description: str | None,
    tokenization: str | None,
    index_filterable: bool | None,
    index_searchable: bool | None,
    index_range_filters: bool | None,
    validate: bool,
    dry_run: bool,
    if_not_exists: bool,
) -> None:
    """Add a property or cross-reference. In JSON, supply one spelling of 'name'."""
    from weaviate_cli.managers.collection_manager import CollectionManager
    from weaviate_cli.specs.collection import parse_json_object, require_name
    from weaviate_cli.specs.collection.from_flags import property_spec_from_flags

    using_flags = any(
        val is not None
        for val in (
            prop_name,
            description,
            tokenization,
            index_filterable,
            index_searchable,
            index_range_filters,
        )
    ) or bool(data_types)

    using_json = _resolve_spec_input(
        from_file,
        from_json,
        conflicting_flags=using_flags,
        conflict_message="Cannot combine --from-file/--from-json with property flags (--name, --data-type, etc.).",
        conflict_hint="Either pass a JSON definition via --from-file/--from-json or use flag options.",
    )

    if not using_json and not using_flags:
        app.fail(
            CLIError(
                code="MISSING_PROPERTY_INPUT",
                message="Provide property flags (--name and --data-type) or JSON via --from-file/--from-json.",
                exit_code=ExitCode.USAGE,
                hint="Example: 'weaviatectl collection add-property Articles --name tags --data-type text[]'.",
            )
        )

    if using_json:
        raw_json, source = _read_schema_input(from_file, from_json, label="Property")
        raw_spec = parse_json_object(
            raw_json,
            source=source,
            error_code="INVALID_PROPERTY_SPEC",
            label="Property definition",
            hint='Pass a JSON object like {"name": "tags", "dataType": ["text[]"]}.',
        )
    else:
        raw_spec = property_spec_from_flags(
            prop_name=prop_name,
            data_types=data_types,
            description=description,
            tokenization=tokenization,
            index_filterable=index_filterable,
            index_searchable=index_searchable,
            index_range_filters=index_range_filters,
        )

    require_name(raw_spec, "name", "INVALID_PROPERTY_SPEC")
    if validate:
        app.valid_input(collection=collection, property=raw_spec)
        return

    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        result = collection_man.add_property(
            collection, raw_spec, dry_run=dry_run, if_not_exists=if_not_exists
        )

    if dry_run:
        action = "skip" if result["already_exists"] else "add"
        app.dry_run(
            action=action,
            **result,
            text_details=result["definition"] if action == "add" else None,
            message=f"Would {action} property '{result['property']}' on '{collection}'.",
        )
        return

    def _render_add_prop_text() -> None:
        if result["already_exists"]:
            click.echo(
                f"Property '{result['property']}' already exists in collection '{collection}' "
                "(skipped via --if-not-exists)."
            )
        else:
            click.echo(
                f"Property '{result['property']}' added to collection '{collection}'."
            )

    app.ok(result, text_renderer=_render_add_prop_text)


@collection_group.command(
    "add-vector",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  # Add a self-provided (BYOV) named vector with HNSW + 8-bit RQ\n"
        "  weaviatectl collection add-vector Articles title_vec --quantizer rq --rq-bits 8\n"
        "\n\b\n"
        "  # Add a module-backed named vector targeting specific properties\n"
        "  weaviatectl collection add-vector Articles summary_vec --vectorizer text2vec-transformers --source-property summary\n"
        "\n\b\n"
        "  # Add one or more named vectors from /v1/schema vectorConfig JSON\n"
        '  weaviatectl collection add-vector Articles --from-json \'{"title_vec": {"vectorizer": {"none": {}}, "vectorIndexType": "hfresh"}}\''
    ),
)
@click.argument("collection", type=COLLECTION, shell_complete=collection_name_complete)
@click.argument("vector_name", required=False, default=None)
@click.option(
    "--from-file",
    type=str,
    default=None,
    metavar="PATH|-",
    help="Read the same JSON forms as --from-json from a file, or '-' for stdin.",
)
@click.option(
    "--from-json",
    type=str,
    default=None,
    metavar="JSON",
    help="Pass a {name: config} map without an outer vectorConfig key, or one config with an explicit VECTOR_NAME.",
)
@click.option(
    "--vectorizer",
    type=str,
    default=None,
    help="Vectorizer module name (default: 'none' for bring-your-own vectors).",
)
@click.option(
    "--source-property",
    "source_properties",
    type=str,
    multiple=True,
    help="Property to vectorize (repeatable; used with module-backed --vectorizer).",
)
@click.option(
    "--vector-index",
    type=str,
    default=None,
    help="Vector index type (hnsw, flat, hfresh, dynamic).",
)
@click.option(
    "--distance",
    type=str,
    default=None,
    help="Vector distance metric (e.g. cosine, dot, l2-squared).",
)
@click.option(
    "--quantizer",
    type=click.Choice(["rq", "bq", "pq", "sq"]),
    default=None,
    help="Compression quantizer for the new vector index.",
)
@click.option(
    "--rq-bits",
    type=int,
    default=None,
    help="Bit width for RQ quantizer (1, 4, or 8, depending on the index). HFresh requires 1.",
)
@click.option(
    "--filter-strategy",
    type=str,
    default=None,
    help="HNSW filter strategy (e.g. acorn, or pathseer for heavy or low-selectivity filters).",
)
@click.option(
    "--if-not-exists",
    is_flag=True,
    default=False,
    help="Skip named vectors that already exist instead of failing.",
)
@validate_option
@dry_run_option
def add_vector_cli(
    app: CommandContext,
    collection: str,
    vector_name: str | None,
    from_file: str | None,
    from_json: str | None,
    vectorizer: str | None,
    source_properties: tuple[str, ...],
    vector_index: str | None,
    distance: str | None,
    quantizer: str | None,
    rq_bits: int | None,
    filter_strategy: str | None,
    validate: bool,
    dry_run: bool,
    if_not_exists: bool,
) -> None:
    """Add one or more named vectors to an existing collection."""
    from weaviate_cli.managers.collection_manager import CollectionManager
    from weaviate_cli.specs.collection import parse_json_object
    from weaviate_cli.specs.collection.from_flags import vector_add_spec_from_flags

    using_flags = any(
        val is not None
        for val in (
            vectorizer,
            vector_index,
            distance,
            quantizer,
            rq_bits,
            filter_strategy,
        )
    ) or bool(source_properties)

    using_json = _resolve_spec_input(
        from_file,
        from_json,
        conflicting_flags=using_flags,
        conflict_message="Cannot combine --from-file/--from-json with vector flags (--vectorizer, --vector-index, etc.).",
    )

    if not using_json and vector_name is None:
        app.fail(
            CLIError(
                code="MISSING_VECTOR_INPUT",
                message="Specify VECTOR_NAME (flag mode) or pass vector definitions via --from-file/--from-json.",
                exit_code=ExitCode.USAGE,
                hint="Example: 'weaviatectl collection add-vector Articles title_vec --vectorizer none'.",
            )
        )

    if using_json:
        raw_json, source = _read_schema_input(from_file, from_json, label="Vector")
        raw_spec = parse_json_object(
            raw_json,
            source=source,
            error_code="INVALID_VECTOR_SPEC",
            label="Vector definition",
            hint='Pass a map like {"title_vec": {"vectorizer": {"none": {}}}}.',
        )
        if vector_name is None and raw_spec.keys() == {"vectorConfig"}:
            raise CLIError(
                "INVALID_VECTOR_SPEC",
                "Ambiguous outer 'vectorConfig' key.",
                exit_code=ExitCode.USAGE,
                hint="Pass the contents of 'vectorConfig', not the outer object. To add a vector literally named 'vectorConfig', pass it as VECTOR_NAME with its config.",
            )
        prepared_vectors = (
            {vector_name: raw_spec} if vector_name is not None else raw_spec
        )
    else:
        assert vector_name is not None
        if rq_bits is not None and quantizer not in (None, "rq"):
            raise CLIError(
                "CONFLICTING_OPTIONS",
                "--rq-bits applies only to --quantizer rq.",
                exit_code=ExitCode.USAGE,
            )
        vec_def = vector_add_spec_from_flags(
            vectorizer=vectorizer,
            source_properties=source_properties,
            vector_index=vector_index,
            distance=distance,
            quantizer=quantizer,
            rq_bits=rq_bits,
            filter_strategy=filter_strategy,
        )

        prepared_vectors = {vector_name: vec_def}

    if not prepared_vectors or not all(
        name.strip() and isinstance(config, dict)
        for name, config in prepared_vectors.items()
    ):
        raise CLIError(
            "INVALID_VECTOR_SPEC",
            "Provide an object mapping vector names to definitions.",
            exit_code=ExitCode.USAGE,
        )
    if validate:
        app.valid_input(collection=collection, vectors=prepared_vectors)
        return

    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        result = collection_man.add_vector(
            collection, prepared_vectors, if_not_exists=if_not_exists, dry_run=dry_run
        )

    if dry_run:
        additions, skips = result["would_add"], result["would_skip"]
        app.dry_run(
            action="add" if additions else "skip",
            **result,
            text_details=result["definition"] if additions else None,
            message=f"Named vectors on '{collection}': would add {', '.join(additions) or 'none'}; would skip {', '.join(skips) or 'none'}.",
        )
        return

    def _render_add_vec_text() -> None:
        added = result["added"]
        skipped = result["skipped"]
        if added:
            click.echo(
                f"Added named vector(s) {', '.join(added)} to collection '{collection}'."
            )
        if skipped:
            click.echo(
                f"Skipped existing named vector(s) {', '.join(skipped)} (--if-not-exists)."
            )

    app.ok(result, text_renderer=_render_add_vec_text)


@collection_group.command(
    "delete-vector",
    epilog=(
        "\b\nExamples:\n  weaviatectl collection delete-vector Articles title_vec --yes"
    ),
)
@click.argument("collection", type=COLLECTION, shell_complete=collection_name_complete)
@click.argument("vector_name", type=VECTOR)
@yes_option("Confirm destructive and irreversible named vector deletion (required).")
def delete_vector_cli(
    app: CommandContext,
    collection: str,
    vector_name: str,
    yes: bool,
) -> None:
    """Delete a named vector index and its vector data (requires --yes)."""
    from weaviate_cli.managers.collection_manager import CollectionManager

    app.require_confirmation(
        yes=yes,
        message=(
            f"Deleting named vector '{vector_name}' from collection '{collection}' "
            "is destructive and irreversible and requires --yes."
        ),
    )

    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        result = collection_man.delete_vector(collection, vector_name)
    note = (
        f"Vector index drop for '{vector_name}' was accepted asynchronously. "
        f"Use the same connection options with 'collection get {collection}' to confirm removal from vectorConfig."
    )
    app.ok({**result, "note": note}, text_renderer=lambda: click.echo(note))


@collection_group.command(
    "delete-property-index",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl collection delete-property-index Articles body --index-type searchable --yes\n"
        "  weaviatectl collection delete-property-index Articles price --index-type range-filters --yes"
    ),
)
@click.argument("collection", type=COLLECTION, shell_complete=collection_name_complete)
@click.argument("property_name", type=PROPERTY)
@click.option(
    "--index-type",
    required=True,
    type=click.Choice(
        ["searchable", "filterable", "range-filters"], case_sensitive=False
    ),
    help="Property inverted index type to drop.",
)
@yes_option("Confirm destructive property index deletion (required).")
def delete_property_index_cli(
    app: CommandContext,
    collection: str,
    property_name: str,
    index_type: str,
    yes: bool,
) -> None:
    """Drop an inverted index from an existing property (requires --yes)."""
    from weaviate_cli.managers.collection_manager import CollectionManager

    app.require_confirmation(
        yes=yes,
        message=(
            f"Dropping '{index_type}' index on property '{property_name}' of collection "
            f"'{collection}' is destructive and requires --yes."
        ),
    )

    with app.sdk_client() as client:
        collection_man = CollectionManager(client)
        result = collection_man.delete_property_index(
            collection, property_name, index_type
        )
    app.ok(
        result,
        text_renderer=lambda: click.echo(
            f"Property index '{result['index_type']}' on '{collection}.{property_name}' "
            f"{'deleted' if result['deleted'] else 'was not present'}."
        ),
    )


@collection_group.command(
    "update",
    epilog="Export with 'collection get NAME --no-json', edit the complete definition, then pass --definition-file PATH. This command does not merge a patch.",
)
@click.argument("name", type=COLLECTION, shell_complete=collection_name_complete)
@click.option(
    "--definition-file",
    metavar="PATH|-",
    help="Complete collection definition file, or '-' for stdin.",
)
@click.option(
    "--definition-json",
    metavar="JSON",
    help="Complete collection definition as inline JSON.",
)
@validate_option
@dry_run_option
@yes_option("Confirm a replacement that specifies an object TTL.")
def update_collection_cli(
    app: CommandContext,
    name: str,
    definition_file: str | None,
    definition_json: str | None,
    validate: bool,
    dry_run: bool,
    yes: bool,
) -> None:
    """Replace a collection's definition with a complete /v1/schema document."""
    from weaviate_cli.managers.collection_manager import CollectionManager
    from weaviate_cli.specs.collection import parse_collection_json

    if (definition_file is None) == (definition_json is None):
        raise CLIError(
            "INVALID_UPDATE_INPUT",
            "Pass exactly one of --definition-file or --definition-json (not a patch).",
            exit_code=ExitCode.USAGE,
        )
    raw, source = _read_schema_input(
        definition_file, definition_json, label="Collection definition"
    )
    definition_name, definition = parse_collection_json(raw, source=source)
    if definition_name != name:
        raise CLIError(
            "TARGET_MISMATCH",
            f"Definition 'class' must match target '{name}'.",
            exit_code=ExitCode.USAGE,
        )
    if validate:
        app.valid_input(collection=name, definition=definition)
        return

    # The server matches JSON field names case-insensitively. Never let a spelling
    # variant bypass confirmation. Only an explicitly disabled TTL is harmless.
    for key, ttl in definition.items():
        if key.casefold() == "objectttlconfig" and ttl is not None and not dry_run:
            enabled = (
                [v for k, v in ttl.items() if k.casefold() == "enabled"]
                if isinstance(ttl, dict)
                else []
            )
            if not enabled or any(v is not False for v in enabled):
                app.require_confirmation(
                    yes=yes,
                    message=f"Applying an object TTL can delete objects in '{name}' and requires --yes.",
                )
    with app.sdk_client() as client:
        CollectionManager(client).replace_definition(name, definition, dry_run=dry_run)
    if dry_run:
        app.dry_run(
            action="update",
            collection=name,
            definition=definition,
            text_details=definition,
            message=f"Would submit the complete definition for '{name}'.",
        )
    else:
        app.ok(
            {"collection": name, "updated": True},
            text_renderer=lambda: click.echo(f"Updated collection '{name}'."),
        )


@collection_group.command("delete")
@click.argument("name", type=COLLECTION, shell_complete=collection_name_complete)
@yes_option("Confirm destructive collection deletion (required).")
@dry_run_option
def delete_collection_cli(
    app: CommandContext,
    name: str,
    dry_run: bool,
    yes: bool,
) -> None:
    """Delete one named collection, not an alias. Execution requires --yes; preview does not."""
    from weaviate_cli.managers.collection_manager import CollectionManager

    if not dry_run:
        app.require_confirmation(
            yes=yes,
            message=f"Deleting collection '{name}' is destructive and requires --yes.",
        )

    if dry_run:
        with app.sdk_client() as client:
            CollectionManager(client).require_deletion_target(name)
        app.dry_run(
            action="delete",
            collection=name,
            message=f"Would delete collection '{name}' and its data.",
        )
        return
    with app.sdk_client() as client:
        result = CollectionManager(client).delete_collection(name)
    app.ok(
        result,
        text_renderer=lambda: click.echo(f"Collection '{name}' deleted successfully."),
    )
