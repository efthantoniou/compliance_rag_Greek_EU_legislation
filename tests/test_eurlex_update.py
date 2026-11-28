from datetime import date

from agent.ingestion.eurlex.update import decade_prefixes, status_changes, update_years


def test_status_changes_moves_known_statuses_and_never_forgets_one():
    stored = {"A": True, "B": False, "C": None, "D": True, "E": True}
    remote = {"A": False, "B": True, "C": True, "D": True, "X": False}

    changes = status_changes(remote, stored)

    # A repealed, B revived, C learned; D unchanged. E is absent remotely (no
    # flag, or a cut-short answer): keep what is known rather than wipe it.
    # X is not stored, so there is nothing to update.
    assert changes == {False: ["A"], True: ["B", "C"]}


def test_decade_prefixes_cover_1958_to_this_year():
    assert decade_prefixes(1958, 2026) == ["3195", "3196", "3197", "3198", "3199", "3200", "3201", "3202"]


def test_update_years_are_this_year_and_the_ones_before():
    assert update_years(2, today=date(2026, 1, 3)) == [2025, 2026]
    assert update_years(1, today=date(2026, 11, 28)) == [2026]
