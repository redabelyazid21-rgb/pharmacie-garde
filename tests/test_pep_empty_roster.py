from __future__ import annotations

import unittest
from datetime import date, timedelta
from pathlib import Path

from pharmacie_garde.collectors.base import SourceConfig, parse_schedule_html


class PharmacieEnPermanenceEmptyRosterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (Path(__file__).parent / "fixtures" / "pep_empty_roster.html").read_text(encoding="utf-8")
        cls.today = date(2026, 12, 16)
        cls.source = SourceConfig(
            source_id="pharmacie-en-permanence-tanger",
            domain="pharmacieenpermanence.ma",
            city_slug="tanger",
            collector="html",
            url="https://tanger.pharmacieenpermanence.ma/",
            enabled=True,
            allow_undated_if_changed=True,
        )

    def parse(self):
        return parse_schedule_html(
            self.html,
            self.source,
            self.today,
            previous_feed_date=self.today - timedelta(days=1),
            previous_pharmacy_names={"pharmacie anas"},
        )

    def test_live_ssr_empty_state_is_not_silently_accepted(self):
        with self.assertRaisesRegex(ValueError, "server-rendered empty state"):
            self.parse()

    def test_empty_state_never_creates_pharmacy_records(self):
        with self.assertRaisesRegex(ValueError, "no current pharmacy entries"):
            self.parse()

    def test_empty_state_is_identified_without_a_previous_day_baseline(self):
        with self.assertRaisesRegex(ValueError, "server-rendered empty state"):
            parse_schedule_html(self.html, self.source, self.today)


if __name__ == "__main__":
    unittest.main()
