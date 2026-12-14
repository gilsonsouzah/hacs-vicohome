"""Constants for the VicoHome integration."""

from datetime import timedelta

DOMAIN = "vicohome"

CONF_REGION = "region"
CONF_TURN_URLS = "turn_urls"
CONF_TURN_SECRET = "turn_secret"
REGIONS = {
    "US": "https://api-us.vicohome.io",
    "EU": "https://api-eu.vicohome.io",
}

SCAN_INTERVAL = timedelta(seconds=60)
# A new cloud event keeps the motion sensor on for this long; must exceed SCAN_INTERVAL.
MOTION_WINDOW = timedelta(seconds=90)
EVENT_LOOKBACK = timedelta(hours=24)

# Battery cameras lock up (even for the official app) when woken in a tight loop, so each
# camera is woken at most once per LIVE_COOLDOWN; LIVE_MAX caps a forgotten open viewer.
LIVE_COOLDOWN = timedelta(seconds=20)
LIVE_MAX = timedelta(minutes=5)
TURN_CREDENTIAL_TTL = timedelta(hours=12)
