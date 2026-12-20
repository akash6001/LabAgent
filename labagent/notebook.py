"""Local experiment records, tied to operator-selected trials, never model memory."""

import json
import re
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from html import escape
from pathlib import Path


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _text(value, limit, field):
    if not isinstance(value, str) or len(value.strip()) > limit or "\x00" in value:
        raise ValueError(f"{field} must be text up to {limit} characters.")
    return value.strip()


def _measurements(title, mass, vinegar_ml, bubbles):
    title = _text(title, 160, "Trial title")
    for value, name in ((mass, "Baking soda mass"), (vinegar_ml, "Delivered vinegar")):
        if value is not None and (
            type(value) not in (int, float) or not 0 <= value <= sys.float_info.max
        ):
            raise ValueError(f"{name} must be a finite, nonnegative number.")
    if mass == 0:
        raise ValueError("Baking soda mass must be positive.")
    if bubbles is not None and (type(bubbles) is not int or not 0 <= bubbles < 2**63):
        raise ValueError("Enter a nonnegative whole number of bubbles in the first 10 seconds.")
    return (
        title,
        float(mass) if mass is not None else None,
        float(vinegar_ml) if vinegar_ml is not None else None,
        bubbles,
    )


def _note(message):
    message = _text(message, 2000, "Note")
    if not message:
        raise ValueError("A note cannot be blank.")
    return message


def _markdown(text):
    # User and model text must stay inside its paragraph or table cell.
    safe = escape(" ".join(text.split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#|~])", r"\\\1", safe)


def _number(value):
    return str(value).removesuffix(".0")


def _chart(points):
    """Standalone SVG containing only fixed labels and numeric trial data."""
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="440" viewBox="0 0 800 440" role="img">',
        "<title>Delivered vinegar and observed bubbles in the first 10 seconds</title>",
        '<rect width="800" height="440" fill="white"/>',
        '<g font-family="sans-serif" font-size="13" fill="#183945">',
        '<text x="36" y="36" font-size="20" font-weight="bold">Vinegar and bubble count</text>',
        '<text x="36" y="60">Operator observations during the first 10 seconds of each reaction</text>',
        '<text x="430" y="420" text-anchor="middle">Delivered vinegar (mL)</text>',
        '<text transform="translate(22 226) rotate(-90)" text-anchor="middle">Bubble count</text>',
    ]
    if points:
        xmax = max(p["vinegar_ml"] for p in points) or 1
        ymax = max(p["bubbles"] for p in points) or 1
        for i in range(5):
            x = 116 + 156 * i
            tick = round(ymax * (i / 4))
            if i == 0 or tick != round(ymax * ((i - 1) / 4)):
                y = 360 - 264 * (tick / ymax)
                svg.append(f'<path d="M116 {y:g}H740" stroke="#d9e5e8"/>')
                svg.append(f'<text x="104" y="{y + 4:g}" text-anchor="end">{tick}</text>')
            svg.append(f'<text x="{x}" y="386" text-anchor="middle">{xmax * (i / 4):.5g}</text>')
    else:
        svg.append(
            '<text x="428" y="228" text-anchor="middle">Enter both measurements to plot a trial.</text>'
        )
    svg.append('<path d="M116 96V360H740" stroke="#607c82" fill="none"/>')
    for p in points:
        x = 116 + 624 * (p["vinegar_ml"] / xmax)
        y = 360 - 264 * (p["bubbles"] / ymax)
        svg.append(
            f'<circle cx="{x:.3f}" cy="{y:.3f}" r="6" fill="#00776c" stroke="white">'
            f"<title>Trial {p['id']} · {_number(p['vinegar_ml'])} mL · {p['bubbles']} bubbles</title></circle>"
        )
    return "\n".join([*svg, "</g></svg>"])


def _unsubmitted_start(details):
    start = details.get("viewer_start")
    if type(start) is int and details.get("submitted") is False:
        return start
    return None


class Notebook:
    def __init__(self, root: Path):
        self.root = root
        self.media = root / "evidence"
        self.media.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(root / "notebook.db", autocommit=True)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS trials (
              id INTEGER PRIMARY KEY, started TEXT NOT NULL, mass REAL
            );
            CREATE TABLE IF NOT EXISTS entries (
              id INTEGER PRIMARY KEY, trial INTEGER NOT NULL,
              at TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL,
              details TEXT NOT NULL, image TEXT
            );
            CREATE INDEX IF NOT EXISTS by_trial ON entries(trial, id);
            CREATE TABLE IF NOT EXISTS reports (
              id INTEGER PRIMARY KEY, trial INTEGER NOT NULL, at TEXT NOT NULL, body TEXT NOT NULL
            );
        """)
        self._migrate()
        self.trial = self._latest()
        if self.trial is None:
            self.new()

    @contextmanager
    def _write(self):
        # sqlite3 autocommit is enabled. Keep each edit and its history atomic.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def _migrate(self):
        columns = {
            "trials": {
                "title": "TEXT NOT NULL DEFAULT ''",
                "vinegar_ml": "REAL",
                "bubbles": "INTEGER",
                "archived": "INTEGER NOT NULL DEFAULT 0",
            },
            "entries": {"edited_at": "TEXT", "deleted_at": "TEXT"},
            "reports": {"chart": "TEXT"},
        }
        with self._write():
            for table, additions in columns.items():
                existing = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
                for column, definition in additions.items():
                    if column not in existing:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS revisions (id INTEGER PRIMARY KEY, at TEXT NOT NULL, "
                "trial INTEGER NOT NULL, entry_id INTEGER, action TEXT NOT NULL, previous TEXT NOT NULL)"
            )

    def _latest(self):
        return self.db.execute("SELECT max(id) FROM trials WHERE archived=0").fetchone()[0]

    def _trial(self, trial, *, active=False):
        row = self.db.execute("SELECT * FROM trials WHERE id=?", (trial,)).fetchone()
        if not row:
            raise ValueError("Unknown trial.")
        if active and row["archived"]:
            raise ValueError("Restore this trial before editing it.")
        return row

    def _remember(self, action, previous, trial, entry_id=None):
        self.db.execute(
            "INSERT INTO revisions(at,trial,entry_id,action,previous) VALUES(?,?,?,?,?)",
            (now(), trial, entry_id, action, json.dumps(dict(previous))),
        )

    def _insert_trial(self, title="", mass=None, vinegar_ml=None, bubbles=None):
        trial = self.db.execute(
            "INSERT INTO trials(started,title,mass,vinegar_ml,bubbles) VALUES (?,?,?,?,?)",
            (now(), title, mass, vinegar_ml, bubbles),
        ).lastrowid
        self.add("trial", "Notebook started.", trial=trial)
        return trial

    def new(self, mass=None, *, title="", vinegar_ml=None, bubbles=None):
        values = _measurements(title, mass, vinegar_ml, bubbles)
        with self._write():
            trial = self._insert_trial(*values)
        self.trial = trial
        return trial

    def update_trial(self, trial, *, title, mass, vinegar_ml, bubbles):
        values = _measurements(title, mass, vinegar_ml, bubbles)
        with self._write():
            self._remember("update", self._trial(trial, active=True), trial)
            self.db.execute(
                "UPDATE trials SET title=?, mass=?, vinegar_ml=?, bubbles=? WHERE id=?",
                (*values, trial),
            )
        return trial

    def archive(self, trial, archived=True):
        if archived is not True and archived is not False:
            raise ValueError("Expected an archive or restore request.")
        current = self.trial
        with self._write():
            previous = self._trial(trial)
            if bool(previous["archived"]) != archived:
                self._remember("archive" if archived else "restore", previous, trial)
                self.db.execute("UPDATE trials SET archived=? WHERE id=?", (archived, trial))
            if archived and current == trial:
                current = self._latest() or self._insert_trial()
        self.trial = current
        return trial

    def needs_inspection(self):
        """A process restart cannot confirm a partially submitted command."""
        # A later viewer result cannot clear an explicit stop or fault.
        latch = self.db.execute(
            "SELECT kind FROM entries WHERE kind IN ('fault','stop','reset') ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if latch and latch["kind"] != "reset":
            return True
        # Skip only a start paired with a later local refusal in the same trial.
        # An older unresolved start must still require inspection.
        unsent = set()
        for row in self.db.execute(
            "SELECT id,trial,kind,details FROM entries "
            "WHERE kind IN ('start','refused','complete','viewer_result','reset') ORDER BY id DESC"
        ):
            if row["kind"] == "refused":
                unsent.add((row["trial"], _unsubmitted_start(json.loads(row["details"]))))
            elif row["kind"] != "start":
                return False
            elif (row["trial"], row["id"]) not in unsent:
                return True
        return False

    def add(self, kind, message, details=None, image=None, *, trial=None):
        trial = self.trial if trial is None else trial
        if kind == "note":
            self._trial(trial, active=True)
            message = _note(message)
        filename = None
        if image:
            filename = uuid.uuid4().hex + ".jpg"
            (self.media / filename).write_bytes(image)
        return self.db.execute(
            "INSERT INTO entries(trial, at, kind, message, details, image) VALUES(?,?,?,?,?,?)",
            (
                trial,
                now(),
                kind,
                message,
                json.dumps(details or {}, allow_nan=False),
                filename,
            ),
        ).lastrowid

    def _change_note(self, entry_id, message):
        with self._write():
            row = self.db.execute(
                "SELECT * FROM entries WHERE id=? AND kind='note' AND deleted_at IS NULL",
                (entry_id,),
            ).fetchone()
            if not row:
                raise ValueError("Only existing operator notes can be edited or deleted.")
            self._trial(row["trial"], active=True)
            action = "delete_note" if message is None else "edit_note"
            self._remember(action, row, row["trial"], entry_id)
            if message is None:
                self.db.execute("UPDATE entries SET deleted_at=? WHERE id=?", (now(), entry_id))
            else:
                self.db.execute(
                    "UPDATE entries SET message=?, edited_at=? WHERE id=?", (message, now(), entry_id)
                )
        return entry_id

    def update_note(self, entry_id, message):
        return self._change_note(entry_id, _note(message))

    def delete_note(self, entry_id):
        return self._change_note(entry_id, None)

    def trials(self, archived=False):
        rows = self.db.execute("SELECT * FROM trials WHERE archived=? ORDER BY id DESC", (archived,))
        return [dict(row) | {"archived": bool(row["archived"])} for row in rows]

    def chart_data(self):
        rows = self.db.execute(
            "SELECT id,title,vinegar_ml,bubbles FROM trials WHERE archived=0 "
            "AND vinegar_ml IS NOT NULL AND bubbles IS NOT NULL ORDER BY id"
        )
        return [dict(row) for row in rows]

    def entries(self, trial=None, limit=-1):
        rows = self.db.execute(
            "SELECT * FROM entries WHERE trial=? AND deleted_at IS NULL ORDER BY id DESC LIMIT ?",
            (self.trial if trial is None else trial, limit),
        )
        return [dict(row) | {"details": json.loads(row["details"])} for row in rows]

    def report(self, trial=None):
        trial = self.trial if trial is None else trial
        with self._write():
            return self._save_report(trial)

    def _save_report(self, trial):
        meta = self._trial(trial)
        events = self.entries(trial)[::-1]
        at = now()
        title = f" · {_markdown(meta['title'])}" if meta["title"] else ""
        md = [
            f"# LabAgent · Trial {trial}{title}",
            "Vinegar and baking soda · SO-101 pick and pour",
            f"Opened {meta['started']} · Report generated {at}",
            "## Measurements",
            "Baking soda mass unknown."
            if meta["mass"] is None
            else f"Baking soda mass {_number(meta['mass'])} g (operator supplied).",
            "Delivered vinegar volume unknown."
            if meta["vinegar_ml"] is None
            else f"Delivered vinegar volume {_number(meta['vinegar_ml'])} mL (operator supplied).",
            "Bubble count in the first 10 seconds unknown."
            if meta["bubbles"] is None
            else f"Bubble count in the first 10 seconds was {meta['bubbles']} (operator supplied).",
        ]
        levels = [e for e in events if e["kind"] == "level"]
        for e in levels:
            md.append(f"- {e['at']} · {_markdown(e['message'])}")
        if not levels:
            md.append("No verified cylinder reading was recorded.")
        md += ["A cylinder reading alone does not establish the amount delivered.", "## Observations"]
        observed = [
            e
            for e in events
            if e["kind"] in {"reaction", "observe", "note", "fault", "stop", "viewer_result", "vision"}
        ]
        for e in observed:
            source = {"viewer_result": "Viewer result (unverified)", "vision": "Vision (unverified)"}
            md.append(f"- {e['at']} · {source.get(e['kind'], e['kind'])} · {_markdown(e['message'])}")
        if not observed:
            md.append("No observations recorded.")
        dry_runs = [e["details"].get("outcome") for e in events if e["kind"] == "dry_result"]
        if dry_runs:
            md.append("## Physical dry trials")
            md.append(
                f"Successful {dry_runs.count('success')} · Failed {dry_runs.count('failure')} · "
                f"Unverified {dry_runs.count('unverified')}"
            )
            md.append("A completed movement or test lift does not verify a liquid transfer.")
        md.append("## Conclusions")
        completed = sum(e["kind"] == "complete" for e in events)
        unsent = {_unsubmitted_start(e["details"]) for e in events if e["kind"] == "refused"}
        attempts = sum(e["kind"] == "start" and e["id"] not in unsent for e in events)
        md.append(
            f"The controller confirmed {completed} of {attempts} requested motion sequences completed."
        )
        changes = [e["details"]["changed_pct"] for e in events if e["kind"] == "reaction"]
        if changes:
            md.append(
                f"The largest recorded change affected {max(changes):g}% of the observed area "
                "compared with the baseline. Movement and lighting can also cause changes."
            )
        else:
            md.append("There is no quantified visual comparison with a baseline.")
        md.append(
            "Vinegar and baking soda can release carbon dioxide. Visible changes cannot establish "
            "pH, complete neutralisation or suitability for hazardous substances."
        )
        md.append("## Procedure and evidence")
        for e in events:
            if e["kind"] in {"assistant", "live", "report"}:
                continue
            md.append(f"- {e['at']} · {_markdown(e['kind'])} · {_markdown(e['message'])}")
            if e["image"] and re.fullmatch(r"[a-f0-9]{32}\.jpg", e["image"]):
                md.append(f"  ![Camera evidence](evidence/{e['image']})")
        points = self.chart_data()
        md.extend(
            [
                "## Trial comparison",
                (
                    "Each point pairs delivered vinegar volume with the number of bubbles counted "
                    "during the first 10 seconds of the same reaction. "
                    "Only active trials with both values are shown."
                ),
            ]
        )
        if len(points) < 2:
            md.append("Record both measurements in at least two trials to compare observations.")
        else:
            md.append(
                "Points with equal measurements overlap. Differences in baking soda mass, timing "
                "and counting conditions can affect comparisons."
            )
        table = [
            "| Trial | Title | Vinegar delivered (mL) | Bubbles in first 10 s |",
            "| --- | --- | ---: | ---: |",
        ]
        for p in points:
            table.append(
                f"| {p['id']} | {_markdown(p['title'])} | {_number(p['vinegar_ml'])} | {p['bubbles']} |"
            )
        md.append("\n".join(table))
        md.append("![Delivered vinegar and observed bubbles](vinegar-bubbles.svg)")
        body = "\n\n".join(md) + "\n"
        rid = self.db.execute(
            "INSERT INTO reports(trial,at,body,chart) VALUES(?,?,?,?)", (trial, at, body, _chart(points))
        ).lastrowid
        self.add("report", f"Report saved for trial {trial}.", {"id": rid}, trial=trial)
        return rid

    def get_report(self, rid):
        row = self.db.execute("SELECT body FROM reports WHERE id=?", (rid,)).fetchone()
        return row["body"] if row else None

    def get_chart(self, rid):
        row = self.db.execute("SELECT chart FROM reports WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ValueError("Unknown report.")
        return row["chart"]
