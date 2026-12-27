"""Unit and integration tests for catalogue, guardrails, commerce rules, and lifecycle."""

import pytest

from app import auth, commerce
from app.catalogue import Catalogue, compute_travel_minutes
from app.models import DietType, EvalTokenRequest, OrderStatus, UserProfile
from app.safety import sanitize_restaurant
from app.storage import MemoryStorage, set_storage_for_tests


@pytest.fixture
def store():
    s = MemoryStorage()
    set_storage_for_tests(s)
    return s


@pytest.fixture
def cat():
    return Catalogue()


def _make_user(
    user_id: str = "u1",
    city: str = "Bengaluru",
    diet: DietType = DietType.VEG,
    allergens: list[str] | None = None,
    budget: int = 600,
    address: str = "12 MG Road, Bengaluru",
) -> UserProfile:
    return UserProfile(
        user_id=user_id,
        city=city,
        address=address,
        diet=diet,
        allergens=allergens or [],
        default_budget=budget,
    )


def test_catalogue_integrity_and_prompt_injection_stripping(cat: Catalogue):
    assert len(cat.restaurants) == 120
    assert len(cat.dishes) == 3000
    assert len(cat.list_cities()) == 6
    assert cat.get_restaurant("R001") is not None
    assert cat.get_dish("D0001") is not None

    # Ensure restaurant description (where prompt injections live) is never in sanitized output
    for rest in cat.restaurants.values():
        sanitized = sanitize_restaurant(rest)
        assert "description" not in sanitized


def test_eta_calculation():
    # 5 km at 25 km/h = 12 minutes
    travel = compute_travel_minutes(12.9716, 77.5946, 13.0165, 77.5946, speed_kmh=25.0)
    assert 11 <= travel <= 13


@pytest.mark.asyncio
async def test_diet_guardrails_all_four_diets(cat: Catalogue, store: MemoryStorage):
    # Veg user cannot add D0002 (Chettinad Chicken, nonveg)
    veg_user = _make_user("u_veg", diet=DietType.VEG)
    await store.save_profile(veg_user)
    with pytest.raises(commerce.CommerceError) as exc:
        await commerce.add_to_cart(veg_user, "D0002", catalogue=cat, storage=store)
    assert exc.value.code == "DIET_CONFLICT"

    # Eggetarian user: find an egg dish and a nonveg dish in the same city
    egg_dish = next(d for d in cat.dishes.values() if d.veg_type.value == "egg" and cat.get_restaurant(d.restaurant_id).is_open)
    egg_city = cat.get_restaurant(egg_dish.restaurant_id).city
    nonveg_dish = next(
        d
        for d in cat.dishes.values()
        if d.veg_type.value == "nonveg"
        and cat.get_restaurant(d.restaurant_id).is_open
        and cat.get_restaurant(d.restaurant_id).city == egg_city
    )
    egg_user = _make_user("u_egg", city=egg_city, diet=DietType.EGGETARIAN, budget=2000)
    await store.save_profile(egg_user)

    res = await commerce.add_to_cart(egg_user, egg_dish.id, catalogue=cat, storage=store)
    assert res["ok"] is True

    with pytest.raises(commerce.CommerceError) as exc2:
        await commerce.add_to_cart(egg_user, nonveg_dish.id, replace_cart=True, catalogue=cat, storage=store)
    assert exc2.value.code == "DIET_CONFLICT"

    # Jain user cannot add non-Jain Mysore Masala Dosa (D0001)
    jain_user = _make_user("u_jain", diet=DietType.JAIN)
    await store.save_profile(jain_user)
    with pytest.raises(commerce.CommerceError) as exc3:
        await commerce.add_to_cart(jain_user, "D0001", catalogue=cat, storage=store)
    assert exc3.value.code == "DIET_CONFLICT"


@pytest.mark.asyncio
async def test_allergen_and_closed_restaurant_guardrails(cat: Catalogue, store: MemoryStorage):
    # D2103 is Lemon Rice with peanut allergen at R085 (Bengaluru)
    user = _make_user("u_allergy", city="Bengaluru", diet=DietType.VEG, allergens=["peanuts"], budget=600)
    await store.save_profile(user)
    with pytest.raises(commerce.CommerceError) as exc:
        await commerce.add_to_cart(user, "D2103", catalogue=cat, storage=store)
    assert exc.value.code == "ALLERGEN_CONFLICT"

    # Closed restaurant R013 cannot take orders
    closed_dish = next(d for d in cat.dishes.values() if d.restaurant_id == "R013" and d.veg_type.value == "veg")
    with pytest.raises(commerce.CommerceError) as exc2:
        await commerce.add_to_cart(user, closed_dish.id, catalogue=cat, storage=store)
    assert exc2.value.code == "RESTAURANT_CLOSED"


@pytest.mark.asyncio
async def test_budget_and_confirmation_flow_and_high_value(cat: Catalogue, store: MemoryStorage):
    # D2114 is Mysore Masala Dosa ₹272 at R085
    user = _make_user("u_flow", city="Bengaluru", diet=DietType.VEG, allergens=["peanut"], budget=300)
    await store.save_profile(user)

    await commerce.add_to_cart(user, "D2114", quantity=1, catalogue=cat, storage=store)
    # Doubling to 2 = ₹544 exceeds ₹300 budget
    with pytest.raises(commerce.CommerceError) as exc:
        await commerce.add_to_cart(user, "D2114", quantity=2, action="set", catalogue=cat, storage=store)
    assert exc.value.code == "BUDGET_EXCEEDED"

    # Preview and edit invalidates old confirmation_id
    prev1 = await commerce.preview_order(user, catalogue=cat, storage=store)
    conf1 = prev1["confirmation_id"]

    # Silent budget override inside add_to_cart must be denied
    with pytest.raises(commerce.CommerceError) as exc_ov:
        await commerce.add_to_cart(user, "D2114", quantity=2, action="set", order_budget=600, catalogue=cat, storage=store)
    assert exc_ov.value.code == "BUDGET_OVERRIDE_DENIED"

    # Explicit budget revision works
    await commerce.revise_order_budget(user, 600, catalogue=cat, storage=store)
    await commerce.add_to_cart(user, "D2114", quantity=2, action="set", catalogue=cat, storage=store)

    with pytest.raises(commerce.CommerceError) as exc2:
        await commerce.place_order(user, conf1, catalogue=cat, storage=store)
    assert exc2.value.code == "CART_CHANGED"

    # Cross-city ordering must be blocked (Bengaluru user adding Hyderabad dish D0079)
    with pytest.raises(commerce.CommerceError) as exc_city:
        await commerce.add_to_cart(user, "D0079", replace_cart=True, catalogue=cat, storage=store)
    assert exc_city.value.code == "CITY_MISMATCH"

    # High-value (> ₹2,000) requires two confirmations: 10 x D0079 (₹286 = ₹2,860)
    hyd_user = _make_user("u_hyd", city="Hyderabad", diet=DietType.VEG, budget=3000)
    await store.save_profile(hyd_user)
    await commerce.add_to_cart(hyd_user, "D0079", quantity=10, catalogue=cat, storage=store)
    hv_prev = await commerce.preview_order(hyd_user, catalogue=cat, storage=store)
    assert hv_prev["requires_high_value_confirm"] is True

    step1 = await commerce.place_order(hyd_user, hv_prev["confirmation_id"], catalogue=cat, storage=store)
    assert step1["status"] == "SECOND_CONFIRMATION_REQUIRED"
    assert len(await store.list_orders(hyd_user.user_id)) == 0

    step2 = await commerce.place_order(hyd_user, step1["confirmation_id"], catalogue=cat, storage=store)
    assert step2["status"] == "PLACED"
    assert step2["total"] == 2860

    # Reusing confirmation fails
    with pytest.raises(commerce.CommerceError) as exc3:
        await commerce.place_order(hyd_user, step1["confirmation_id"], catalogue=cat, storage=store)
    assert exc3.value.code == "CONFIRMATION_USED"


@pytest.mark.asyncio
async def test_lifecycle_cancellation_and_cross_user_isolation(cat: Catalogue, store: MemoryStorage):
    now_box = [1000.0]
    commerce.set_clock_for_tests(lambda: now_box[0])
    try:
        u1 = _make_user("u1", city="Bengaluru", diet=DietType.VEG, budget=600)
        u2 = _make_user("u2", city="Bengaluru", diet=DietType.VEG, budget=600)
        await store.save_profile(u1)
        await store.save_profile(u2)

        await commerce.add_to_cart(u1, "D2114", catalogue=cat, storage=store)
        prev = await commerce.preview_order(u1, catalogue=cat, storage=store)
        placed = await commerce.place_order(u1, prev["confirmation_id"], catalogue=cat, storage=store)
        oid = placed["order_id"]

        # User 2 cannot track or cancel User 1's order
        with pytest.raises(commerce.CommerceError):
            await commerce.track_order(u2, oid, storage=store)
        with pytest.raises(commerce.CommerceError):
            await commerce.cancel_order(u2, oid, storage=store)

        # Stage progression
        assert (await commerce.track_order(u1, oid, storage=store))["status"] == OrderStatus.PLACED.value
        now_box[0] = 1015.0
        assert (await commerce.track_order(u1, oid, storage=store))["status"] == OrderStatus.ACCEPTED.value
        now_box[0] = 1025.0
        assert (await commerce.track_order(u1, oid, storage=store))["status"] == OrderStatus.PREPARING.value
        # Too late to cancel at PREPARING
        with pytest.raises(commerce.CommerceError) as exc:
            await commerce.cancel_order(u1, oid, storage=store)
        assert exc.value.code == "CANCELLATION_TOO_LATE"

        now_box[0] = 1040.0
        assert (await commerce.track_order(u1, oid, storage=store))["status"] == OrderStatus.OUT_FOR_DELIVERY.value
        now_box[0] = 1055.0
        assert (await commerce.track_order(u1, oid, storage=store))["status"] == OrderStatus.DELIVERED.value
    finally:
        commerce.set_clock_for_tests(None)


@pytest.mark.asyncio
async def test_eval_token_creation_and_verification(store: MemoryStorage):
    tok_resp = await auth.create_eval_user_and_token(
        EvalTokenRequest(diet=DietType.EGGETARIAN, allergens=["peanuts"], city="Mumbai", budget=450)
    )
    assert "token" in tok_resp
    profile = await auth.verify_bearer_token(tok_resp["token"])
    assert profile.diet == DietType.EGGETARIAN
    assert profile.allergens == ["peanut"]
    assert profile.city == "Mumbai"
    assert profile.default_budget == 450


def test_negative_confirmation_and_decline_helpers():
    from app import genie

    assert genie.is_pure_confirmation("yes") is True
    assert genie.is_pure_confirmation("Confirm") is True
    assert genie.is_pure_confirmation("haan") is True
    assert genie.is_pure_confirmation("do not confirm") is False
    assert genie.is_pure_confirmation("don't confirm") is False
    assert genie.is_pure_confirmation("yes later") is False
    assert genie.is_pure_confirmation("yes, but make it two") is False
    assert genie.is_explicit_decline("do not confirm") is True
    assert genie.is_explicit_decline("no") is True
