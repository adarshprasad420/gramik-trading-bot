"""Distance between district clusters. Vendors do not have GPS coordinates."""

from math import asin, cos, radians, sin, sqrt

from app.database.models import Cluster


def distance_km(origin: Cluster, destination: Cluster) -> float:
    if origin.id == destination.id:
        return 0.0
    return haversine_km(
        float(origin.latitude),
        float(origin.longitude),
        float(destination.latitude),
        float(destination.longitude),
    )


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_km = 6371.0
    phi1, phi2 = radians(lat1), radians(lat2)
    delta_phi = radians(lat2 - lat1)
    delta_lambda = radians(lon2 - lon1)
    a = sin(delta_phi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(delta_lambda / 2) ** 2
    return 2 * radius_km * asin(sqrt(a))
