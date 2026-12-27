"""Main FastAPI application hosting REST API, /mcp Streamable HTTP, and Genie UI."""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import auth, commerce, genie
from app.catalogue import get_catalogue, resolve_city_coords
from app.config import BASE_DIR, get_settings
from app.mcp_server import create_mcp_asgi_app, mcp as mcp_server
from app.models import DietType, EvalTokenRequest, ProfileUpdateRequest, UserProfile
from app.safety import normalize_allergen_list, sanitize_restaurant
from app.storage import get_storage


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Validate catalogue at startup (120 restaurants, 3000 dishes)
    get_catalogue()
    async with mcp_server.session_manager.run():
        yield


app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount Streamable HTTP MCP server at /mcp (and /mcp/) without trailing-slash redirects
_mcp_asgi = create_mcp_asgi_app()


@app.middleware("http")
async def _mcp_path_middleware(request: Request, call_next):
    if request.url.path in ("/mcp", "/mcp/"):
        scope = dict(request.scope)
        scope["path"] = "/"
        scope["raw_path"] = b"/"
        sent_chunks = []

        async def _send(message):
            sent_chunks.append(message)
            await request._send(message)

        await _mcp_asgi(scope, request.receive, _send)
        from starlette.responses import Response

        class _AlreadySentResponse(Response):
            async def __call__(self, scope, receive, send):
                return

        return _AlreadySentResponse()
    return await call_next(request)


# --- Health & Public Config ---


@app.get("/health")
async def health():
    cat = get_catalogue()
    return {
        "status": "ok",
        "restaurants": len(cat.restaurants),
        "dishes": len(cat.dishes),
        "storage": get_settings().storage_backend,
    }


@app.get("/api/config/public")
async def public_config():
    s = get_settings()
    cat = get_catalogue()
    return {
        "cities": cat.list_cities(),
        "firebase": {
            "apiKey": s.firebase_web_api_key,
            "authDomain": s.firebase_web_auth_domain,
            "projectId": s.firebase_web_project_id,
            "appId": s.firebase_web_app_id,
        },
        "firebase_enabled": bool(s.firebase_web_api_key and s.firebase_web_project_id),
    }


# --- Auth & Eval Token ---


@app.post("/api/eval/token")
async def issue_eval_token(req: EvalTokenRequest):
    """Required contract: creates a fresh isolated user profile and returns {"token": "..."}."""
    return await auth.create_eval_user_and_token(req)


class DemoLoginRequest(BaseModel):
    email: str
    city: str = "Bengaluru"
    diet: DietType = DietType.VEG
    allergens: list[str] = []
    budget: int = 600


@app.post("/api/auth/demo-login")
async def demo_login(req: DemoLoginRequest):
    """Local/demo login helper when Firebase Web Config is not configured."""
    s = get_settings()
    if s.firebase_web_api_key and s.storage_backend == "firestore":
        raise HTTPException(status_code=403, detail="Use Firebase Auth on production.")
    return await auth.create_eval_user_and_token(
        EvalTokenRequest(diet=req.diet, allergens=req.allergens, city=req.city, budget=req.budget)
    )


# --- Profile ---


@app.get("/api/profile")
async def get_profile(user: UserProfile = Depends(auth.get_current_user)):
    return user.model_dump()


@app.put("/api/profile")
async def update_profile(req: ProfileUpdateRequest, user: UserProfile = Depends(auth.get_current_user)):
    store = get_storage()
    changed_safety = False
    if req.name is not None:
        user.name = req.name.strip()
    if req.city is not None and req.city.strip() != user.city:
        user.city = req.city.strip()
        changed_safety = True
    if req.address is not None and req.address.strip() != user.address:
        user.address = req.address.strip()
        changed_safety = True
    if req.lat is not None and req.lng is not None:
        user.lat = req.lat
        user.lng = req.lng
        user.is_estimated_location = False
        changed_safety = True
    elif req.city is not None and (req.lat is None or req.lng is None):
        lat, lng, is_est = resolve_city_coords(user.city, None, None)
        user.lat, user.lng, user.is_estimated_location = lat, lng, is_est
    if req.diet is not None and req.diet != user.diet:
        user.diet = req.diet
        changed_safety = True
    if req.allergens is not None:
        norm = normalize_allergen_list(req.allergens)
        if norm != user.allergens:
            user.allergens = norm
            changed_safety = True
    if req.default_budget is not None and req.default_budget != user.default_budget:
        user.default_budget = req.default_budget
        changed_safety = True

    if changed_safety:
        user.profile_version += 1
        genie.get_session(user.user_id)["pending_confirmation"] = None

    await store.save_profile(user)
    return user.model_dump()


# --- Commerce REST API ---


def _handle_commerce_error(exc: commerce.CommerceError):
    status_code = 400
    if exc.code in ("RESTAURANT_NOT_FOUND", "DISH_NOT_FOUND", "ORDER_NOT_FOUND"):
        status_code = 404
    elif exc.code in ("UNAUTHORIZED",):
        status_code = 401
    return JSONResponse(exc.to_dict(), status_code=status_code)


@app.get("/api/restaurants")
async def rest_search(
    query: Optional[str] = None,
    cuisine: Optional[str] = None,
    diet: Optional[DietType] = None,
    max_price: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    limit: int = Query(default=10, ge=1, le=25),
    user: UserProfile = Depends(auth.get_current_user),
):
    return await commerce.search_restaurants(
        user=user,
        query=query,
        cuisine=cuisine,
        diet=diet,
        max_price=max_price,
        min_rating=min_rating,
        max_eta=max_eta,
        min_spice=min_spice,
        max_spice=max_spice,
        limit=limit,
    )


@app.get("/api/restaurants/{restaurant_id}/menu")
async def rest_menu(restaurant_id: str, user: UserProfile = Depends(auth.get_current_user)):
    try:
        return await commerce.get_menu(user=user, restaurant_id=restaurant_id)
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


class CartMutateRequest(BaseModel):
    dish_id: str
    quantity: int = 1
    action: str = "add"
    replace_dish_id: Optional[str] = None
    exclude_allergens: Optional[list[str]] = None
    order_budget: Optional[int] = None
    replace_cart: bool = False


@app.get("/api/cart")
async def rest_get_cart(user: UserProfile = Depends(auth.get_current_user)):
    return await commerce.view_cart(user=user)


@app.post("/api/cart")
async def rest_mutate_cart(req: CartMutateRequest, user: UserProfile = Depends(auth.get_current_user)):
    try:
        res = await commerce.add_to_cart(
            user=user,
            dish_id=req.dish_id,
            quantity=req.quantity,
            action=req.action,
            replace_dish_id=req.replace_dish_id,
            exclude_allergens=req.exclude_allergens,
            order_budget=req.order_budget,
            replace_cart=req.replace_cart,
        )
        genie.get_session(user.user_id)["pending_confirmation"] = None
        return res
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


@app.post("/api/cart/clear")
async def rest_clear_cart(user: UserProfile = Depends(auth.get_current_user)):
    from app.models import Cart
    store = get_storage()
    cart = await store.get_cart(user.user_id)
    new_cart = Cart(user_id=user.user_id, active_exclusions=cart.active_exclusions, version=cart.version + 1)
    await store.save_cart(new_cart)
    genie.get_session(user.user_id)["pending_confirmation"] = None
    return await commerce.view_cart(user=user)


@app.post("/api/chat/reset")
async def chat_reset(user: UserProfile = Depends(auth.get_current_user)):
    genie.reset_session(user.user_id)
    return {"ok": True}


@app.post("/api/orders/preview")
async def rest_preview_order(user: UserProfile = Depends(auth.get_current_user)):
    try:
        prev = await commerce.preview_order(user=user)
        genie.get_session(user.user_id)["pending_confirmation"] = {
            "confirmation_id": prev["confirmation_id"],
            "total": prev["total"],
            "eta_minutes": prev["eta_minutes"],
            "restaurant_name": prev["restaurant_name"],
            "items": prev["items"],
            "requires_high_value_confirm": prev.get("requires_high_value_confirm", False),
            "stage": "initial",
        }
        return prev
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


class BudgetReviseRequest(BaseModel):
    budget: int


@app.post("/api/cart/budget")
async def rest_revise_budget(req: BudgetReviseRequest, user: UserProfile = Depends(auth.get_current_user)):
    try:
        res = await commerce.revise_order_budget(user=user, new_budget=req.budget)
        genie.get_session(user.user_id)["pending_confirmation"] = None
        return res
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str


@app.post("/api/orders/place")
async def rest_place_order(req: PlaceOrderRequest, user: UserProfile = Depends(auth.get_current_user)):
    try:
        return await commerce.place_order(user=user, confirmation_id=req.confirmation_id)
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


@app.get("/api/orders")
async def rest_list_orders(user: UserProfile = Depends(auth.get_current_user)):
    orders = await get_storage().list_orders(user.user_id)
    out = []
    for o in orders:
        d = o.model_dump()
        d["status"] = commerce.compute_order_status(o).value
        out.append(d)
    return {"ok": True, "orders": out}


@app.get("/api/orders/{order_id}")
async def rest_track_order(order_id: str, user: UserProfile = Depends(auth.get_current_user)):
    try:
        return await commerce.track_order(user=user, order_id=order_id)
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


@app.post("/api/orders/{order_id}/cancel")
async def rest_cancel_order(order_id: str, user: UserProfile = Depends(auth.get_current_user)):
    try:
        return await commerce.cancel_order(user=user, order_id=order_id)
    except commerce.CommerceError as exc:
        return _handle_commerce_error(exc)


@app.get("/api/orders/{order_id}/events")
async def order_events_sse(order_id: str, token: str = Query(...)):
    """Authenticated SSE stream pushing live order status changes (G3)."""
    user = await auth.verify_bearer_token(token)

    async def event_stream():
        last_status = None
        while True:
            try:
                info = await commerce.track_order(user=user, order_id=order_id)
            except commerce.CommerceError as exc:
                yield f"data: {json.dumps(exc.to_dict())}\n\n"
                break
            status = info["status"]
            if status != last_status:
                last_status = status
                yield f"data: {json.dumps(info)}\n\n"
            if status in ("DELIVERED", "CANCELLED"):
                break
            await asyncio.sleep(2.5)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# --- Genie Chat (SSE) ---


class ChatRequest(BaseModel):
    message: str = ""
    confirm_action: bool = False
    confirmation_id: Optional[str] = None


@app.post("/api/chat")
async def chat_endpoint(
    req: ChatRequest,
    request: Request,
    user: UserProfile = Depends(auth.get_current_user),
):
    auth_header = request.headers.get("authorization", "")
    token = auth_header.split(" ", 1)[1].strip()
    base_url = str(request.base_url).rstrip("/")
    mcp_url = f"{base_url}/mcp"

    async def sse_gen():
        try:
            async for ev in genie.run_chat_turn(
                user=user,
                bearer_token=token,
                user_message=req.message,
                confirm_action=req.confirm_action,
                confirmation_id_override=req.confirmation_id,
                mcp_url=mcp_url,
            ):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as exc:
            err_ev = {"type": "error", "error_code": "CHAT_ERROR", "message": str(exc)}
            yield f"data: {json.dumps(err_ev, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'token', 'text': f'⚠️ Error: {exc}'}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'order_placed': None})}\n\n"

    return StreamingResponse(sse_gen(), media_type="text/event-stream")


# --- Static Frontend ---

STATIC_DIR = BASE_DIR / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))
