"""Authentication: Firebase ID token verification + eval/session bearer tokens."""

import asyncio
import hashlib
import secrets
import time
from typing import Optional

import jwt
from fastapi import Header, HTTPException, status

from app.catalogue import resolve_city_coords
from app.config import get_settings
from app.models import EvalTokenRequest, UserProfile
from app.safety import normalize_allergen_list
from app.storage import get_storage, init_firebase_if_configured


class AuthError(HTTPException):
    def __init__(self, detail: str = "Invalid or missing bearer token.") -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"},
        )


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_eval_jwt(user_id: str, expires_at: float) -> str:
    settings = get_settings()
    payload = {
        "sub": user_id,
        "type": "eval",
        "iat": int(time.time()),
        "exp": int(expires_at),
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, settings.auth_secret, algorithm="HS256")


async def create_eval_user_and_token(req: EvalTokenRequest) -> dict:
    """Create a fresh isolated eval user profile and return {"token": ...}."""
    storage = get_storage()
    user_id = f"eval_{secrets.token_hex(10)}"
    lat, lng, is_est = resolve_city_coords(req.city, None, None)

    profile = UserProfile(
        user_id=user_id,
        email=f"{user_id}@eval.twiggy.local",
        name="Eval User",
        city=req.city,
        address=f"{req.city} City Centre (Eval Estimate)",
        lat=lat,
        lng=lng,
        is_estimated_location=is_est,
        diet=req.diet,
        allergens=normalize_allergen_list(req.allergens),
        default_budget=req.budget,
        profile_version=1,
        is_eval=True,
    )
    await storage.save_profile(profile)

    expires_at = time.time() + 7200  # 2 hours
    token = issue_eval_jwt(user_id, expires_at)
    await storage.save_eval_session(_hash_token(token), user_id, expires_at)
    return {"token": token}


async def verify_bearer_token(token: str) -> UserProfile:
    """Verify either an eval JWT or a Firebase ID token and return the UserProfile."""
    if not token:
        raise AuthError("Missing bearer token.")

    settings = get_settings()
    storage = get_storage()

    # 1. Try eval/session JWT first
    try:
        payload = jwt.decode(token, settings.auth_secret, algorithms=["HS256"])
        if payload.get("type") == "eval":
            user_id = payload.get("sub")
            session = await storage.get_eval_session(_hash_token(token))
            if not session or session.get("user_id") != user_id:
                raise AuthError("Eval session not found.")
            if float(session.get("expires_at", 0)) < time.time():
                raise AuthError("Eval token expired.")
            profile = await storage.get_profile(user_id)
            if not profile:
                raise AuthError("Eval user profile missing.")
            return profile
    except jwt.InvalidTokenError:
        pass

    # 2. Try Firebase ID token if Firebase Admin is configured
    fb_app = init_firebase_if_configured()
    if fb_app is not None:
        try:
            from firebase_admin import auth as fb_auth

            decoded = await asyncio.to_thread(fb_auth.verify_id_token, token)
            uid = decoded["uid"]
            email = decoded.get("email", "")
            profile = await storage.get_profile(uid)
            if profile is None:
                lat, lng, is_est = resolve_city_coords("Bengaluru", None, None)
                profile = UserProfile(
                    user_id=uid,
                    email=email,
                    name=decoded.get("name", email.split("@")[0] if email else "Twiggy User"),
                    city="Bengaluru",
                    address="",
                    lat=lat,
                    lng=lng,
                    is_estimated_location=is_est,
                )
                await storage.save_profile(profile)
            return profile
        except Exception as exc:
            raise AuthError(f"Invalid Firebase token: {exc}") from exc

    raise AuthError("Invalid bearer token.")


async def get_current_user(authorization: Optional[str] = Header(default=None)) -> UserProfile:
    """FastAPI dependency extracting and verifying Authorization: Bearer <token>."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("Authorization header must be 'Bearer <token>'.")
    token = authorization.split(" ", 1)[1].strip()
    return await verify_bearer_token(token)
