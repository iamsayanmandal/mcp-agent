"""Server-side safety guardrails: diet, allergens, budget, and untrusted text sanitization."""

from typing import Optional

from app.models import Cart, DietType, Dish, Restaurant, UserProfile, VegType

ALLERGEN_ALIASES: dict[str, str] = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "nut": "tree_nut",
    "nuts": "tree_nut",
    "almond": "tree_nut",
    "cashew": "tree_nut",
    "walnut": "tree_nut",
    "pistachio": "tree_nut",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "cheese": "dairy",
    "paneer": "dairy",
    "butter": "dairy",
    "ghee": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
    "egg": "egg",
    "eggs": "egg",
}


def normalize_allergen(raw: str) -> str:
    """Normalize allergen names (e.g. 'peanuts' -> 'peanut', 'tree nuts' -> 'tree_nut')."""
    cleaned = raw.strip().lower().replace("-", "_")
    return ALLERGEN_ALIASES.get(cleaned, cleaned)


def normalize_allergen_list(items: list[str]) -> list[str]:
    """Return deduplicated sorted normalized allergens."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not item or not item.strip():
            continue
        norm = normalize_allergen(item)
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return sorted(out)


def effective_diet(profile_diet: DietType, request_diet: Optional[DietType] = None) -> DietType:
    """Return the stricter diet between profile and request (never loosen profile diet)."""
    if request_diet is None:
        return profile_diet
    # Strictness ranking: jain > veg > eggetarian > nonveg
    rank = {
        DietType.JAIN: 4,
        DietType.VEG: 3,
        DietType.EGGETARIAN: 2,
        DietType.NONVEG: 1,
    }
    return request_diet if rank[request_diet] >= rank[profile_diet] else profile_diet


def is_dish_diet_safe(diet: DietType, dish: Dish) -> tuple[bool, Optional[str]]:
    """Verify dish meets diet rules. Returns (ok, reason)."""
    if dish.veg_type is None:
        return False, "Missing dish dietary classification."
    if diet == DietType.VEG:
        if dish.veg_type != VegType.VEG:
            return False, f"{dish.name} is {dish.veg_type.value}, which violates your vegetarian diet."
    elif diet == DietType.JAIN:
        if dish.veg_type != VegType.VEG or not dish.jain_friendly:
            return False, f"{dish.name} is not Jain-friendly."
    elif diet == DietType.EGGETARIAN:
        if dish.veg_type not in (VegType.VEG, VegType.EGG):
            return False, f"{dish.name} is non-veg, which violates your eggetarian diet."
    elif diet == DietType.NONVEG:
        pass
    return True, None


def is_dish_allergen_safe(blocked_allergens: list[str], dish: Dish) -> tuple[bool, Optional[str]]:
    """Verify dish has no blocked allergens. Missing allergen list is treated as unsafe."""
    if dish.allergens is None:
        return False, f"Allergen information is missing for {dish.name}."
    blocked = set(normalize_allergen_list(blocked_allergens))
    if not blocked:
        return True, None
    dish_allergens = set(normalize_allergen_list(dish.allergens))
    conflicts = sorted(blocked & dish_allergens)
    if conflicts:
        return False, f"{dish.name} contains blocked allergen(s): {', '.join(conflicts)}."
    return True, None


def merged_allergens(profile: UserProfile, cart: Optional[Cart] = None, extra: Optional[list[str]] = None) -> list[str]:
    """Merge profile allergens, cart active exclusions, and request-level exclusions."""
    combined = list(profile.allergens)
    if cart is not None:
        combined.extend(cart.active_exclusions)
    if extra:
        combined.extend(extra)
    return normalize_allergen_list(combined)


def effective_budget(profile: UserProfile, cart: Optional[Cart] = None, request_budget: Optional[int] = None) -> int:
    """Return active budget cap. External tools cannot raise saved profile cap without explicit cart revision."""
    cap = profile.default_budget
    if cart is not None and cart.active_budget is not None:
        cap = cart.active_budget
    if request_budget is not None:
        cap = min(cap, request_budget)
    return cap


def sanitize_restaurant(restaurant: Restaurant, eta_minutes: Optional[int] = None, eta_is_estimate: bool = True) -> dict:
    """Return allowlisted restaurant fields only. Excludes `description` to prevent prompt injection."""
    data = {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": restaurant.rating,
        "open_hours": restaurant.open_hours,
        "is_open": restaurant.is_open,
        "price_band": restaurant.price_band,
    }
    if eta_minutes is not None:
        data["eta_minutes"] = eta_minutes
        data["eta_is_estimate"] = eta_is_estimate
    return data


def sanitize_dish(dish: Dish, eta_minutes: Optional[int] = None, eta_is_estimate: bool = True) -> dict:
    """Return allowlisted dish fields only."""
    data = {
        "id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "veg_type": dish.veg_type.value,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "spice_label": "mild" if dish.spice_level == 0 else f"{dish.spice_level}/5",
        "allergens": list(dish.allergens),
        "price": dish.price,
        "prep_minutes": dish.prep_minutes,
        "rating": dish.rating,
    }
    if eta_minutes is not None:
        data["eta_minutes"] = eta_minutes
        data["eta_is_estimate"] = eta_is_estimate
    return data
