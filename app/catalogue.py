"""In-memory restaurant and dish catalogue with Haversine ETA calculation."""

import json
import math
from pathlib import Path
from typing import Optional

from app.config import get_settings
from app.models import Dish, Restaurant

# Documented fixed city-centre coordinates for city-only profiles (e.g. eval tokens)
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return great-circle distance in kilometres between two coordinates."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def compute_travel_minutes(
    user_lat: float,
    user_lng: float,
    rest_lat: float,
    rest_lng: float,
    speed_kmh: float = 25.0,
) -> int:
    """Compute travel time in whole minutes (rounded up) at 25 km/h."""
    dist_km = haversine_km(user_lat, user_lng, rest_lat, rest_lng)
    return max(1, math.ceil((dist_km * 60.0) / speed_kmh))


def resolve_city_coords(city: str, lat: Optional[float], lng: Optional[float]) -> tuple[float, float, bool]:
    """Return (lat, lng, is_estimate). Falls back to documented city centre when missing."""
    if lat is not None and lng is not None:
        return lat, lng, False
    key = city.strip().lower()
    if key in CITY_CENTRES:
        c_lat, c_lng = CITY_CENTRES[key]
        return c_lat, c_lng, True
    # Default fallback to Bengaluru if unknown city
    return CITY_CENTRES["bengaluru"][0], CITY_CENTRES["bengaluru"][1], True


class Catalogue:
    """Read-only in-memory index of restaurants and dishes."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        settings = get_settings()
        self.data_dir = data_dir or settings.data_dir
        self.restaurants: dict[str, Restaurant] = {}
        self.dishes: dict[str, Dish] = {}
        self.dishes_by_restaurant: dict[str, list[Dish]] = {}
        self.restaurants_by_city: dict[str, list[Restaurant]] = {}
        self._load()

    def _load(self) -> None:
        rest_path = self.data_dir / "restaurants.json"
        dish_path = self.data_dir / "dishes.json"

        raw_restaurants = json.loads(rest_path.read_text(encoding="utf-8"))
        raw_dishes = json.loads(dish_path.read_text(encoding="utf-8"))

        for row in raw_restaurants:
            rest = Restaurant(**row)
            if rest.id in self.restaurants:
                raise ValueError(f"Duplicate restaurant id: {rest.id}")
            self.restaurants[rest.id] = rest
            self.dishes_by_restaurant[rest.id] = []
            city_key = rest.city.strip().lower()
            self.restaurants_by_city.setdefault(city_key, []).append(rest)

        for row in raw_dishes:
            dish = Dish(**row)
            if dish.id in self.dishes:
                raise ValueError(f"Duplicate dish id: {dish.id}")
            if dish.restaurant_id not in self.restaurants:
                raise ValueError(f"Dish {dish.id} references unknown restaurant {dish.restaurant_id}")
            self.dishes[dish.id] = dish
            self.dishes_by_restaurant[dish.restaurant_id].append(dish)

    def get_restaurant(self, restaurant_id: str) -> Optional[Restaurant]:
        return self.restaurants.get(restaurant_id)

    def get_dish(self, dish_id: str) -> Optional[Dish]:
        return self.dishes.get(dish_id)

    def get_menu(self, restaurant_id: str) -> list[Dish]:
        return list(self.dishes_by_restaurant.get(restaurant_id, []))

    def list_cities(self) -> list[str]:
        return sorted({r.city for r in self.restaurants.values()})


_catalogue_instance: Optional[Catalogue] = None


def get_catalogue() -> Catalogue:
    global _catalogue_instance
    if _catalogue_instance is None:
        _catalogue_instance = Catalogue()
    return _catalogue_instance
