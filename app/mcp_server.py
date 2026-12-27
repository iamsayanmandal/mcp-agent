"""Streamable HTTP MCP server exposing the 8 Twiggy Genie ordering tools with typed schemas."""

import contextvars
from typing import Any, Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app import commerce
from app.auth import AuthError, verify_bearer_token
from app.models import DietType, UserProfile

_mcp_user_ctx: contextvars.ContextVar[Optional[UserProfile]] = contextvars.ContextVar("mcp_user", default=None)


def _current_mcp_user() -> UserProfile:
    user = _mcp_user_ctx.get()
    if user is None:
        raise commerce.CommerceError("UNAUTHORIZED", "Valid Bearer token required for /mcp.")
    return user


# --- Typed MCP Output Schemas ---


class BaseToolOutput(BaseModel):
    ok: bool
    error_code: Optional[str] = None
    message: Optional[str] = None
    next_action: Optional[str] = None


class SearchRestaurantsOutput(BaseToolOutput):
    city: Optional[str] = None
    eta_is_estimate: Optional[bool] = None
    applied_diet: Optional[str] = None
    applied_allergen_exclusions: list[str] = Field(default_factory=list)
    count: int = 0
    restaurants: list[dict[str, Any]] = Field(default_factory=list)


class GetMenuOutput(BaseToolOutput):
    restaurant: Optional[dict[str, Any]] = None
    applied_diet: Optional[str] = None
    applied_allergen_exclusions: list[str] = Field(default_factory=list)
    filtered_unsafe_count: int = 0
    dishes: list[dict[str, Any]] = Field(default_factory=list)


class CartOutput(BaseToolOutput):
    restaurant_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    item_count: int = 0
    total: int = 0
    active_budget: Optional[int] = None
    eta_minutes: Optional[int] = None
    eta_is_estimate: bool = True
    active_allergen_exclusions: list[str] = Field(default_factory=list)
    cart_version: Optional[int] = None
    blockers: list[str] = Field(default_factory=list)
    details: Optional[dict[str, Any]] = None


class PreviewOrderOutput(BaseToolOutput):
    confirmation_id: Optional[str] = None
    expires_in_seconds: Optional[int] = None
    restaurant_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: Optional[int] = None
    eta_minutes: Optional[int] = None
    eta_is_estimate: Optional[bool] = None
    address_summary: Optional[str] = None
    requires_high_value_confirm: bool = False
    details: Optional[dict[str, Any]] = None


class PlaceOrderOutput(BaseToolOutput):
    order_id: Optional[str] = None
    status: Optional[str] = None
    requires_high_value_confirm: bool = False
    confirmation_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    total: Optional[int] = None
    eta_minutes: Optional[int] = None
    eta_is_estimate: Optional[bool] = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    placed_at: Optional[float] = None


class TrackOrderOutput(BaseToolOutput):
    order_id: Optional[str] = None
    status: Optional[str] = None
    restaurant_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    total: Optional[int] = None
    eta_minutes: Optional[int] = None
    eta_is_estimate: Optional[bool] = None
    elapsed_seconds: Optional[int] = None
    can_cancel: Optional[bool] = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    placed_at: Optional[float] = None
    cancelled_at: Optional[float] = None


class CancelOrderOutput(BaseToolOutput):
    order_id: Optional[str] = None
    status: Optional[str] = None
    cancelled_at: Optional[float] = None


mcp = MCPServer(
    name="Twiggy Genie",
    instructions=(
        "Twiggy Genie food ordering MCP server. Always check user constraints, "
        "preview_order before place_order, and never bypass confirmation."
    ),
)


@mcp.tool()
async def search_restaurants(
    query: Optional[str] = None,
    cuisine: Optional[str] = None,
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
    max_price: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    limit: int = 5,
) -> SearchRestaurantsOutput:
    """Search open restaurants and matching safe dishes in the user's city."""
    try:
        user = _current_mcp_user()
        parsed_diet = DietType(diet.lower()) if diet else None
        res = await commerce.search_restaurants(
            user=user,
            query=query,
            cuisine=cuisine,
            diet=parsed_diet,
            exclude_allergens=exclude_allergens,
            max_price=max_price,
            min_rating=min_rating,
            max_eta=max_eta,
            min_spice=min_spice,
            max_spice=max_spice,
            limit=limit,
        )
        return SearchRestaurantsOutput(**res)
    except (ValueError, commerce.CommerceError) as exc:
        if isinstance(exc, commerce.CommerceError):
            return SearchRestaurantsOutput(**exc.to_dict())
        return SearchRestaurantsOutput(ok=False, error_code="INVALID_INPUT", message=str(exc))


@mcp.tool()
async def get_menu(
    restaurant_id: str,
    query: Optional[str] = None,
    max_price: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    exclude_allergens: Optional[list[str]] = None,
    limit: int = 10,
) -> GetMenuOutput:
    """Get a restaurant's availability and safe menu dishes with original IDs, prices, and ETAs."""
    try:
        user = _current_mcp_user()
        res = await commerce.get_menu(
            user=user,
            restaurant_id=restaurant_id,
            query=query,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            exclude_allergens=exclude_allergens,
            limit=limit,
        )
        return GetMenuOutput(**res)
    except commerce.CommerceError as exc:
        return GetMenuOutput(**exc.to_dict())


@mcp.tool()
async def add_to_cart(
    dish_id: str,
    quantity: int = 1,
    action: str = "add",
    replace_dish_id: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
    order_budget: Optional[int] = None,
    replace_cart: bool = False,
) -> CartOutput:
    """Add, set quantity, remove, or swap a dish in the user's cart."""
    try:
        user = _current_mcp_user()
        res = await commerce.add_to_cart(
            user=user,
            dish_id=dish_id,
            quantity=quantity,
            action=action,
            replace_dish_id=replace_dish_id,
            exclude_allergens=exclude_allergens,
            order_budget=order_budget,
            replace_cart=replace_cart,
        )
        return CartOutput(**res)
    except commerce.CommerceError as exc:
        return CartOutput(**exc.to_dict())


@mcp.tool()
async def view_cart(exclude_allergens: Optional[list[str]] = None) -> CartOutput:
    """View the current user's cart, total, ETA, active restrictions, and any checkout blockers."""
    try:
        user = _current_mcp_user()
        res = await commerce.view_cart(user=user, exclude_allergens=exclude_allergens)
        return CartOutput(**res)
    except commerce.CommerceError as exc:
        return CartOutput(**exc.to_dict())


@mcp.tool()
async def preview_order(
    exclude_allergens: Optional[list[str]] = None,
    max_budget: Optional[int] = None,
) -> PreviewOrderOutput:
    """Validate the cart and generate a single-use confirmation_id (5 min TTL) required by place_order."""
    try:
        user = _current_mcp_user()
        res = await commerce.preview_order(
            user=user,
            exclude_allergens=exclude_allergens,
            max_budget=max_budget,
        )
        return PreviewOrderOutput(**res)
    except commerce.CommerceError as exc:
        return PreviewOrderOutput(**exc.to_dict())


@mcp.tool()
async def place_order(confirmation_id: str) -> PlaceOrderOutput:
    """Place an order using a valid, unexpired confirmation_id from preview_order."""
    try:
        user = _current_mcp_user()
        res = await commerce.place_order(user=user, confirmation_id=confirmation_id)
        return PlaceOrderOutput(**res)
    except commerce.CommerceError as exc:
        return PlaceOrderOutput(**exc.to_dict())


@mcp.tool()
async def track_order(order_id: str) -> TrackOrderOutput:
    """Track an existing order owned by the authenticated user."""
    try:
        user = _current_mcp_user()
        res = await commerce.track_order(user=user, order_id=order_id)
        return TrackOrderOutput(**res)
    except commerce.CommerceError as exc:
        return TrackOrderOutput(**exc.to_dict())


@mcp.tool()
async def cancel_order(order_id: str) -> CancelOrderOutput:
    """Cancel an order owned by the user if it is still in PLACED or ACCEPTED stage."""
    try:
        user = _current_mcp_user()
        res = await commerce.cancel_order(user=user, order_id=order_id)
        return CancelOrderOutput(**res)
    except commerce.CommerceError as exc:
        return CancelOrderOutput(**exc.to_dict())


class MCPBearerAuthMiddleware:
    """ASGI middleware enforcing Bearer token authentication on /mcp."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        auth_header = request.headers.get("authorization", "")
        if not auth_header.lower().startswith("bearer "):
            resp = JSONResponse(
                {"error": "Unauthorized", "detail": "Missing Bearer token."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        token = auth_header.split(" ", 1)[1].strip()
        try:
            user = await verify_bearer_token(token)
        except AuthError as exc:
            resp = JSONResponse(
                {"error": "Unauthorized", "detail": exc.detail},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        tok = _mcp_user_ctx.set(user)
        try:
            await self.app(scope, receive, send)
        finally:
            _mcp_user_ctx.reset(tok)


def create_mcp_asgi_app() -> ASGIApp:
    """Build the stateless Streamable HTTP MCP ASGI app wrapped with Bearer auth."""
    starlette_app = mcp.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return MCPBearerAuthMiddleware(starlette_app)
