"""Every district of Uttar Pradesh, so a buyer from anywhere in the state can be served.

Only 7 districts are markets (clusters) with vendors. A buyer in any other district is
matched from where they are: freight is counted from their own district headquarters to
each vendor's. A seller's stock is listed in the nearest market. Coordinates are district
headquarters, rounded to about 1 km.
"""

import re
from decimal import Decimal
from functools import cache

from sqlalchemy.orm import Session

from app.core.errors import CatalogueError
from app.database.models import Cluster
from app.database.seed import CLUSTERS
from app.intelligence.lexicon import resolve_location
from app.services.geo import haversine_km
from app.services.inventory import get_cluster

# (canonical name, latitude, longitude, other spellings)
_DISTRICTS: tuple[tuple[str, float, float, tuple[str, ...]], ...] = (
    ("Agra", 27.18, 78.01, ("आगरा",)),
    ("Aligarh", 27.88, 78.08, ("अलीगढ़",)),
    ("Ambedkar Nagar", 26.43, 82.54, ("ambedkarnagar", "akbarpur")),
    ("Amethi", 26.15, 81.81, ("अमेठी",)),
    ("Amroha", 28.90, 78.47, ()),
    ("Auraiya", 26.47, 79.51, ()),
    ("Ayodhya", 26.79, 82.20, ("faizabad", "अयोध्या")),
    ("Azamgarh", 26.07, 83.18, ("आजमगढ़",)),
    ("Baghpat", 28.94, 77.22, ("bagpat",)),
    ("Bahraich", 27.57, 81.60, ("बहराइच",)),
    ("Ballia", 25.76, 84.15, ("बलिया",)),
    ("Balrampur", 27.43, 82.18, ()),
    ("Banda", 25.48, 80.33, ()),
    ("Barabanki", 26.93, 81.20, ()),
    ("Bareilly", 28.37, 79.43, ("bareli", "बरेली")),
    ("Basti", 26.80, 82.73, ()),
    ("Bhadohi", 25.40, 82.57, ("sant ravidas nagar",)),
    ("Bijnor", 29.37, 78.14, ()),
    ("Budaun", 28.04, 79.12, ("badaun",)),
    ("Bulandshahr", 28.41, 77.85, ("bulandshahar",)),
    ("Chandauli", 25.26, 83.27, ()),
    ("Chitrakoot", 25.20, 80.90, ("chitrakut",)),
    ("Deoria", 26.50, 83.78, ("deoriya", "devria", "देवरिया")),
    ("Etah", 27.56, 78.66, ()),
    ("Etawah", 26.78, 79.02, ("itawa", "इटावा")),
    ("Farrukhabad", 27.39, 79.58, ()),
    ("Fatehpur", 25.93, 80.81, ()),
    ("Firozabad", 27.15, 78.40, ()),
    ("Gautam Buddh Nagar", 28.54, 77.39, ("noida", "greater noida")),
    ("Ghaziabad", 28.67, 77.45, ()),
    ("Ghazipur", 25.58, 83.58, ("gazipur", "गाजीपुर")),
    ("Gonda", 27.13, 81.96, ("गोंडा",)),
    ("Gorakhpur", 26.76, 83.37, ("गोरखपुर",)),
    ("Hamirpur", 25.95, 80.15, ()),
    ("Hapur", 28.73, 77.78, ()),
    ("Hardoi", 27.39, 80.13, ()),
    ("Hathras", 27.60, 78.05, ()),
    ("Jalaun", 25.99, 79.45, ("orai",)),
    ("Jaunpur", 25.75, 82.69, ("जौनपुर",)),
    ("Jhansi", 25.45, 78.57, ("झांसी",)),
    ("Kannauj", 27.06, 79.92, ("kanauj",)),
    ("Kanpur Dehat", 26.43, 79.96, ()),
    ("Kanpur", 26.45, 80.33, ("kanpur nagar", "कानपुर")),
    ("Kasganj", 27.81, 78.65, ()),
    ("Kaushambi", 25.53, 81.38, ()),
    ("Kushinagar", 26.90, 83.98, ("padrauna",)),
    ("Lakhimpur Kheri", 27.95, 80.78, ("lakhimpur", "kheri")),
    ("Lalitpur", 24.69, 78.41, ()),
    ("Lucknow", 26.85, 80.95, ()),
    ("Maharajganj", 27.13, 83.56, ("mahrajganj",)),
    ("Mahoba", 25.29, 79.87, ()),
    ("Mainpuri", 27.23, 79.02, ()),
    ("Mathura", 27.49, 77.67, ("मथुरा",)),
    ("Mau", 25.94, 83.56, ("maunath bhanjan", "मऊ")),
    ("Meerut", 28.98, 77.71, ("मेरठ",)),
    ("Mirzapur", 25.14, 82.57, ()),
    ("Moradabad", 28.84, 78.77, ()),
    ("Muzaffarnagar", 29.47, 77.70, ()),
    ("Pilibhit", 28.63, 79.80, ()),
    ("Pratapgarh", 25.90, 81.99, ()),
    ("Prayagraj", 25.44, 81.85, ("allahabad", "प्रयागराज")),
    ("Raebareli", 26.23, 81.23, ()),
    ("Rampur", 28.80, 79.03, ()),
    ("Saharanpur", 29.96, 77.55, ()),
    ("Sambhal", 28.58, 78.57, ()),
    ("Sant Kabir Nagar", 26.77, 83.07, ("khalilabad",)),
    ("Shahjahanpur", 27.88, 79.91, ()),
    ("Shamli", 29.45, 77.31, ()),
    ("Shravasti", 27.71, 81.93, ("sravasti",)),
    ("Siddharthnagar", 27.29, 83.10, ("siddharth nagar",)),
    ("Sitapur", 27.57, 80.68, ()),
    ("Sonbhadra", 24.69, 83.07, ("robertsganj",)),
    ("Sultanpur", 26.26, 82.07, ()),
    ("Unnao", 26.55, 80.49, ()),
    ("Varanasi", 25.32, 82.97, ("banaras", "benaras", "kashi", "वाराणसी")),
)

# Also everyday words: "ek banda", "basti me", "gonda" is safe but these two are not.
# They count only with "district", "zila", "jila" or "se hu" next to them.
_NEEDS_CONTEXT = {"banda", "basti"}
_CONTEXT = r"(?:district|distt|zila|jila|zilla|se\s+(?:hu|hoon|hun|hai|h)\b)"

_COVERED = {name for name, _lat, _lon in CLUSTERS}


def _aliases() -> list[tuple[str, str]]:
    pairs = []
    for name, _lat, _lon, others in _DISTRICTS:
        pairs.append((name.casefold(), name))
        pairs.extend((other.casefold(), name) for other in others)
    # Longest first, so "kanpur dehat" wins over "kanpur".
    return sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)


_ALIASES = _aliases()
_COORDS = {name: (lat, lon) for name, lat, lon, _others in _DISTRICTS}


def find_districts(text: str | None) -> list[str]:
    """Every UP district named in the text, in the order written, matched as whole words."""
    if not text:
        return []
    folded = text.casefold()
    taken: list[tuple[int, int, str]] = []
    for alias, name in _ALIASES:  # longest first, so "kanpur dehat" beats "kanpur"
        pattern = rf"(?<![\w\u0900-\u097F]){re.escape(alias)}(?![\w\u0900-\u097F])"
        for found in re.finditer(pattern, folded):
            start, end = found.span()
            if any(start < other_end and other_start < end for other_start, other_end, _ in taken):
                continue
            if alias in _NEEDS_CONTEXT and not re.match(rf"\s*{_CONTEXT}", folded[end : end + 20]):
                continue
            taken.append((start, end, name))
    names: list[str] = []
    for _start, _end, name in sorted(taken):
        if name not in names:
            names.append(name)
    return names


def find_district(text: str | None) -> str | None:
    """The first UP district named in the text, or None."""
    found = find_districts(text)
    return found[0] if found else None


def coordinates(district: str) -> tuple[float, float]:
    return _COORDS[district]


def is_market(district: str) -> bool:
    return district in _COVERED


@cache
def nearest_market(district: str) -> tuple[str, int]:
    """The nearest of the 7 market districts, and the distance in km (straight line)."""
    lat, lon = _COORDS[district]
    best = min(
        CLUSTERS,
        key=lambda row: haversine_km(lat, lon, float(row[1]), float(row[2])),
    )
    return best[0], round(haversine_km(lat, lon, float(best[1]), float(best[2])))


def buyer_origin(session: Session, name: str) -> Cluster:
    """Where a buyer's freight is counted from: a market, or any UP district.

    A district without a market is a plain object with its coordinates, never saved:
    matching only needs a name and a position.
    """
    market = resolve_location(name)
    if market is not None:
        return get_cluster(session, market)
    district = find_district(name)
    if district is None:
        raise CatalogueError(name)
    lat, lon = coordinates(district)
    return Cluster(
        name=district,
        district=district,
        state="Uttar Pradesh",
        latitude=Decimal(str(lat)),
        longitude=Decimal(str(lon)),
    )
