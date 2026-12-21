"""Constants: holiday table completeness, Thai timezone, commission hurdles."""
import datetime
import unittest

from tfex_common import constants as C


class TestHolidayTable(unittest.TestCase):

    def test_2026_has_21_holidays_including_oct_16_and_dec_16(self):
        # 2026-10-16 was missing from tfex-quant-analytics before the 2026-11-22 review;
        # 2026-12-16 is a special SET holiday.
        y2026 = sorted(h for h in C.SET_HOLIDAYS if h.startswith("2026"))
        self.assertEqual(len(y2026), 21)
        self.assertIn("2026-10-16", C.SET_HOLIDAYS)
        self.assertIn("2026-12-16", C.SET_HOLIDAYS)

    def test_other_years_have_expected_counts(self):
        self.assertEqual(len([h for h in C.SET_HOLIDAYS if h.startswith("2027")]), 18)
        self.assertEqual(len([h for h in C.SET_HOLIDAYS if h.startswith("2028")]), 15)

    def test_all_entries_are_weekdays(self):
        for h in C.SET_HOLIDAYS:
            self.assertLess(datetime.date.fromisoformat(h).weekday(), 5, f"{h} is a weekend")

    def test_weekends_are_not_listed(self):
        for h in C.SET_HOLIDAYS:
            d = datetime.date.fromisoformat(h)
            self.assertNotIn(d.weekday(), (5, 6), f"{h} falls on a weekend")


class TestTimeAndCommission(unittest.TestCase):

    def test_bkk_is_utc_plus_7(self):
        self.assertEqual(C.BKK_TZ.utcoffset(None), datetime.timedelta(hours=7))

    def test_commission_hurdles(self):
        self.assertAlmostEqual(C.COMMISSION_PER_LEG_PTS, 0.20, places=6)
        self.assertAlmostEqual(C.COMMISSION_2LEG_PTS, 0.40, places=6)
        self.assertAlmostEqual(C.COMMISSION_3LEG_PTS, 0.60, places=6)
        self.assertAlmostEqual(C.COMMISSION_4LEG_PTS, 0.80, places=6)

    def test_contract_multiplier_is_200_thb_per_point(self):
        self.assertEqual(C.CONTRACT_MULTIPLIER, 200.0)

    def test_empty_fee_per_side_env_uses_default(self):
        self.assertEqual(C._parse_fee_per_side(""), 20.0)
        self.assertEqual(C._parse_fee_per_side("   "), 20.0)
        self.assertEqual(C._parse_fee_per_side("25"), 25.0)
        for bad in ("-1", "nan", "inf", "abc"):
            with self.assertRaises(ValueError):
                C._parse_fee_per_side(bad)

    def test_package_imports_without_requests(self):
        import subprocess
        import sys

        code = (
            "import sys; sys.modules['requests'] = None; "
            "import tfex_common; "
            "from tfex_common import calendar, constants, thor, report, levels; "
            "assert constants.CONTRACT_MULTIPLIER == 200.0"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
