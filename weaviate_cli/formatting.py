from collections.abc import Iterable, Sequence
from typing import Literal

import click
from prettytable import PrettyTable


def render_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[object]],
    *,
    align: Literal["l", "c", "r"] = "c",
) -> None:
    """Write a complete table; streaming commands write their own rows as work completes."""
    table = PrettyTable()
    table.field_names = list(headers)
    table.align = align
    for row in rows:
        table.add_row(list(row))
    click.echo(table)
