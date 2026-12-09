"""Offline tests for capture/ism_capture.py: what one capture writes, that re-running an hour adds nothing, that
earlier summary rows survive an append, that bad upstream responses stop the capture before anything is written, and
that a source which has stopped updating fails the run.

The feed is replaced by generated XML (tests/nowcast_fixture.py), so no test touches the network.
Run: python -m unittest discover -s tests -v
"""
import contextlib
import csv
import datetime as dt
import gzip
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

import nowcast_fixture as nf

HEADER = "s4,s4_err,sigma_phi,sigma_phi_err,tec,tec_err"
N_CELLS = 145 * 71
# The capture clock used by run_capture unless a test passes its own: two hours after the fixture feed's default
# valid time (2026-11-29T10:00Z), about when ESA posts a nowcast.
CLOCK = dt.datetime(2026, 11, 29, 12, 5, tzinfo=dt.timezone.utc)


def hour_path(root, stamp="20261129T10"):
    return os.path.join(root, "ism", stamp[:4], stamp[4:6], f"ism_{stamp}Z.csv.gz")


def read_hour(path):
    with open(path, "rb") as f:
        return gzip.decompress(f.read()).decode("utf-8")


def summary_rows(root):
    path = os.path.join(root, "ism", "summary.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.reader(f))


class CaptureCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ism-test-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def run_capture(self, responses, root=None, now=CLOCK):
        mod = nf.load_capture(root or self.root, responses)
        mod.utcnow = lambda: now
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mod.main()
        return mod, out.getvalue()

    def assertNothingWritten(self, root=None):
        root = root or self.root
        written = []
        for d, _, files in os.walk(os.path.join(root, "ism")):
            written += [os.path.relpath(os.path.join(d, f), root) for f in files if f != "grid.csv"]
        self.assertEqual(written, [], "a failed capture left files behind")


class GoodCaptureTests(CaptureCase):
    def test_hour_file_has_one_row_per_grid_cell_in_feed_order(self):
        self.run_capture(nf.feed())
        text = read_hour(hour_path(self.root))
        self.assertTrue(text.endswith("\n"))
        lines = text.split("\n")[:-1]
        self.assertEqual(lines[0], HEADER)
        self.assertEqual(len(lines) - 1, N_CELLS, "rows in the hour file != cells in the feed")
        for i, line in enumerate(lines[1:]):
            s4, s4e = nf.default_value("s4", i)
            sp, spe = nf.default_value("sigma_phi", i)
            tec, tece = nf.default_value("tec", i)
            expect = [round(s4 * 1000), round(s4e * 100), round(sp * 1000), round(spe * 100), round(tec), round(tece)]
            self.assertEqual([int(x) for x in line.split(",")], expect, f"row {i}")

    def test_grid_file_is_written_once_in_feed_order(self):
        self.run_capture(nf.feed())
        with open(os.path.join(self.root, "ism", "grid.csv")) as f:
            grid = f.read().split("\n")
        self.assertEqual(grid[0], "lon,lat")
        self.assertEqual(grid[1:-1], [f"{a},{b}" for a, b in nf.grid_cells()])
        with open(os.path.join(nf.REPO, "ism", "grid.csv")) as f:
            self.assertEqual("\n".join(grid), f.read(), "the generated grid differs from the committed ism/grid.csv")

    def test_summary_row_counts_and_maxima(self):
        cells = nf.grid_cells()
        hot = cells.index(("45.0", "30.0"))   # inside the centcom box
        warm = cells.index(("-60.0", "-10.0"))  # inside the southcom box

        def value(name, i):
            if name == "s4" and i == hot:
                return (0.9, 0.05)
            if name == "s4" and i == warm:
                return (0.6, 0.05)
            if name == "sigma_phi" and i == warm:
                return (0.75, 0.05)
            return nf.default_value(name, i)

        self.run_capture(nf.feed(value=value))
        rows = summary_rows(self.root)
        self.assertEqual(len(rows), 2, "header plus exactly one row")
        head, row = rows
        self.assertEqual(len(head), len(row))
        r = dict(zip(head, row))
        self.assertEqual(r["valid_utc"], "2026-11-29T10:00Z")
        self.assertRegex(r["captured_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z$")
        self.assertEqual(r["global_max_s4"], "0.900")
        self.assertEqual(r["global_max_sigma_phi"], "0.750")
        self.assertEqual((r["n_s4_mod"], r["n_s4_sev"], r["n_sp_mod"], r["n_sp_sev"]), ("2", "1", "1", "1"))
        self.assertEqual(r["centcom_max_s4"], "0.900")
        self.assertEqual(r["southcom_max_s4"], "0.600")
        self.assertEqual(r["southcom_max_sigma_phi"], "0.750")

    def test_same_hour_twice_adds_no_second_row(self):
        self.run_capture(nf.feed())
        with open(hour_path(self.root), "rb") as f:
            first = f.read()
        _, out = self.run_capture(nf.feed())
        self.assertIn("already captured", out)
        self.assertEqual(len(summary_rows(self.root)), 2, "a second capture of the same hour appended a duplicate row")
        with open(hour_path(self.root), "rb") as f:
            self.assertEqual(f.read(), first, "a second capture of the same hour rewrote the hour file")

    def test_new_hour_appends_and_keeps_earlier_rows(self):
        os.makedirs(os.path.join(self.root, "ism"))
        spath = os.path.join(self.root, "ism", "summary.csv")
        with open(os.path.join(nf.REPO, "ism", "summary.csv"), newline="") as f:
            earlier = "".join(f.readlines()[:6])
        with open(spath, "w", newline="") as f:
            f.write(earlier)
        self.run_capture(nf.feed(valid="2026-11-29T11:00:00.000Z"))
        with open(spath, newline="") as f:
            after = f.read()
        self.assertTrue(after.startswith(earlier), "earlier summary rows were changed or dropped")
        added = after[len(earlier):].split("\n")
        self.assertEqual(len(added), 2, "expected exactly one appended row")
        self.assertTrue(added[0].startswith("2026-11-29T11:00Z,"))
        self.assertEqual(after.count("valid_utc,"), 1, "the header was written twice")
        self.assertNotIn("\r", after)

    def write_summary(self, rows):
        mod = nf.load_capture(self.root, {})
        cols = len(["valid_utc", "captured_utc", "global_max_s4", "global_max_sigma_phi",
                    "n_s4_mod", "n_s4_sev", "n_sp_mod", "n_sp_sev"]) + 2 * len(mod.REGIONS)
        os.makedirs(os.path.join(self.root, "ism"), exist_ok=True)
        spath = os.path.join(self.root, "ism", "summary.csv")
        text = ",".join(f"c{i}" for i in range(cols)) + "\n"
        text += "".join(",".join([valid, captured] + [mark] * (cols - 2)) + "\n" for valid, captured, mark in rows)
        with open(spath, "w", newline="") as f:
            f.write(text)
        return spath, text

    def test_capturing_a_new_hour_drops_the_later_row_of_an_hour_listed_twice(self):
        # Two machines captured 03:00 and 05:00; the union merge kept both rows of each. The first capture stays,
        # wherever it sits in the file, and every other row keeps its place.
        spath, _ = self.write_summary([
            ("2026-11-27T02:00Z", "2026-11-27T04:10Z", "0.1"),
            ("2026-11-27T03:00Z", "2026-11-27T05:15Z", "0.2"),
            ("2026-11-27T03:00Z", "2026-11-27T04:57Z", "0.2"),
            ("2026-11-27T04:00Z", "2026-11-27T06:15Z", "0.3"),
            ("2026-11-27T05:00Z", "2026-11-27T06:58Z", "0.4"),
            ("2026-11-27T05:00Z", "2026-11-27T07:15Z", "0.4"),
        ])
        _, out = self.run_capture(nf.feed())
        self.assertIn("dropped 2 later-captured row(s)", out)
        rows = summary_rows(self.root)[1:]
        self.assertEqual([(r[0], r[1]) for r in rows[:4]], [
            ("2026-11-27T02:00Z", "2026-11-27T04:10Z"), ("2026-11-27T03:00Z", "2026-11-27T04:57Z"),
            ("2026-11-27T04:00Z", "2026-11-27T06:15Z"), ("2026-11-27T05:00Z", "2026-11-27T06:58Z")])
        self.assertEqual([r[0] for r in rows[4:]], ["2026-11-29T10:00Z"])
        with open(spath, newline="") as f:
            text = f.read()
        self.assertNotIn("\r", text)
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))
        self.assertFalse(os.path.exists(spath + ".tmp"))

    def test_summary_without_repeats_is_only_appended_to(self):
        spath, before = self.write_summary([
            ("2026-11-27T02:00Z", "2026-11-27T04:10Z", "0.1"), ("2026-11-27T03:00Z", "2026-11-27T04:57Z", "0.2")])
        _, out = self.run_capture(nf.feed())
        self.assertNotIn("dropped", out)
        with open(spath, newline="") as f:
            self.assertTrue(f.read().startswith(before))

    def test_a_run_that_captures_nothing_leaves_repeats_alone(self):
        # An hour already stored ends the run before anything is written, the summary included.
        self.run_capture(nf.feed())
        spath = os.path.join(self.root, "ism", "summary.csv")
        with open(spath, newline="") as f:
            row = f.read().split("\n")[1]
        with open(spath, "a", newline="\n") as f:
            f.write(row + "\n")
        with open(spath, newline="") as f:
            before = f.read()
        self.run_capture(nf.feed())
        with open(spath, newline="") as f:
            self.assertEqual(f.read(), before)

    def test_two_hours_give_two_rows_and_two_files(self):
        self.run_capture(nf.feed(valid="2026-11-29T10:00:00.000Z"))
        self.run_capture(nf.feed(valid="2026-11-29T11:00:00.000Z"))
        rows = summary_rows(self.root)
        self.assertEqual([r[0] for r in rows[1:]], ["2026-11-29T10:00Z", "2026-11-29T11:00Z"])
        self.assertTrue(os.path.exists(hour_path(self.root, "20261129T10")))
        self.assertTrue(os.path.exists(hour_path(self.root, "20261129T11")))

    def test_hour_file_is_byte_identical_across_captures(self):
        other = tempfile.mkdtemp(prefix="ism-test-")
        self.addCleanup(shutil.rmtree, other, True)
        self.run_capture(nf.feed())
        self.run_capture(nf.feed(), root=other)
        with open(hour_path(self.root), "rb") as a, open(hour_path(other), "rb") as b:
            self.assertEqual(a.read(), b.read(), "two captures of the same hour wrote different bytes")


class BadUpstreamTests(CaptureCase):
    def assertCaptureFails(self, responses, exc=SystemExit):
        with self.assertRaises(exc):
            self.run_capture(responses)
        self.assertNothingWritten()

    def test_empty_response_fails(self):
        r = nf.feed()
        r["s4"] = ""
        self.assertCaptureFails(r)

    def test_error_page_instead_of_xml_fails(self):
        r = nf.feed()
        r["tec"] = "<html><body><h1>503 Service Unavailable</h1></body></html>"
        self.assertCaptureFails(r)

    def test_truncated_feed_fails(self):
        r = nf.feed()
        r["sigma_phi"] = nf.nowcast_xml("sigma_phi", cells=nf.grid_cells()[:9999])
        self.assertCaptureFails(r)

    def test_products_on_different_grid_orders_fail(self):
        r = nf.feed()
        r["tec"] = nf.nowcast_xml("tec", cells=list(reversed(nf.grid_cells())))
        self.assertCaptureFails(r)

    def test_non_numeric_value_fails(self):
        def value(name, i):
            return ("n/a", "0.1") if name == "s4" and i == 17 else nf.default_value(name, i)
        self.assertCaptureFails(nf.feed(value=value), ValueError)

    def test_nan_value_fails_before_the_hour_file_is_written(self):
        def value(name, i):
            return ("NaN", "0.1") if name == "tec" and i == 3 else nf.default_value(name, i)
        self.assertCaptureFails(nf.feed(value=value), ValueError)

    def test_out_of_range_value_fails_before_anything_is_written(self):
        # S4 of 12 is outside the bounds tests/test_committed_data.py holds the archive to, so it must never be stored.
        def value(name, i):
            return (12.0, 0.05) if name == "s4" and i == 42 else nf.default_value(name, i)
        with self.assertRaises(SystemExit) as cm:
            self.run_capture(nf.feed(value=value))
        self.assertIn("out of range", str(cm.exception))
        self.assertNothingWritten()
        self.assertFalse(os.path.exists(os.path.join(self.root, "ism", "grid.csv")), "grid.csv written before the check")

    def test_out_of_range_error_fails(self):
        def value(name, i):
            return (20.0, -3.0) if name == "tec" and i == 5 else nf.default_value(name, i)
        self.assertCaptureFails(nf.feed(value=value))

    def test_values_at_the_bounds_are_captured(self):
        def value(name, i):
            if name == "s4" and i == 0:
                return (10.0, 0.0)
            if name == "tec" and i == 0:
                return (-200.0, 1000.0)
            return nf.default_value(name, i)
        self.run_capture(nf.feed(value=value))
        first = read_hour(hour_path(self.root)).split("\n")[1].split(",")
        self.assertEqual((first[0], first[1], first[4], first[5]), ("10000", "0", "-200", "1000"))

    def test_unparseable_valid_time_fails(self):
        self.assertCaptureFails(nf.feed(valid="not-a-time"), ValueError)

    def test_fetch_retries_three_times_then_stops(self):
        mod = nf.load_capture(self.root, {})
        with mock.patch.object(mod.urllib.request, "urlopen", side_effect=OSError("network unreachable")) as urlopen:
            with self.assertRaises(SystemExit) as cm:
                mod.real_fetch("s4")
        self.assertEqual(urlopen.call_count, 3)
        self.assertIn("fetch s4 failed", str(cm.exception))


class ArchiveConsistencyTests(CaptureCase):
    """Inputs that would leave the archive inconsistent if captured; each must stop the capture."""

    def test_feed_with_fewer_cells_than_grid_csv_fails(self):
        # ism/grid.csv defines 10,295 rows per hour file; a feed of 10,000 cells passes the 10,000-cell floor but its
        # rows would no longer line up with grid.csv, so it is checked against grid.csv's cell count.
        self.run_capture(nf.feed(valid="2026-11-29T09:00:00.000Z"))
        r = nf.feed()
        for n in nf.PRODUCTS:
            r[n] = nf.nowcast_xml(n, cells=nf.grid_cells()[:10000])
        with self.assertRaises(SystemExit) as cm:
            self.run_capture(r)
        self.assertIn("grid.csv", str(cm.exception))
        self.assertFalse(os.path.exists(hour_path(self.root)), "a short hour was written")

    def test_products_with_different_valid_times_fail(self):
        r = nf.feed()
        r["tec"] = nf.nowcast_xml("tec", valid="2026-11-29T11:00:00.000Z")
        with self.assertRaises(SystemExit) as cm:
            self.run_capture(r)
        self.assertIn("mixed valid times", str(cm.exception))
        self.assertNothingWritten()

    def test_failure_while_summarising_leaves_no_hour_without_a_summary_row(self):
        # An hour file without its summary row would never get one: later runs skip the hour as already captured.
        # Here a region box with no cells makes the summary fail.
        mod = nf.load_capture(self.root, nf.feed())
        mod.REGIONS = {"empty": (100, 101, 500, 501)}
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):
                mod.main()
        has_file = os.path.exists(hour_path(self.root))
        has_row = any(r and r[0] == "2026-11-29T10:00Z" for r in summary_rows(self.root))
        self.assertEqual(has_file, has_row, "hour file and summary row disagree")

    def test_failure_appending_the_summary_removes_the_hour_file(self):
        mod = nf.load_capture(self.root, nf.feed())
        real_open = open

        def failing_open(path, mode="r", *a, **kw):
            if os.path.basename(path) == "summary.csv" and "a" in mode:
                raise OSError("disk full")
            return real_open(path, mode, *a, **kw)

        with mock.patch("builtins.open", failing_open), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(OSError):
                mod.main()
        self.assertFalse(os.path.exists(hour_path(self.root)), "hour file left without its summary row")
        self.assertEqual(summary_rows(self.root), [])

    def test_clock_earlier_than_the_valid_time_fails(self):
        # A capture machine whose clock runs behind would record captured_utc before valid_utc.
        with self.assertRaises(SystemExit) as cm:
            self.run_capture(nf.feed(), now=CLOCK - dt.timedelta(days=2))
        self.assertIn("earlier than valid time", str(cm.exception))
        self.assertNothingWritten()

    def test_captured_utc_is_not_before_valid_utc(self):
        self.run_capture(nf.feed())
        head, row = summary_rows(self.root)
        r = dict(zip(head, row))
        self.assertGreaterEqual(r["captured_utc"], r["valid_utc"])


class StaleSourceTests(CaptureCase):
    """ESA serves only its newest hour. When that hour is already stored there is nothing to do, which is normal
    between postings; when it is also many hours old the source has stopped updating and the run must fail."""

    VALID = dt.datetime(2026, 11, 29, 10, 0, tzinfo=dt.timezone.utc)

    def after(self, hours):
        return self.VALID + dt.timedelta(hours=hours)

    def test_stored_hour_within_the_limit_is_a_quiet_no_op(self):
        mod, _ = self.run_capture(nf.feed())
        _, out = self.run_capture(nf.feed(), now=self.after(mod.STALE_HOURS))
        self.assertIn("already captured", out)

    def test_stored_hour_past_the_limit_fails_and_changes_nothing(self):
        mod, _ = self.run_capture(nf.feed())
        with open(hour_path(self.root), "rb") as f:
            first = f.read()
        rows = summary_rows(self.root)
        with self.assertRaises(SystemExit) as cm:
            self.run_capture(nf.feed(), now=self.after(mod.STALE_HOURS + 0.5))
        self.assertIn("stale source", str(cm.exception))
        self.assertIn("2026-11-29T10:00Z", str(cm.exception))
        self.assertNotIn(cm.exception.code, (0, None), "a stale source must give a non-zero exit status")
        self.assertEqual(summary_rows(self.root), rows)
        with open(hour_path(self.root), "rb") as f:
            self.assertEqual(f.read(), first)

    def test_the_daily_gap_does_not_count_as_stale(self):
        # No nowcast valid 18:00-23:00 UTC is posted, so the 17:00 hour stays on offer until the 00:00 nowcast
        # arrives at about 02:25 the next day.
        feed = nf.feed(valid="2026-11-29T17:00:00.000Z")
        self.run_capture(feed, now=dt.datetime(2026, 11, 29, 19, 25, tzinfo=dt.timezone.utc))
        _, out = self.run_capture(feed, now=dt.datetime(2026, 11, 30, 2, 26, tzinfo=dt.timezone.utc))
        self.assertIn("already captured", out)

    def test_old_hour_not_yet_stored_is_captured_then_the_next_run_fails(self):
        # After a break in capturing, an old hour that is still on offer is new to the archive and is kept.
        late = self.after(30)
        _, out = self.run_capture(nf.feed(), now=late)
        self.assertIn("captured", out)
        self.assertTrue(os.path.exists(hour_path(self.root)))
        self.assertEqual(len(summary_rows(self.root)), 2)
        with self.assertRaises(SystemExit) as cm:
            self.run_capture(nf.feed(), now=late + dt.timedelta(minutes=30))
        self.assertIn("stale source", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
