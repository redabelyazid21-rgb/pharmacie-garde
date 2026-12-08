from pharmacie_garde.collectors.base import ScheduledHTMLCollector


class Tanger24hCollector(ScheduledHTMLCollector):
    """Collect 24h and night assignments from Tanger continuous-duty listings."""

    def _supports(self, source) -> bool:
        return source.collector == "tanger_24h"

    def collect(self, today):
        return [
            record for record in super().collect(today)
            if record.duty_type in ("24h", "night")
        ]
