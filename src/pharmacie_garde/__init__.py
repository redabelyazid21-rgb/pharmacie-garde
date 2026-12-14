"""Automated Moroccan pharmacy duty feed producer."""

# Use the pinned IANA database package rather than a host OS timezone database.
# This keeps Africa/Casablanca consistent across Windows and Linux runners.
from zoneinfo import reset_tzpath

reset_tzpath([])

__version__ = "1.0.0"
