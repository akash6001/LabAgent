"""All databases and evidence in these tests live under pytest's temporary directory."""

import json
import re
import sqlite3
from contextlib import closing
from xml.etree import ElementTree

import pytest

from labagent.notebook import Notebook


@pytest.fixture
def book(tmp_path):
    notebook = Notebook(tmp_path)
    with closing(notebook.db):
        yield notebook


def dots(svg):
    return ElementTree.fromstring(svg).findall(".//{http://www.w3.org/2000/svg}circle")


def test_existing_notebook_migration_is_additive_and_repeatable(tmp_path):
    with closing(sqlite3.connect(tmp_path / "notebook.db")) as db:
        db.executescript("""
            CREATE TABLE trials(id INTEGER PRIMARY KEY, started TEXT, mass REAL);
            CREATE TABLE entries(id INTEGER PRIMARY KEY, trial INTEGER, at TEXT, kind TEXT,
                message TEXT, details TEXT, image TEXT);
            CREATE TABLE reports(id INTEGER PRIMARY KEY, trial INTEGER, at TEXT, body TEXT);
            INSERT INTO trials VALUES(7,'then',3.5);
            INSERT INTO entries VALUES(11,7,'then','stop','Stop recorded','{}','photo.jpg');
            INSERT INTO reports VALUES(19,7,'then','Original report');
        """)
    for _ in range(2):
        book = Notebook(tmp_path)
        with closing(book.db):
            assert book.trial == 7 and book.trials()[0]["mass"] == 3.5
            assert book.entries()[0]["image"] == "photo.jpg"
            assert book.get_report(19) == "Original report" and book.get_chart(19) is None
            assert book.chart_data() == [] and book.needs_inspection()


def test_archive_restore_and_switch_preserve_evidence(book):
    original = book.trial
    second = book.new(mass=2, title="Trial B", vinegar_ml=12, bubbles=0)
    note = book.add("note", "Dry setup")
    book.add("stop", "Brake requested", image=b"evidence")
    evidence = book.entries()[0]["image"]
    book.archive(second)
    assert book.trial == original and book.needs_inspection()
    assert book.chart_data() == []
    assert book.trials(archived=True)[0]["id"] == second
    assert (book.media / evidence).read_bytes() == b"evidence"
    with pytest.raises(ValueError, match="Restore"):
        book.update_note(note, "Hidden edit")
    with pytest.raises(ValueError, match="Restore"):
        book.add("note", "Hidden addition", trial=second)
    with pytest.raises(ValueError, match="Restore"):
        book.update_trial(second, title="Edited", mass=None, vinegar_ml=None, bubbles=None)
    book.archive(original)
    assert book.trial not in (original, second)
    assert len(book.trials()) == 1 and len(book.trials(archived=True)) == 2
    book.archive(second, archived=False)
    assert book.entries(second)[1]["message"] == "Dry setup"
    assert book.chart_data() == [{"id": second, "title": "Trial B", "vinegar_ml": 12, "bubbles": 0}]
    with pytest.raises(ValueError, match="Unknown trial"):
        book.archive(999)


def test_operator_note_edits_and_deletion_retain_audit_and_saved_report(book):
    entry = book.add("note", "Original")
    rid = book.report()
    book.update_note(entry, "  Corrected  ")
    edited = next(e for e in book.entries() if e["id"] == entry)
    assert edited["edited_at"] and edited["message"] == "Corrected"
    assert "Original" in book.get_report(rid) and "Corrected" not in book.get_report(rid)
    book.delete_note(entry)
    assert not any(e["id"] == entry for e in book.entries())
    with pytest.raises(ValueError):
        book.update_note(entry, "Changed again")
    assert "Corrected" not in book.get_report(book.report())
    history = book.db.execute("SELECT previous FROM revisions WHERE entry_id=? ORDER BY id", (entry,))
    assert [json.loads(row["previous"])["message"] for row in history] == ["Original", "Corrected"]


@pytest.mark.parametrize(
    "kind", ["start", "stop", "fault", "reset", "complete", "level", "viewer_result"]
)
def test_non_note_events_are_immutable(book, kind):
    event = book.add(kind, "Recorded")
    with pytest.raises(ValueError, match="operator notes"):
        book.update_note(event, "Rewrite history")
    with pytest.raises(ValueError, match="operator notes"):
        book.delete_note(event)
    assert book.entries()[0]["message"] == "Recorded"


@pytest.mark.parametrize("kind", ["stop", "fault"])
def test_viewer_completion_does_not_clear_a_safety_latch(book, kind):
    book.add("start", "Requested")
    assert book.needs_inspection()
    book.add("viewer_result", "Viewer finished")
    assert not book.needs_inspection()
    book.add(kind, "Inspect")
    book.archive(book.trial)
    book.add("viewer_result", "Delayed result")
    book.add("complete", "Late event")
    assert book.needs_inspection()
    book.add("reset", "Inspected")
    assert not book.needs_inspection()


@pytest.mark.parametrize(
    "invalid",
    [
        {"title": "x" * 161},
        {"title": None},
        {"mass": 0},
        {"mass": True},
        {"mass": float("nan")},
        {"vinegar_ml": -1},
        {"vinegar_ml": float("inf")},
        {"vinegar_ml": 10**500},
        {"bubbles": True},
        {"bubbles": 1.5},
        {"bubbles": -1},
        {"bubbles": 2**63},
    ],
)
def test_invalid_measurements_do_not_change_notebook(book, invalid):
    original = book.trials()
    with pytest.raises(ValueError):
        book.new(**invalid)
    update = {"title": "Revised", "mass": 1, "vinegar_ml": 4, "bubbles": 10} | invalid
    with pytest.raises(ValueError):
        book.update_trial(book.trial, **update)
    assert book.trials() == original


def test_chart_uses_only_explicit_pairs_and_snapshots_them(book, tmp_path):
    first = book.trial
    book.add("level", "Cylinder reading 17 mL", {"ml": 17})
    book.add("vision", "Possible bubbles")
    book.add("viewer_result", "Action observed")
    book.update_trial(first, title="Partial", mass=None, vinegar_ml=None, bubbles=8)
    empty = book.report()
    body = book.get_report(empty)
    assert "Viewer result (unverified)" in body and "Vision (unverified)" in body
    assert "at least two trials" in body and "vinegar-bubbles.svg" in body
    assert "Enter both measurements" in book.get_chart(empty) and dots(book.get_chart(empty)) == []
    second = book.new(mass=1.25, title="Control", vinegar_ml=0, bubbles=0)
    one = book.report()
    assert len(dots(book.get_chart(one))) == 1
    assert "at least two trials" in book.get_report(one)
    book.update_trial(first, title="Sample", mass=1.25, vinegar_ml=12.125, bubbles=8)
    book.new(vinegar_ml=25)
    assert [p["id"] for p in book.chart_data()] == [first, second]
    rid = book.report(first)
    paired = book.get_report(rid)
    svg = book.get_chart(rid)
    assert len(dots(svg)) == 2
    assert "| Sample | 12.125 | 8 |" in paired and "| Control | 0 | 0 |" in paired
    assert "first 10 seconds" in paired and "1.25 g" in paired
    book.archive(second)
    book.update_trial(first, title="Edited", mass=None, vinegar_ml=None, bubbles=None)
    assert not book.chart_data()
    reopened = Notebook(tmp_path)
    with closing(reopened.db):
        assert reopened.get_report(rid) == paired and reopened.get_chart(rid) == svg
        with pytest.raises(ValueError):
            reopened.get_chart(123456)


def test_report_only_counts_physical_dry_results(book):
    for outcome in ("success", "failure", "unverified", "unverified", "no_motion", "pending"):
        book.add("dry_result", outcome, {"outcome": outcome})
    book.add("dry_check", "Camera observation.", {"physical_attempt": False})
    body = book.get_report(book.report())
    assert "Successful 1 · Failed 1 · Unverified 2" in body
    assert "Delivered vinegar volume unknown." in body


def test_report_text_cannot_inject_links_table_cells_or_svg(book):
    text = '<script>alert("x")</script> | test\n![secret](evidence/' + "1" * 32 + ".jpg)"
    book.new(title=text, vinegar_ml=9.55, bubbles=5)
    book.add("note", text)
    book.add("vision", "[go](javascript:run())")
    rid = book.report()
    md, svg = book.get_report(rid), book.get_chart(rid)
    assert "<script>" not in md and "](javascript:" not in md
    assert not re.findall(r"\(evidence/([a-f0-9]{32}\.jpg)\)", md)
    assert r"\| test" in md
    assert "script" not in svg and "secret" not in svg
    assert len(dots(svg)) == 1
