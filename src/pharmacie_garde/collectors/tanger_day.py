from pharmacie_garde.collectors.base import ScheduledHTMLCollector


class TangerDayCollector(ScheduledHTMLCollector):
    """Collect daytime assignments without replacing 24h/night records."""

    def _supports(self, source) -> bool:
        return source.collector == "tanger_day"

    def collect(self, today):
        return [
            record for record in super().collect(today)
            if record.duty_type in ("day", "weekend")
        ]
