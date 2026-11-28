"""Keep the EUR-Lex corpus current: which years to re-list for new acts, and
which stored acts changed in-force status since they were ingested."""

from datetime import date

FIRST_YEAR = 1958


def update_years(years: int, today: date | None = None) -> list[int]:
    """This year and the `years - 1` before it. EUROVOC tagging lags
    publication, so an act can first appear in the listing weeks after its
    date; re-listing the previous year too catches those around New Year."""
    this_year = (today or date.today()).year
    return list(range(this_year - years + 1, this_year + 1))


def decade_prefixes(first_year: int = FIRST_YEAR, last_year: int | None = None) -> list[str]:
    """CELEX prefixes covering every sector-3 act from first_year to last_year,
    one per decade ("3195" = 1950-1959)."""
    last_year = last_year or date.today().year
    return [f"3{decade // 10}" for decade in range(first_year // 10 * 10, last_year + 1, 10)]


def status_changes(
    remote: dict[str, bool], stored: dict[str, bool | None]
) -> dict[bool, list[str]]:
    """Stored acts whose in-force flag differs from EUR-Lex, grouped by the new
    value. An act absent from `remote` keeps its stored status: EUR-Lex leaves
    the flag off some acts, and a cut-short answer must not wipe what is known."""
    changes: dict[bool, list[str]] = {}
    for celex_id, now in sorted(remote.items()):
        if celex_id in stored and stored[celex_id] != now:
            changes.setdefault(now, []).append(celex_id)
    return changes
