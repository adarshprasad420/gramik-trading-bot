"""Runtime settings loaded from the environment, with local defaults."""

import os
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT_DIR / "data"
DEFAULT_DB_PATH = DATA_DIR / "gramik.db"

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DEFAULT_DB_PATH}")
LISTING_TTL_DAYS = int(os.getenv("LISTING_TTL_DAYS", "7"))

# A listing is flagged when its ₹/kg is outside this band of the cluster median.
OUTLIER_LOW_RATIO = Decimal(os.getenv("OUTLIER_LOW_RATIO", "0.75"))
OUTLIER_HIGH_RATIO = Decimal(os.getenv("OUTLIER_HIGH_RATIO", "1.25"))
MIN_PEER_LISTINGS = int(os.getenv("MIN_PEER_LISTINGS", "2"))

# Offers are ranked by landed cost: price plus road freight to the buyer.
# About ₹4 per tonne-km by truck, i.e. ₹0.004 per kg per km (₹0.20 per 50 kg bag per km).
FREIGHT_RS_PER_KG_KM = Decimal(os.getenv("FREIGHT_RS_PER_KG_KM", "0.004"))

# Who hears about a change. Sellers within this distance compete for the same buyers
# (Lucknow to Barabanki is 26 km). A buyer who asked for a product stays on its list for
# 24 hours, which is also WhatsApp's free-reply window.
ALERT_RADIUS_KM = float(os.getenv("ALERT_RADIUS_KM", "50"))
INTEREST_HOURS = int(os.getenv("INTEREST_HOURS", "24"))
# At most one alert per person per product in this many seconds. 0 = off, so the demo shows
# every alert; on WhatsApp this would be minutes, with the changes in between sent as one.
ALERT_COOLDOWN_SECONDS = int(os.getenv("ALERT_COOLDOWN_SECONDS", "0"))

# The reader calls this before any listing or order code. Empty key means rules only.
LLM_API_KEY = os.getenv("GRAMIK_LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
LLM_BASE_URL = os.getenv("GRAMIK_LLM_BASE_URL", "https://api.openai.com/v1")
LLM_MODEL = os.getenv("GRAMIK_LLM_MODEL", "gpt-4o-mini")
