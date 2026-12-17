"""Regression tests use synthetic, temporary databases and the public CLI."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from typing import Any

from migrasieve import main
from sieve_core import Invalid, Limits, Report, parse_contract, rehearse
from sieve_report import render_html, render_text

SEED = "CREATE TABLE t(v); INSERT INTO t VALUES (1), (1), (2);"
ROOT = Path(__file__).resolve().parent
DEFAULT_BUDGET = Limits()


def trial(
    script: str = "",
    *,
    seed: str = SEED,
    limits: Limits = DEFAULT_BUDGET,
    query: str = "SELECT v FROM t",
    **kwargs: Any,
) -> Report:
    checks = parse_contract(json.dumps({"checks": [{"name": "probe", "query": query, **kwargs}]}))
    return rehearse(None, script, checks, limits, seed=seed)


class ComparisonTests(unittest.TestCase):
    def test_bag_ignores_permutations(self) -> None:
        self.assertEqual(trial("UPDATE t SET v=3-v WHERE rowid!=1")["exit_code"], 0)

    def test_bag_preserves_duplicates(self) -> None:
        report = trial("DELETE FROM t WHERE rowid=1")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["checks"][0]["diff"]["removed"]["count"], 1)

    def test_row_type_is_part_of_identity(self) -> None:
        for value in ("1.0", "'1'", "x'31'", "null"):
            with self.subTest(value=value):
                self.assertEqual(trial(f"UPDATE t SET v={value} WHERE v=1")["exit_code"], 1)

    def test_ordered_finds_first_different_column(self) -> None:
        rep = trial(
            "UPDATE t SET v=9 WHERE rowid=2",
            query="SELECT rowid,v FROM t ORDER BY rowid",
            mode="ordered",
        )
        delta = rep["checks"][0]["diff"]["first_difference"]
        self.assertEqual((delta["row"], delta["changed_columns"]), (2, [2]))

    def test_ordered_detects_missing_suffix(self) -> None:
        rep = trial(
            "DELETE FROM t WHERE rowid=3", query="SELECT v FROM t ORDER BY v", mode="ordered"
        )
        self.assertIsNone(rep["checks"][0]["diff"]["first_difference"]["after"])

    def test_column_contract(self) -> None:
        self.assertEqual(trial("DELETE FROM t", mode="columns")["exit_code"], 0)
        report = trial("ALTER TABLE t ADD COLUMN p TEXT", query="SELECT * FROM t", mode="columns")
        self.assertEqual(report["checks"][0]["diff"]["columns"], [["v"], ["v", "p"]])

    def test_schema_is_context_not_a_failure(self) -> None:
        rep = trial("CREATE INDEX tv ON t(v)")
        self.assertEqual(rep["exit_code"], 0)
        self.assertEqual(rep["schema"]["added"], ["index tv"])

    def test_query_disappears(self) -> None:
        report = trial("DROP TABLE t")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["checks"][0]["status"], "broken")

    def test_baseline_failure_has_precedence(self) -> None:
        checks = parse_contract(
            '{"checks":[{"name":"bad","query":"select missing from t"},'
            '{"name":"change","query":"select * from t"}]}'
        )
        rep = rehearse(None, "DELETE FROM t", checks, seed=SEED)
        self.assertEqual(rep["exit_code"], 2)
        self.assertEqual([row["status"] for row in rep["checks"]], ["invalid", "changed"])

    def test_named_and_positional_arguments(self) -> None:
        rep = trial(
            write="INSERT INTO t VALUES(?)",
            write_params=["雪"],
            query="SELECT v FROM t WHERE v=:x",
            params={"x": "雪"},
        )
        self.assertEqual(rep["checks"][0]["rows"], [1, 1])


class IsolationTests(unittest.TestCase):
    def test_writes_never_bleed_into_next_probe(self) -> None:
        checks = parse_contract(
            json.dumps(
                {
                    "checks": [
                        {
                            "name": name,
                            "write": "insert into t values(2)",
                            "query": "select * from t",
                        }
                        for name in ["first", "second"]
                    ]
                }
            )
        )
        rep = rehearse(None, "", checks, seed="CREATE TABLE t(v PRIMARY KEY);")
        self.assertEqual(rep["exit_code"], 0)
        self.assertEqual([row["rows"] for row in rep["checks"]], [[1, 1], [1, 1]])

    def test_trigger_writes_count_even_if_projection_same(self) -> None:
        rep = trial(
            "CREATE TABLE log(v); CREATE TRIGGER a AFTER INSERT ON t BEGIN "
            "INSERT INTO log VALUES (new.v); END;",
            write="INSERT INTO t VALUES(3)",
        )
        self.assertEqual(rep["checks"][0]["diff"], {"write_changes": [1, 2]})

    def test_deferred_foreign_keys_checked_on_commit(self) -> None:
        rep = trial(
            "ALTER TABLE t ADD COLUMN z INTEGER REFERENCES p(id) DEFERRABLE INITIALLY DEFERRED;"
            "CREATE TRIGGER a AFTER INSERT ON t BEGIN UPDATE t SET z=99; END;",
            seed="CREATE TABLE p(id INTEGER PRIMARY KEY); CREATE TABLE t(v);",
            write="INSERT INTO t(v) VALUES(4)",
        )
        self.assertEqual(rep["exit_code"], 1)
        self.assertEqual(rep["checks"][0]["status"], "broken")

    def test_read_cannot_disguise_a_write(self) -> None:
        rep = trial(query="WITH c AS (SELECT 1) DELETE FROM t RETURNING v")
        self.assertEqual(rep["exit_code"], 2)

    def test_reject_forbidden_actions(self) -> None:
        for text in [
            "PRAGMA foreign_keys=OFF",
            "ATTACH ':memory:' AS z",
            "BEGIN",
            "SELECT load_extension('unavailable')",
            "CREATE TEMP TABLE fake(x)",
        ]:
            with self.subTest(sql=text):
                self.assertEqual(trial(text)["exit_code"], 2)

    def test_reject_misplaced_statements(self) -> None:
        for text in ["SELECT 1", "DROP TABLE t", "INSERT INTO t VALUES(4) RETURNING v", "BEGIN"]:
            self.assertEqual(trial(write=text)["exit_code"], 2)

    def test_source_bytes_stay_identical(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "基准 #10%.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(SEED)
            before = path.read_bytes()
            checks = parse_contract('{"checks":[{"name":"keep","query":"select v from t"}]}')
            self.assertEqual(rehearse(path, "DROP TABLE t", checks)["exit_code"], 1)
            self.assertEqual(path.read_bytes(), before)
            missing = path.with_name("absent.db")
            self.assertEqual(rehearse(missing, "", checks)["exit_code"], 2)
            self.assertFalse(missing.exists())

    def test_forbid_attach_to_external_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            other = Path(folder) / "other.sqlite"
            safe_name = other.as_posix().replace("'", "''")
            self.assertEqual(trial(f"ATTACH '{safe_name}' AS side")["exit_code"], 2)
            self.assertFalse(other.exists())

    def test_controlled_budget_exhaustion(self) -> None:
        self.assertEqual(trial(limits=Limits(rows=2))["exit_code"], 2)
        self.assertEqual(trial("INSERT INTO t VALUES(0)", limits=Limits(rows=3))["exit_code"], 2)
        query = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT sum(x) FROM c"
        self.assertEqual(trial(query=query, limits=Limits(steps=5000))["exit_code"], 2)


class InterfaceTests(unittest.TestCase):
    def test_reject_invalid_contracts(self) -> None:
        for doc in [
            "null",
            "{",
            '{"checks":[]}',
            '{"checks":[{}]}',
            '{"checks": [],"checks":[]}',
            '{"checks":[{"name":"x","query":"select 1","mode":"bga"}]}',
            '{"checks":[{"name":"x","query":"x","params":[true]}]}',
            '{"checks":[{"name":"x","query":"x","other":1}]}',
            '{"checks":[{"name":"x","query":"a"},{"name":"x","query":"b"}]}',
        ]:
            with self.subTest(doc=doc), self.assertRaises(Invalid):
                parse_contract(doc)

    def test_redaction_and_opt_in(self) -> None:
        change = "UPDATE t SET v='unlikely_PRIVATE_99'"
        for report in (trial(change), trial(query="SELECT unlikely_PRIVATE_99 FROM t")):
            for output in (render_html(report), render_text(report), json.dumps(report)):
                self.assertNotIn("unlikely_PRIVATE_99", output)
        self.assertIn(
            "unlikely_PRIVATE_99", render_text(trial(change, limits=Limits(show_values=True)))
        )

    def test_report_escapes_sql_data(self) -> None:
        html = render_html(
            trial("UPDATE t SET v='<script>oops</script>'", limits=Limits(show_values=True))
        )
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_real_cli_and_both_examples(self) -> None:
        for file, expected in [("breaking.sql", 1), ("compatible.sql", 0)]:
            io_buffer = io.StringIO()
            with redirect_stdout(io_buffer):
                rc = main(
                    [
                        "--seed",
                        str(ROOT / "demo.sql"),
                        str(ROOT / file),
                        str(ROOT / "contract.json"),
                        "--json",
                    ]
                )
            data = json.loads(io_buffer.getvalue())
            self.assertEqual(rc, expected)
            self.assertEqual(len(data["checks"]), 5)
            self.assertEqual(sum(c["status"] == "changed" for c in data["checks"]), expected * 3)

    def test_refuse_to_replace_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "report.html"
            args = [
                "--seed",
                str(ROOT / "demo.sql"),
                str(ROOT / "compatible.sql"),
                str(ROOT / "contract.json"),
                "--html",
                str(dest),
            ]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 0)
                previous = dest.read_bytes()
                self.assertEqual(main(args), 2)
            self.assertEqual(dest.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
