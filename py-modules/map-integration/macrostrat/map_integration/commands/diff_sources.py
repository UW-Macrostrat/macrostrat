from pathlib import Path

from typer import Argument, Option

KIND_LABELS = {
    "same": "Same slug, same map",
    "changed": "Same slug, metadata or footprint differs",
    "conflict": "Same slug, different map",
    "renamed": "Renamed (matched by footprint and metadata)",
    "possible": "Possible match (weak or no footprint evidence)",
    "only_a": "Only in {a}",
    "only_b": "Only in {b}",
}


def diff_sources(
    other: str = Argument(..., help="Environment to compare against"),
    tolerance: float = Option(
        0.01, "--tolerance", help="Footprint simplification, in degrees"
    ),
    output: Path = Option(
        None, "--output", "-o", help="Write every match to a .json or .csv file"
    ),
    limit: int = Option(50, "--limit", help="Rows shown per table"),
):
    """List maps present in the active environment or OTHER but not both.

    Choose the active environment as for any command, with --env or
    `macrostrat env`.

    Maps are paired by slug, then by footprint overlap and metadata, so a map
    renamed in one environment is reported as renamed rather than missing.
    Reads from both environments; changes nothing.
    """
    from macrostrat.core.config import settings
    from macrostrat.core.connections import DatabaseRole
    from macrostrat.core.database import database_for

    from ..environment_diff import diff_maps, load_maps

    a_name = settings.env
    if a_name == other:
        raise ValueError("Compare two different environments")

    a_maps = load_maps(database_for(role=DatabaseRole.Reader), tolerance)
    b_maps = load_maps(database_for(env=other, role=DatabaseRole.Reader), tolerance)
    matches = diff_maps(a_maps, b_maps)

    _print_report(matches, a_name, other, limit)
    if output is not None:
        _write(matches, output)


def _print_report(matches, a: str, b: str, limit: int):
    from rich.console import Console
    from rich.table import Table

    console = Console()
    by_kind = {}
    for m in matches:
        by_kind.setdefault(m.kind.value, []).append(m)

    summary = Table(title=f"Map sources: {a} vs {b}")
    summary.add_column("")
    summary.add_column("maps", justify="right")
    for kind, label in KIND_LABELS.items():
        summary.add_row(label.format(a=a, b=b), str(len(by_kind.get(kind, []))))
    console.print(summary)
    if limit == 0:
        return

    for kind in ("only_a", "only_b"):
        rows = by_kind.get(kind, [])
        if not rows:
            continue
        table = Table(title=KIND_LABELS[kind].format(a=a, b=b))
        for col in ("id", "slug", "name", "year", "scale", "state", "footprint"):
            table.add_column(col)
        for m in rows[:limit]:
            r = m.a or m.b
            table.add_row(
                str(r.source_id),
                r.slug,
                r.name or "",
                r.ref_year or "",
                r.scale or "",
                r.state or "",
                "yes" if r.footprint is not None else "no",
            )
        _print_table(console, table, len(rows), limit)

    for kind in ("renamed", "possible", "conflict"):
        rows = by_kind.get(kind, [])
        if not rows:
            continue
        table = Table(title=KIND_LABELS[kind])
        for col in (f"{a} slug", f"{b} slug", "score", "overlap", "name sim"):
            table.add_column(col)
        if kind == "conflict":
            table.add_column(f"{a} name")
            table.add_column(f"{b} name")
        for m in rows[:limit]:
            cells = [
                m.a.slug,
                m.b.slug,
                f"{m.score:.2f}",
                _fmt(m.components.get("footprint")),
                _fmt(m.components.get("name")),
            ]
            if kind == "conflict":
                cells += [m.a.name or "", m.b.name or ""]
            table.add_row(*cells)
        _print_table(console, table, len(rows), limit)


def _print_table(console, table, total: int, limit: int):
    console.print(table)
    if total > limit:
        console.print(f"[dim]… {total - limit} more; use --limit or --output[/]")


def _fmt(value):
    return "–" if value is None else f"{value:.2f}"


def _write(matches, output: Path):
    import csv
    import json

    from ..environment_diff import match_to_dict

    rows = [match_to_dict(m) for m in matches]
    if output.suffix == ".json":
        output.write_text(json.dumps(rows, indent=2))
    elif output.suffix == ".csv":
        with output.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else [])
            writer.writeheader()
            writer.writerows(rows)
    else:
        raise ValueError("--output must end in .json or .csv")
