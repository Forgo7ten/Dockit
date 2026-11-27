"""CLI subcommand groups and handlers for Dockit."""

from __future__ import annotations

from collections.abc import Sequence

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text


def print_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    col_gap: int = 2,
) -> None:
    """Print a borderless space-aligned table (docker/kubectl style) without folding cells."""
    normalized_headers = [header.upper() for header in headers]
    normalized_rows = [
        [" ".join(str(cell).splitlines()) for cell in row]
        for row in rows
    ]
    all_rows = [normalized_headers, *normalized_rows]
    widths = [
        max(cell_len(row[idx]) for row in all_rows)
        for idx in range(len(normalized_headers))
    ]
    last_idx = len(normalized_headers) - 1
    console = Console(soft_wrap=True)

    header_line = "".join(
        cell + (" " * (widths[idx] - cell_len(cell) + col_gap) if idx < last_idx else "")
        for idx, cell in enumerate(normalized_headers)
    )
    console.print(Text(header_line, style="bold"), crop=False, overflow="ignore")

    for row in normalized_rows:
        line = "".join(
            cell + (" " * (widths[idx] - cell_len(cell) + col_gap) if idx < last_idx else "")
            for idx, cell in enumerate(row)
        )
        console.print(Text(line), crop=False, overflow="ignore")
