#!/usr/bin/env python3
"""Capture the ESA SWE / CLS ISM worldwide ionospheric nowcast (S4, sigma-phi, TEC) once per valid hour.

ESA publishes only the current nowcast; there is no archive, so this job builds one.
Output (one file per valid hour, skipped if already captured):
  ism/YYYY/MM/ism_YYYYMMDDTHHZ.csv.gz  columns: s4, s4_err, sigma_phi, sigma_phi_err, tec, tec_err
  Integers: S4 and sigma-phi (rad) x 1000, their errors x 100; TEC and its error in whole TECU. Rows follow ism/grid.csv
  (lon, lat; 2.5 deg; 145 x 71 = 10,295 cells).
  ism/summary.csv  one row per valid hour: per-region max S4 and sigma-phi, global max, ICAO GNSS
  exceedance counts (S4 >= 0.5 / 0.8, sigma-phi >= 0.4 / 0.7 rad). Two machines run this capture and the file
  merges by union, so an hour both recorded can arrive with two rows; each capture of a new hour first drops the
  later-captured row of any hour listed twice.
Exit status: 0 when an hour was captured or the hour on offer is already in the archive; 1 on any error, and when
the hour on offer is already in the archive and is more than STALE_HOURS old (the source has stopped updating).
Stdlib only. Usage: python capture/ism_capture.py [REPO_ROOT]
Data: (c) ESA. "Data provided by the European Space Agency (ESA) as part of its Space Safety Programme (S2P)".
"""
import gzip, os, re, sys, urllib.request, datetime as dt

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "https://swe.ssa.esa.int/assets/ism/ism_nowcast/"
PRODUCTS = [("s4", 1000, 100), ("sigma_phi", 1000, 100), ("tec", 1, 1)]  # (name, value scale, error scale)
# Sanity bounds on the stored integers, in hour-file column order (S4 and sigma-phi x 1000, errors x 100, TEC and its
# error in TECU), and on the summary's S4 and sigma-phi maxima. tests/test_committed_data.py checks the committed data
# against these same bounds.
BOUNDS = [(-1000, 10000), (0, 10000), (-1000, 10000), (0, 10000), (-200, 1000), (0, 1000)]
MAX_RANGE = (-1.0, 10.0)
# How old the hour on offer may be before the source counts as stuck. This archive holds no valid hour from 18:00 to
# 23:00 UTC, so every day the hour on offer stays at 17:00 until the 00:00 nowcast is posted at about 02:25 the next
# day, 9.4 hours later (measured on summary.csv, 7 Nov to 9 Dec 2026). 12 hours leaves room for a late posting.
STALE_HOURS = 12
REGIONS = {"centcom": (12, 42, 30, 65), "eucom": (35, 72, -25, 45), "africom": (-35, 35, -20, 50),
           "indopacom": (-10, 45, 95, 150), "northcom": (15, 50, -125, -65), "southcom": (-56, 15, -95, -30)}
REC = re.compile(r"<ns2:date>([^<]+)</ns2:date><ns2:stringValue>([^<]+)</ns2:stringValue><ns2:stringValue>([^<]+)"
                 r"</ns2:stringValue><ns2:stringValue>([^<]+)</ns2:stringValue><ns2:stringValue>([^<]+)</ns2:stringValue>")


def fetch(name):
    req = urllib.request.Request(BASE + f"{name}_nowcast_grid.xml", headers={"User-Agent": "noise-floor-data/1.0"})
    for attempt in range(3):
        try:
            return urllib.request.urlopen(req, timeout=120).read().decode("utf-8")
        except Exception as e:
            err = e
    raise SystemExit(f"fetch {name} failed: {err}")


def dedupe_summary(spath):
    """Keep one row per valid hour in summary.csv: the one captured first. Rows of other hours keep their order and
    bytes. Returns how many rows were dropped; the file is rewritten, through a temporary file, only when some were."""
    with open(spath, newline="") as f:
        lines = f.read().split("\n")
    head, rows = lines[0], [l for l in lines[1:] if l]
    keep = {}
    for row in rows:  # captured_utc is the second field; ISO times sort as text
        valid, captured = row.split(",", 2)[:2]
        if valid not in keep or captured < keep[valid].split(",", 2)[1]:
            keep[valid] = row
    if len(keep) == len(rows):
        return 0
    tmp = spath + ".tmp"
    with open(tmp, "w", newline="\n") as f:
        f.write("\n".join([head] + list(keep.values())) + "\n")
    os.replace(tmp, spath)
    return len(rows) - len(keep)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def main():
    grids, times, cells = {}, set(), None
    gpath = os.path.join(ROOT, "ism", "grid.csv")
    expected = None  # once grid.csv exists, every hour file must have exactly one row per grid.csv cell
    if os.path.exists(gpath):
        with open(gpath) as f: expected = sum(1 for line in f) - 1
    for j, (name, k, ke) in enumerate(PRODUCTS):
        recs = REC.findall(fetch(name))
        if len(recs) < 10000:
            raise SystemExit(f"{name}: only {len(recs)} cells")
        if expected is not None and len(recs) != expected:
            raise SystemExit(f"{name}: {len(recs)} cells, ism/grid.csv has {expected}")
        times |= {r[0] for r in recs}
        ll = [(r[1], r[2]) for r in recs]
        if cells is None: cells = ll
        elif ll != cells: raise SystemExit(f"{name}: grid order differs")
        grids[name] = [(float(r[3]), float(r[4])) for r in recs]
        (vlo, vhi), (elo, ehi) = BOUNDS[2 * j], BOUNDS[2 * j + 1]
        for (lon, lat), (v, e) in zip(ll, grids[name]):
            if not (vlo <= round(v * k) <= vhi and elo <= round(e * ke) <= ehi):
                raise SystemExit(f"{name}: value {v} or error {e} at {lon},{lat} is out of range")
    if len(times) != 1:
        raise SystemExit(f"mixed valid times across products: {sorted(times)}")
    vt = dt.datetime.strptime(min(times)[:19], "%Y-%m-%dT%H:%M:%S")
    # ESA posts a nowcast after its valid time, so a clock that reads earlier than vt is wrong; stop rather than
    # record a captured_utc before valid_utc
    now = utcnow()
    if now.replace(tzinfo=None) < vt:
        raise SystemExit(f"system clock {now:%Y-%m-%dT%H:%MZ} is earlier than valid time {vt:%Y-%m-%dT%H:%MZ}")
    os.makedirs(os.path.join(ROOT, "ism"), exist_ok=True)
    if not os.path.exists(gpath):
        with open(gpath, "w") as f: f.write("lon,lat\n" + "".join(f"{a},{b}\n" for a, b in cells))
    out = os.path.join(ROOT, "ism", f"{vt:%Y}", f"{vt:%m}", f"ism_{vt:%Y%m%dT%H}Z.csv.gz")
    if os.path.exists(out):
        # Nothing new is normal between postings. An hour on offer that is this old and already stored means the
        # source has stopped updating: exit non-zero so the run shows as failed. (An old hour that is not yet stored
        # is still captured below, and the next run reports the stall.)
        age = (now.replace(tzinfo=None) - vt).total_seconds() / 3600
        if age > STALE_HOURS:
            raise SystemExit(f"stale source: the newest hour on offer is {vt:%Y-%m-%dT%H:%MZ}, {age:.1f} hours old "
                             f"(limit {STALE_HOURS}) and already captured; nothing new to store")
        print("already captured", vt); return
    lines = ["s4,s4_err,sigma_phi,sigma_phi_err,tec,tec_err"]
    for i in range(len(cells)):
        row = []
        for name, k, ke in PRODUCTS:
            v, e = grids[name][i]; row += [str(int(round(v * k))), str(int(round(e * ke)))]
        lines.append(",".join(row))
    # bytes, not text mode: LF on every OS, and mtime 0 so two machines capturing the same hour write identical files
    data = gzip.compress(("\n".join(lines) + "\n").encode(), compresslevel=9, mtime=0)
    # summary, built before anything is written so an error here leaves neither the hour file nor its row
    lon = [float(a) for a, _ in cells]; lat = [float(b) for _, b in cells]
    s4 = [v for v, _ in grids["s4"]]; sp = [v for v, _ in grids["sigma_phi"]]
    cols = ["valid_utc", "captured_utc", "global_max_s4", "global_max_sigma_phi",
            "n_s4_mod", "n_s4_sev", "n_sp_mod", "n_sp_sev"] + [f"{r}_max_{p}" for r in REGIONS for p in ("s4", "sigma_phi")]
    vals = [f"{vt:%Y-%m-%dT%H:%MZ}", now.strftime("%Y-%m-%dT%H:%MZ"),
            f"{max(s4):.3f}", f"{max(sp):.3f}", sum(v >= 0.5 for v in s4), sum(v >= 0.8 for v in s4),
            sum(v >= 0.4 for v in sp), sum(v >= 0.7 for v in sp)]
    for r, (a, b, c, d) in REGIONS.items():
        idx = [i for i in range(len(cells)) if a <= lat[i] <= b and c <= lon[i] <= d]
        vals += [f"{max(s4[i] for i in idx):.3f}", f"{max(sp[i] for i in idx):.3f}"]
    if not all(MAX_RANGE[0] <= float(x) <= MAX_RANGE[1] for x in vals[2:4] + vals[8:]):
        raise SystemExit("a summary max value is out of range")
    spath = os.path.join(ROOT, "ism", "summary.csv")
    new = not os.path.exists(spath)
    dropped = 0 if new else dedupe_summary(spath)  # before the hour is written, so an error here leaves nothing behind
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f: f.write(data)
    try:  # a later run skips an hour whose file exists, so the file must not outlive a failed summary append
        with open(spath, "a", newline="\n") as f:
            f.write((",".join(cols) + "\n" if new else "") + ",".join(str(v) for v in vals) + "\n")
    except BaseException:
        os.remove(out); raise
    print("captured", vt, os.path.getsize(out), "bytes; global max S4", vals[2], "sigma-phi", vals[3])
    if dropped:
        print("summary: dropped", dropped, "later-captured row(s) of hours listed twice")


if __name__ == "__main__":
    main()
