"""Authoritative commerce service shared by REST routes and MCP tools."""

import secrets
import time
from typing import Callable, Optional

from app.catalogue import Catalogue, compute_travel_minutes, get_catalogue, resolve_city_coords
from app.config import get_settings
from app.models import (
    Cart,
    CartItem,
    ConfirmationRecord,
    DietType,
    Dish,
    Order,
    OrderStatus,
    Restaurant,
    UserProfile,
)
from app.safety import (
    effective_budget,
    effective_diet,
    is_dish_allergen_safe,
    is_dish_diet_safe,
    merged_allergens,
    normalize_allergen_list,
    sanitize_dish,
    sanitize_restaurant,
)
from app.storage import StorageBackend, StorageError, get_storage


class CommerceError(Exception):
    """Structured domain error returned cleanly by both REST and MCP."""

    def __init__(self, code: str, message: str, next_action: str = "", details: Optional[dict] = None) -> None:
        self.code = code
        self.message = message
        self.next_action = next_action
        self.details = details or {}
        super().__init__(message)

    def to_dict(self) -> dict:
        out = {"ok": False, "error_code": self.code, "message": self.message}
        if self.next_action:
            out["next_action"] = self.next_action
        if self.details:
            out["details"] = self.details
        return out


# Clock function for deterministic testing of expiry and simulator lifecycle
_now_fn: Callable[[], float] = time.time


def set_clock_for_tests(fn: Optional[Callable[[], float]]) -> None:
    global _now_fn
    _now_fn = fn or time.time


def current_time() -> float:
    return _now_fn()


def compute_order_status(order: Order, now: Optional[float] = None) -> OrderStatus:
    """Compute simulated order lifecycle stage from timestamps."""
    if order.cancelled_at is not None:
        return OrderStatus.CANCELLED
    t = now if now is not None else current_time()
    elapsed = max(0.0, t - order.placed_at)
    if elapsed < 10.0:
        return OrderStatus.PLACED
    if elapsed < 20.0:
        return OrderStatus.ACCEPTED
    if elapsed < 35.0:
        return OrderStatus.PREPARING
    if elapsed < 50.0:
        return OrderStatus.OUT_FOR_DELIVERY
    return OrderStatus.DELIVERED


def _cart_total(cart: Cart) -> int:
    return sum(item.price * item.quantity for item in cart.items)


def _cart_eta(cart: Cart, user: UserProfile, catalogue: Catalogue) -> tuple[Optional[int], bool]:
    if not cart.items or not cart.restaurant_id:
        return None, True
    rest = catalogue.get_restaurant(cart.restaurant_id)
    if not rest:
        return None, True
    u_lat, u_lng, is_est = resolve_city_coords(user.city, user.lat, user.lng)
    travel = compute_travel_minutes(u_lat, u_lng, rest.lat, rest.lng, get_settings().travel_speed_kmh)
    max_prep = max(item.prep_minutes for item in cart.items)
    return max_prep + travel, is_est


def _validate_dish_for_user(
    dish: Dish,
    rest: Restaurant,
    diet: DietType,
    blocked_allergens: list[str],
    user_city: Optional[str] = None,
) -> None:
    if user_city and rest.city.strip().lower() != user_city.strip().lower():
        raise CommerceError(
            "CITY_MISMATCH",
            f"{rest.name} is in {rest.city}, outside your delivery city ({user_city}).",
            next_action=f"Choose an open restaurant in {user_city}.",
        )
    if not rest.is_open:
        raise CommerceError(
            "RESTAURANT_CLOSED",
            f"{rest.name} is currently closed and cannot accept orders.",
            next_action="Choose an open restaurant.",
        )
    ok_diet, reason_diet = is_dish_diet_safe(diet, dish)
    if not ok_diet:
        raise CommerceError(
            "DIET_CONFLICT",
            reason_diet or "Dish violates dietary preference.",
            next_action="Pick a dish matching your diet.",
        )
    ok_all, reason_all = is_dish_allergen_safe(blocked_allergens, dish)
    if not ok_all:
        raise CommerceError(
            "ALLERGEN_CONFLICT",
            reason_all or "Dish contains a blocked allergen.",
            next_action="Choose a dish without your blocked allergens.",
        )


async def search_restaurants(
    user: UserProfile,
    query: Optional[str] = None,
    cuisine: Optional[str] = None,
    diet: Optional[DietType] = None,
    exclude_allergens: Optional[list[str]] = None,
    max_price: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    limit: int = 5,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    cart = await store.get_cart(user.user_id)

    active_diet = effective_diet(user.diet, diet)
    blocked = merged_allergens(user, cart, exclude_allergens)
    u_lat, u_lng, is_est = resolve_city_coords(user.city, user.lat, user.lng)
    speed = get_settings().travel_speed_kmh

    q_lower = query.strip().lower() if query and query.strip() else None
    if q_lower in {"spicy", "mild", "light", "veg", "vegetarian", "jain", "food", "lunch", "dinner", "breakfast", "snacks", "meal"}:
        q_lower = None
    c_lower = cuisine.strip().lower() if cuisine and cuisine.strip() else None

    city_rests = cat.restaurants_by_city.get(user.city.strip().lower(), [])
    results: list[dict] = []

    for rest in city_rests:
        if not rest.is_open:
            continue
        if c_lower and c_lower not in rest.cuisine.lower():
            continue
        if min_rating is not None and rest.rating < min_rating:
            continue

        travel = compute_travel_minutes(u_lat, u_lng, rest.lat, rest.lng, speed)
        rest_name_match = bool(q_lower and (q_lower in rest.name.lower() or q_lower in rest.cuisine.lower()))

        matching_dishes: list[dict] = []
        for dish in cat.get_menu(rest.id):
            ok_d, _ = is_dish_diet_safe(active_diet, dish)
            if not ok_d:
                continue
            ok_a, _ = is_dish_allergen_safe(blocked, dish)
            if not ok_a:
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if min_spice is not None and dish.spice_level < min_spice:
                continue
            if max_spice is not None and dish.spice_level > max_spice:
                continue
            eta = dish.prep_minutes + travel
            if max_eta is not None and eta > max_eta:
                continue
            if q_lower and not rest_name_match and q_lower not in dish.name.lower():
                continue

            matching_dishes.append(sanitize_dish(dish, eta_minutes=eta, eta_is_estimate=is_est))

        if not matching_dishes:
            continue

        matching_dishes.sort(key=lambda d: (-d["rating"], d["eta_minutes"], d["price"], d["id"]))
        best_eta = min(d["eta_minutes"] for d in matching_dishes)
        min_dish_price = min(d["price"] for d in matching_dishes)
        exact_name_score = 1 if (q_lower and q_lower in rest.name.lower()) else 0

        rest_dict = sanitize_restaurant(rest, eta_minutes=best_eta, eta_is_estimate=is_est)
        rest_dict["matching_dishes"] = matching_dishes[:3]
        rest_dict["_sort"] = (-exact_name_score, -rest.rating, best_eta, min_dish_price, rest.id)
        results.append(rest_dict)

    results.sort(key=lambda r: r.pop("_sort"))
    bounded = results[: max(1, min(limit, 25))]

    return {
        "ok": True,
        "city": user.city,
        "eta_is_estimate": is_est,
        "applied_diet": active_diet.value,
        "applied_allergen_exclusions": blocked,
        "count": len(bounded),
        "restaurants": bounded,
    }


async def get_menu(
    user: UserProfile,
    restaurant_id: str,
    query: Optional[str] = None,
    max_price: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    exclude_allergens: Optional[list[str]] = None,
    limit: int = 10,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    rest = cat.get_restaurant(restaurant_id)
    if rest is None:
        raise CommerceError("RESTAURANT_NOT_FOUND", f"Restaurant {restaurant_id} not found.")

    cart = await store.get_cart(user.user_id)
    blocked = merged_allergens(user, cart, exclude_allergens)
    u_lat, u_lng, is_est = resolve_city_coords(user.city, user.lat, user.lng)
    travel = compute_travel_minutes(u_lat, u_lng, rest.lat, rest.lng, get_settings().travel_speed_kmh)

    q_lower = query.strip().lower() if query and query.strip() else None
    dishes_out: list[dict] = []
    filtered_unsafe = 0

    for dish in cat.get_menu(restaurant_id):
        ok_d, _ = is_dish_diet_safe(user.diet, dish)
        ok_a, _ = is_dish_allergen_safe(blocked, dish)
        if not ok_d or not ok_a:
            filtered_unsafe += 1
            continue
        if max_price is not None and dish.price > max_price:
            continue
        if min_spice is not None and dish.spice_level < min_spice:
            continue
        if max_spice is not None and dish.spice_level > max_spice:
            continue
        if q_lower and q_lower not in dish.name.lower():
            continue
        dishes_out.append(sanitize_dish(dish, eta_minutes=dish.prep_minutes + travel, eta_is_estimate=is_est))

    dishes_out.sort(key=lambda d: (-d["rating"], d["price"], d["id"]))
    bounded_dishes = dishes_out[: max(1, min(limit, 25))]

    return {
        "ok": True,
        "restaurant": sanitize_restaurant(rest, eta_is_estimate=is_est),
        "applied_diet": user.diet.value,
        "applied_allergen_exclusions": blocked,
        "filtered_unsafe_count": filtered_unsafe,
        "dishes": bounded_dishes,
    }


def _format_cart_response(cart: Cart, user: UserProfile, cat: Catalogue) -> dict:
    total = _cart_total(cart)
    eta, is_est = _cart_eta(cart, user, cat)
    cap = effective_budget(user, cart)
    blocked = merged_allergens(user, cart)

    blockers: list[str] = []
    if cart.restaurant_id:
        rest = cat.get_restaurant(cart.restaurant_id)
        if rest and not rest.is_open:
            blockers.append(f"{rest.name} is closed.")
    for item in cart.items:
        dish = cat.get_dish(item.dish_id)
        if dish is None:
            blockers.append(f"{item.name} is no longer available.")
            continue
        ok_d, r_d = is_dish_diet_safe(user.diet, dish)
        if not ok_d and r_d:
            blockers.append(r_d)
        ok_a, r_a = is_dish_allergen_safe(blocked, dish)
        if not ok_a and r_a:
            blockers.append(r_a)
    if total > cap:
        blockers.append(f"Cart total ₹{total} exceeds active budget limit ₹{cap}.")

    return {
        "ok": True,
        "restaurant_id": cart.restaurant_id,
        "restaurant_name": cart.restaurant_name,
        "items": [i.model_dump() for i in cart.items],
        "item_count": sum(i.quantity for i in cart.items),
        "total": total,
        "active_budget": cap,
        "eta_minutes": eta,
        "eta_is_estimate": is_est,
        "active_allergen_exclusions": blocked,
        "cart_version": cart.version,
        "blockers": blockers,
    }


async def view_cart(
    user: UserProfile,
    exclude_allergens: Optional[list[str]] = None,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    cart = await store.get_cart(user.user_id)
    if exclude_allergens:
        merged = normalize_allergen_list(cart.active_exclusions + exclude_allergens)
        if merged != cart.active_exclusions:
            cart.active_exclusions = merged
            cart.version += 1
            await store.save_cart(cart)
    return _format_cart_response(cart, user, cat)


async def revise_order_budget(
    user: UserProfile,
    new_budget: int,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    """Explicitly revise the active one-order budget cap (separate from add_to_cart)."""
    if new_budget <= 0:
        raise CommerceError("INVALID_BUDGET", "Budget must be a positive amount in INR.")
    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    cart = await store.get_cart(user.user_id)
    cart.active_budget = new_budget
    cart.version += 1
    await store.save_cart(cart)
    return _format_cart_response(cart, user, cat)


async def add_to_cart(
    user: UserProfile,
    dish_id: str,
    quantity: int = 1,
    action: str = "add",
    replace_dish_id: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
    order_budget: Optional[int] = None,
    replace_cart: bool = False,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    """Modify cart safely. Supports action: add, set, remove, swap."""
    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    cart = await store.get_cart(user.user_id)

    if exclude_allergens:
        cart.active_exclusions = normalize_allergen_list(cart.active_exclusions + exclude_allergens)
    blocked = merged_allergens(user, cart)

    current_cap = effective_budget(user, cart)
    if order_budget is not None:
        if order_budget > current_cap:
            raise CommerceError(
                "BUDGET_OVERRIDE_DENIED",
                f"Cannot raise active budget from ₹{current_cap} to ₹{order_budget} via add_to_cart without explicit user approval.",
                next_action="Ask the user to explicitly approve a higher one-order budget.",
            )
        if order_budget > 0:
            cart.active_budget = order_budget

    act = action.strip().lower()
    if act not in {"add", "set", "remove", "swap"}:
        raise CommerceError("INVALID_ACTION", f"Unsupported cart action '{action}'. Use add, set, remove, or swap.")

    if act == "remove":
        new_items = [i for i in cart.items if i.dish_id != dish_id]
        if len(new_items) == len(cart.items):
            raise CommerceError("ITEM_NOT_IN_CART", f"Dish {dish_id} is not in your cart.")
        cart.items = new_items
        if not cart.items:
            cart.restaurant_id = None
            cart.restaurant_name = None
        cart.version += 1
        await store.save_cart(cart)
        return _format_cart_response(cart, user, cat)

    # For add, set, swap: look up target dish and validate BEFORE mutating
    dish = cat.get_dish(dish_id)
    if dish is None:
        raise CommerceError("DISH_NOT_FOUND", f"Dish {dish_id} not found.")
    rest = cat.get_restaurant(dish.restaurant_id)
    if rest is None:
        raise CommerceError("RESTAURANT_NOT_FOUND", f"Restaurant {dish.restaurant_id} not found.")

    if act == "set" and quantity <= 0:
        cart.items = [i for i in cart.items if i.dish_id != dish_id]
        if not cart.items:
            cart.restaurant_id = None
            cart.restaurant_name = None
        cart.version += 1
        await store.save_cart(cart)
        return _format_cart_response(cart, user, cat)

    if quantity <= 0:
        raise CommerceError("INVALID_QUANTITY", "Quantity must be a positive integer.")

    _validate_dish_for_user(dish, rest, user.diet, blocked, user_city=user.city)

    # Build candidate cart items without mutating stored cart yet
    candidate_items = [i.model_copy(deep=True) for i in cart.items]
    candidate_rest_id = cart.restaurant_id
    candidate_rest_name = cart.restaurant_name

    if act == "swap":
        if not replace_dish_id:
            raise CommerceError("MISSING_REPLACE_DISH_ID", "replace_dish_id is required for swap.")
        old_idx = next((idx for idx, i in enumerate(candidate_items) if i.dish_id == replace_dish_id), None)
        if old_idx is None:
            raise CommerceError("ITEM_NOT_IN_CART", f"Dish {replace_dish_id} to swap is not in your cart.")
        if candidate_rest_id and candidate_rest_id != dish.restaurant_id:
            raise CommerceError(
                "DIFFERENT_RESTAURANT",
                f"Cannot swap with {dish.name} from a different restaurant ({rest.name}).",
            )
        candidate_items.pop(old_idx)

    if candidate_rest_id and candidate_rest_id != dish.restaurant_id:
        if not replace_cart:
            raise CommerceError(
                "DIFFERENT_RESTAURANT",
                f"Your cart has items from {candidate_rest_name}. Clear cart or confirm switching to {rest.name}.",
                next_action="Ask user before clearing cart, or pass replace_cart=true.",
            )
        candidate_items = []

    candidate_rest_id = rest.id
    candidate_rest_name = rest.name

    existing = next((i for i in candidate_items if i.dish_id == dish.id), None)
    if existing:
        existing.quantity = quantity if act == "set" else existing.quantity + quantity
    else:
        candidate_items.append(
            CartItem(
                dish_id=dish.id,
                name=dish.name,
                price=dish.price,
                quantity=quantity,
                prep_minutes=dish.prep_minutes,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens),
            )
        )

    # Revalidate entire candidate cart against allergens, diet, and budget
    cap = effective_budget(user, cart)
    candidate_total = sum(i.price * i.quantity for i in candidate_items)
    if candidate_total > cap:
        raise CommerceError(
            "BUDGET_EXCEEDED",
            f"Cart total ₹{candidate_total} exceeds your budget limit of ₹{cap}.",
            next_action="Offer a cheaper dish or ask the user to confirm a higher one-order budget.",
            details={"projected_total": candidate_total, "budget": cap},
        )

    cart.items = candidate_items
    cart.restaurant_id = candidate_rest_id
    cart.restaurant_name = candidate_rest_name
    cart.version += 1
    await store.save_cart(cart)
    return _format_cart_response(cart, user, cat)


async def preview_order(
    user: UserProfile,
    exclude_allergens: Optional[list[str]] = None,
    max_budget: Optional[int] = None,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    settings = get_settings()
    cart = await store.get_cart(user.user_id)

    if not cart.items or not cart.restaurant_id:
        raise CommerceError("EMPTY_CART", "Your cart is empty.", next_action="Add at least one dish first.")

    if not user.address.strip():
        raise CommerceError(
            "MISSING_ADDRESS",
            "Please add a delivery address to your profile before ordering.",
            next_action="Update delivery address in Profile.",
        )

    if exclude_allergens:
        merged = normalize_allergen_list(cart.active_exclusions + exclude_allergens)
        if merged != cart.active_exclusions:
            cart.active_exclusions = merged
            cart.version += 1
            await store.save_cart(cart)

    rest = cat.get_restaurant(cart.restaurant_id)
    if rest is None:
        raise CommerceError("RESTAURANT_NOT_FOUND", "Cart restaurant no longer exists.")

    blocked = merged_allergens(user, cart)
    for item in cart.items:
        dish = cat.get_dish(item.dish_id)
        if dish is None:
            raise CommerceError("DISH_NOT_FOUND", f"Dish {item.name} is no longer available.")
        _validate_dish_for_user(dish, rest, user.diet, blocked, user_city=user.city)

    total = _cart_total(cart)
    cap = effective_budget(user, cart, max_budget)
    if total > cap:
        raise CommerceError(
            "BUDGET_EXCEEDED",
            f"Order total ₹{total} exceeds your budget limit of ₹{cap}.",
            next_action="Remove items or ask the user to revise the order budget.",
            details={"total": total, "budget": cap},
        )

    eta, is_est = _cart_eta(cart, user, cat)
    now = current_time()
    conf_id = f"conf_{secrets.token_urlsafe(16)}"
    requires_high_value = total > settings.high_value_threshold

    record = ConfirmationRecord(
        confirmation_id=conf_id,
        user_id=user.user_id,
        cart_version=cart.version,
        profile_version=user.profile_version,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        items=cart.items,
        total=total,
        eta_minutes=eta or 20,
        eta_is_estimate=is_est,
        address_snapshot=user.address,
        created_at=now,
        expires_at=now + settings.confirmation_ttl_seconds,
        stage="initial",
        used=False,
    )
    await store.save_confirmation(record)

    return {
        "ok": True,
        "confirmation_id": conf_id,
        "expires_in_seconds": settings.confirmation_ttl_seconds,
        "restaurant_id": rest.id,
        "restaurant_name": rest.name,
        "items": [i.model_dump() for i in cart.items],
        "total": total,
        "eta_minutes": record.eta_minutes,
        "eta_is_estimate": is_est,
        "address_summary": f"{user.city}",
        "requires_high_value_confirm": requires_high_value,
        "message": (
            f"Order total ₹{total} exceeds ₹{settings.high_value_threshold} and requires two explicit confirmations."
            if requires_high_value
            else f"Ready to place order for ₹{total}. Please confirm."
        ),
    }


async def place_order(
    user: UserProfile,
    confirmation_id: str,
    catalogue: Optional[Catalogue] = None,
    storage: Optional[StorageBackend] = None,
) -> dict:
    if not confirmation_id or not confirmation_id.strip():
        raise CommerceError(
            "MISSING_CONFIRMATION_ID",
            "confirmation_id from preview_order is required.",
            next_action="Call preview_order first.",
        )

    cat = catalogue or get_catalogue()
    store = storage or get_storage()
    settings = get_settings()
    now = current_time()

    record = await store.get_confirmation(confirmation_id.strip())
    if record is None or record.user_id != user.user_id:
        raise CommerceError("INVALID_CONFIRMATION", "Invalid confirmation_id.", next_action="Call preview_order again.")
    if record.used:
        raise CommerceError("CONFIRMATION_USED", "This confirmation_id has already been used.")
    if now > record.expires_at:
        raise CommerceError("PREVIEW_EXPIRED", "This confirmation_id has expired.", next_action="Call preview_order again.")

    cart = await store.get_cart(user.user_id)
    if cart.version != record.cart_version:
        raise CommerceError(
            "CART_CHANGED",
            "Your cart changed after the preview was generated.",
            next_action="Call preview_order again to get a fresh confirmation_id.",
        )
    if user.profile_version != record.profile_version:
        raise CommerceError(
            "PROFILE_CHANGED",
            "Your profile changed after the preview was generated.",
            next_action="Call preview_order again.",
        )

    rest = cat.get_restaurant(record.restaurant_id)
    if rest is None or not rest.is_open:
        raise CommerceError("RESTAURANT_CLOSED", "Restaurant is closed and cannot accept orders.")

    blocked = merged_allergens(user, cart)
    for item in record.items:
        dish = cat.get_dish(item.dish_id)
        if dish is None:
            raise CommerceError("DISH_NOT_FOUND", f"Dish {item.name} is no longer available.")
        _validate_dish_for_user(dish, rest, user.diet, blocked, user_city=user.city)

    cap = effective_budget(user, cart)
    if record.total > cap:
        raise CommerceError("BUDGET_EXCEEDED", f"Order total ₹{record.total} exceeds budget ₹{cap}.")

    # High-value (> ₹2,000) second confirmation gate
    if record.total > settings.high_value_threshold and record.stage == "initial":
        second_id = f"conf_{secrets.token_urlsafe(16)}"
        next_rec = ConfirmationRecord(
            confirmation_id=second_id,
            user_id=user.user_id,
            cart_version=record.cart_version,
            profile_version=record.profile_version,
            restaurant_id=record.restaurant_id,
            restaurant_name=record.restaurant_name,
            items=record.items,
            total=record.total,
            eta_minutes=record.eta_minutes,
            eta_is_estimate=record.eta_is_estimate,
            address_snapshot=record.address_snapshot,
            created_at=now,
            expires_at=now + settings.confirmation_ttl_seconds,
            stage="high_value_final",
            used=False,
        )
        try:
            await store.consume_confirmation_and_create_order(
                confirmation_id=record.confirmation_id,
                user_id=user.user_id,
                order=None,
                next_stage_record=next_rec,
            )
        except StorageError as exc:
            raise CommerceError(exc.code, exc.message) from exc

        return {
            "ok": True,
            "status": "SECOND_CONFIRMATION_REQUIRED",
            "requires_high_value_confirm": True,
            "confirmation_id": second_id,
            "total": record.total,
            "message": (
                f"This order is ₹{record.total} (above ₹{settings.high_value_threshold}). "
                "Please confirm a second time using the new confirmation_id to place the order."
            ),
        }

    # Final placement in atomic transaction
    order_id = f"ORD_{secrets.token_hex(6).upper()}"
    order = Order(
        order_id=order_id,
        user_id=user.user_id,
        restaurant_id=record.restaurant_id,
        restaurant_name=record.restaurant_name,
        items=record.items,
        total=record.total,
        eta_minutes=record.eta_minutes,
        eta_is_estimate=record.eta_is_estimate,
        address_snapshot=record.address_snapshot,
        placed_at=now,
    )
    try:
        await store.consume_confirmation_and_create_order(
            confirmation_id=record.confirmation_id,
            user_id=user.user_id,
            order=order,
            next_stage_record=None,
        )
    except StorageError as exc:
        raise CommerceError(exc.code, exc.message) from exc

    return {
        "ok": True,
        "order_id": order.order_id,
        "status": OrderStatus.PLACED.value,
        "restaurant_name": order.restaurant_name,
        "total": order.total,
        "eta_minutes": order.eta_minutes,
        "eta_is_estimate": order.eta_is_estimate,
        "items": [i.model_dump() for i in order.items],
        "placed_at": order.placed_at,
    }


async def track_order(
    user: UserProfile,
    order_id: str,
    storage: Optional[StorageBackend] = None,
) -> dict:
    store = storage or get_storage()
    order = await store.get_order(order_id)
    if order is None or order.user_id != user.user_id:
        raise CommerceError("ORDER_NOT_FOUND", f"Order {order_id} not found.")

    now = current_time()
    status = compute_order_status(order, now)
    elapsed = max(0, int(now - order.placed_at))

    return {
        "ok": True,
        "order_id": order.order_id,
        "status": status.value,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": order.restaurant_name,
        "total": order.total,
        "eta_minutes": order.eta_minutes,
        "eta_is_estimate": order.eta_is_estimate,
        "elapsed_seconds": elapsed,
        "can_cancel": status in (OrderStatus.PLACED, OrderStatus.ACCEPTED),
        "items": [i.model_dump() for i in order.items],
        "placed_at": order.placed_at,
        "cancelled_at": order.cancelled_at,
    }


async def cancel_order(
    user: UserProfile,
    order_id: str,
    storage: Optional[StorageBackend] = None,
) -> dict:
    store = storage or get_storage()
    order = await store.get_order(order_id)
    if order is None or order.user_id != user.user_id:
        raise CommerceError("ORDER_NOT_FOUND", f"Order {order_id} not found.")

    now = current_time()
    status = compute_order_status(order, now)
    if status == OrderStatus.CANCELLED:
        raise CommerceError("ALREADY_CANCELLED", "Order is already cancelled.")
    if status not in (OrderStatus.PLACED, OrderStatus.ACCEPTED):
        raise CommerceError(
            "CANCELLATION_TOO_LATE",
            f"Order cannot be cancelled because it is already {status.value}.",
        )

    try:
        updated = await store.cancel_order_record(order_id, user.user_id, now)
    except StorageError as exc:
        raise CommerceError(exc.code, exc.message) from exc

    return {
        "ok": True,
        "order_id": updated.order_id,
        "status": OrderStatus.CANCELLED.value,
        "cancelled_at": updated.cancelled_at,
        "message": f"Order {updated.order_id} has been cancelled.",
    }
