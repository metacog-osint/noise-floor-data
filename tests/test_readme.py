"""The README's statements about the capture must match capture/ism_capture.py: the region boxes behind the
summary's per-region columns, and the age at which a stuck source fails a run.
Run: python -m unittest discover -s tests -v
"""
import os
import re
import unittest

import nowcast_fixture as nf

ROW = re.compile(r"^\| `(\w+)` \| (-?\d+) \| (-?\d+) \| (-?\d+) \| (-?\d+) \|$", re.M)


class ReadmeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(nf.REPO, "README.md"), encoding="utf-8") as f:
            cls.text = f.read()
        cls.capture = nf.load_capture(nf.REPO, {})

    def test_region_table_gives_the_boxes_the_capture_uses(self):
        # capture REGIONS: name -> (south, north, west, east) in degrees
        table = {m[1]: tuple(int(x) for x in m.groups()[1:]) for m in ROW.finditer(self.text)}
        self.assertEqual(table, dict(self.capture.REGIONS))
        self.assertEqual(list(table), list(self.capture.REGIONS), "regions are listed in another order than the columns")

    def test_stale_limit_in_the_readme_is_the_capture_limit(self):
        m = re.search(r"already stored and more than (\d+) hours old", self.text)
        self.assertIsNotNone(m, "the README no longer says when a stuck source fails a run")
        self.assertEqual(int(m[1]), self.capture.STALE_HOURS)


if __name__ == "__main__":
    unittest.main()
