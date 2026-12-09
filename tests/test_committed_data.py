"""Schema checks on the committed data files: ism/grid.csv, every ism/YYYY/MM/ism_*.csv.gz hour file,
ism/summary.csv, and the notices/ JSON copies.

Hours listed in tests/fixtures/known_data_anomalies.json are exempt from the one rule they break, so a new bad hour
still fails; test_no_known_anomalies_remain is an expectedFailure that turns into an unexpected success (and fails
the suite) once the listed hours are repaired and the entries should be dropped.
Run: python -m unittest discover -s tests -v
"""
import collections
import csv
import datetime as dt
import glob
import gzip
import json
import math
import os
import re
import unittest

import nowcast_fixture as nf

ISM = os.path.join(nf.REPO, "ism")
NOTICES = os.path.join(nf.REPO, "notices")
N_CELLS = 145 * 71
HOUR_HEADER = "s4,s4_err,sigma_phi,sigma_phi_err,tec,tec_err"
REGIONS = ("centcom", "eucom", "africom", "indopacom", "northcom", "southcom")
SUMMARY_HEADER = (["valid_utc", "captured_utc", "global_max_s4", "global_max_sigma_phi",
                   "n_s4_mod", "n_s4_sev", "n_sp_mod", "n_sp_sev"]
                  + [f"{r}_max_{p}" for r in REGIONS for p in ("s4", "sigma_phi")])
REPEATS_ALLOWED_IN_NEWEST = 3  # hours at the end of summary.csv that may still show a double capture
HOUR_NAME = re.compile(r"^ism/(\d{4})/(\d{2})/ism_(\d{4})(\d{2})(\d{2})T(\d{2})Z\.csv\.gz$")
# Sanity bounds on stored integers and summary maxima, shared with the capture so it refuses what these tests reject.
_CAPTURE = nf.load_capture(nf.REPO, {})
BOUNDS, MAX_RANGE = _CAPTURE.BOUNDS, _CAPTURE.MAX_RANGE

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "known_data_anomalies.json")) as _f:
    KNOWN = json.load(_f)


def utc(s, fmt="%Y-%m-%dT%H:%MZ"):
    return dt.datetime.strptime(s, fmt)


def hour_files():
    out = []
    for p in sorted(glob.glob(os.path.join(ISM, "*", "*", "*"))):
        out.append(os.path.relpath(p, nf.REPO).replace(os.sep, "/"))
    return out


def valid_of(rel):
    m = HOUR_NAME.match(rel)
    return f"{m[3]}-{m[4]}-{m[5]}T{m[6]}:00Z" if m else None


def summary():
    with open(os.path.join(ISM, "summary.csv"), newline="") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


class GridTests(unittest.TestCase):
    def test_grid_is_the_2_5_degree_grid_in_feed_order(self):
        with open(os.path.join(ISM, "grid.csv"), newline="") as f:
            text = f.read()
        self.assertTrue(text.endswith("\n"))
        lines = text.split("\n")[:-1]
        self.assertEqual(lines[0], "lon,lat")
        self.assertEqual(len(lines) - 1, N_CELLS)
        self.assertEqual(lines[1:], [f"{a},{b}" for a, b in nf.grid_cells()])


class HourFileTests(unittest.TestCase):
    def test_every_file_under_ism_month_folders_is_a_named_hour_file(self):
        files = hour_files()
        self.assertGreater(len(files), 0)
        for rel in files:
            m = HOUR_NAME.match(rel)
            self.assertIsNotNone(m, f"{rel} is not ism/YYYY/MM/ism_YYYYMMDDTHHZ.csv.gz")
            self.assertEqual((m[1], m[2]), (m[3], m[4]), f"{rel} sits in another month's folder")
            utc(valid_of(rel))

    def test_hour_files_decode_with_header_full_grid_and_integer_rows(self):
        short = set(KNOWN.get("short_hour_files", {}))
        problems = []
        for rel in hour_files():
            with open(os.path.join(nf.REPO, rel), "rb") as f:
                try:
                    text = gzip.decompress(f.read()).decode("utf-8")
                except (OSError, EOFError, UnicodeDecodeError) as e:
                    problems.append(f"{rel}: does not decode ({e})")
                    continue
            if not text.endswith("\n") or "\r" in text:
                problems.append(f"{rel}: line endings")
            lines = text.split("\n")[:-1]
            if not lines or lines[0] != HOUR_HEADER:
                problems.append(f"{rel}: header")
                continue
            rows = lines[1:]
            if len(rows) != N_CELLS and valid_of(rel) not in short:
                problems.append(f"{rel}: {len(rows)} rows, grid has {N_CELLS}")
            for n, line in enumerate(rows):
                parts = line.split(",")
                try:
                    vals = [int(x) for x in parts]
                except ValueError:
                    problems.append(f"{rel}: row {n} is not six integers")
                    break
                if len(vals) != 6:
                    problems.append(f"{rel}: row {n} has {len(vals)} fields")
                    break
                bad = [i for i, (v, (lo, hi)) in enumerate(zip(vals, BOUNDS)) if not lo <= v <= hi]
                if bad:
                    problems.append(f"{rel}: row {n} column {HOUR_HEADER.split(',')[bad[0]]} = {vals[bad[0]]} out of range")
                    break
        self.assertEqual(problems, [])


class SummaryTests(unittest.TestCase):
    def test_header_matches_what_the_capture_writes(self):
        head, _ = summary()
        self.assertEqual(head, SUMMARY_HEADER)
        mod = nf.load_capture(nf.REPO, {})
        self.assertEqual(tuple(mod.REGIONS), REGIONS, "the capture's regions changed; update SUMMARY_HEADER")

    def test_rows_have_valid_times_and_finite_sane_values(self):
        head, rows = summary()
        late = set(KNOWN.get("captured_before_valid", {}))
        problems = []
        for n, row in enumerate(rows, start=2):
            if len(row) != len(head):
                problems.append(f"line {n}: {len(row)} fields")
                continue
            r = dict(zip(head, row))
            try:
                valid, captured = utc(r["valid_utc"]), utc(r["captured_utc"])
            except ValueError:
                problems.append(f"line {n}: times {r['valid_utc']} / {r['captured_utc']}")
                continue
            if valid.minute != 0:
                problems.append(f"line {n}: valid_utc is not on the hour")
            if captured < valid and r["valid_utc"] not in late:
                problems.append(f"line {n}: captured_utc before valid_utc")
            maxes = {k: float(v) for k, v in r.items() if "_max_" in k}
            if not all(math.isfinite(v) and MAX_RANGE[0] <= v <= MAX_RANGE[1] for v in maxes.values()):
                problems.append(f"line {n}: a max value is not finite or out of range")
                continue
            for p in ("s4", "sigma_phi"):
                regional = max(maxes[f"{reg}_max_{p}"] for reg in REGIONS)
                if regional > maxes[f"global_max_{p}"] + 1e-9:
                    problems.append(f"line {n}: a regional max {p} exceeds the global max")
            counts = [int(r[k]) for k in ("n_s4_mod", "n_s4_sev", "n_sp_mod", "n_sp_sev")]
            if not all(0 <= c <= N_CELLS for c in counts) or counts[1] > counts[0] or counts[3] > counts[2]:
                problems.append(f"line {n}: exceedance counts {counts}")
        self.assertEqual(problems, [])

    def test_only_the_newest_hours_are_listed_twice(self):
        # Two capture machines can both record an hour, and the union merge then keeps both rows until the next
        # capture of a new hour drops the later one. So a repeat may sit among the newest hours and nowhere else.
        _, rows = summary()
        counts = collections.Counter(row[0] for row in rows)
        newest = set(sorted(counts)[-REPEATS_ALLOWED_IN_NEWEST:])
        old = sorted(h for h, n in counts.items() if n > 1 and h not in newest)
        self.assertEqual(old, [], "hours listed more than once that the capture should have reduced to one row")
        self.assertLessEqual(max(counts.values()), 2, "an hour is listed more than twice")

    def test_repeated_hours_carry_identical_values(self):
        # Two capture machines can both record an hour; their rows must agree on everything but captured_utc.
        _, rows = summary()
        by_hour = collections.defaultdict(list)
        for row in rows:
            by_hour[row[0]].append(row[2:])
        differ = [h for h, rs in by_hour.items() if any(x != rs[0] for x in rs)]
        self.assertEqual(differ, [], "hours recorded twice with different values")

    def test_every_hour_file_has_a_summary_row_and_every_row_a_file(self):
        _, rows = summary()
        in_summary = {r[0] for r in rows}
        on_disk = {valid_of(rel) for rel in hour_files()}
        self.assertEqual(sorted(on_disk - in_summary), [], "hour files with no summary row")
        self.assertEqual(sorted(in_summary - on_disk), [], "summary rows with no hour file")

    @unittest.expectedFailure
    def test_no_known_anomalies_remain(self):
        _, rows = summary()
        still = []
        for rel in hour_files():
            if valid_of(rel) in KNOWN.get("short_hour_files", {}):
                with open(os.path.join(nf.REPO, rel), "rb") as f:
                    if gzip.decompress(f.read()).decode().count("\n") - 1 != N_CELLS:
                        still.append(rel)
        for row in rows:
            if row[0] in KNOWN.get("captured_before_valid", {}) and utc(row[1]) < utc(row[0]):
                still.append(row[0])
        self.assertEqual(still, [], "hours listed in known_data_anomalies.json are still in the data")


class NoticeTests(unittest.TestCase):
    def load(self, sub):
        files = sorted(glob.glob(os.path.join(NOTICES, sub, "*.json")))
        self.assertGreater(len(files), 0, f"no notices/{sub} JSON files")
        out = []
        for p in files:
            with open(p, encoding="utf-8") as f:
                out.append((os.path.basename(p), json.load(f)))
        return out

    def test_easa_copies_parse_with_tables(self):
        for name, doc in self.load("easa"):
            self.assertTrue(re.match(r"^(\d{4}-\d{2}-\d{2}|wayback-\d{14})\.json$", name), name)
            for k in ("url", "tables", "credit", "fetched_utc"):
                self.assertIn(k, doc, f"{name}: {k}")
            utc(doc["fetched_utc"])
            self.assertIsInstance(doc["tables"], list, name)
            for t in doc["tables"]:
                self.assertIn("days", t, name)
                self.assertIsInstance(t.get("firs"), list, name)
            if name.startswith("wayback-"):
                utc(doc["archived_utc"])

    def test_baltico_copies_parse_with_warnings(self):
        for name, doc in self.load("baltico"):
            for k in ("day", "fetched_utc", "url", "warnings"):
                self.assertIn(k, doc, f"{name}: {k}")
            self.assertEqual(name, f"{doc['day']}.json")
            utc(doc["fetched_utc"])
            self.assertIsInstance(doc["warnings"], list, name)


if __name__ == "__main__":
    unittest.main()
