"""Storage abstraction supporting Firestore (production) and in-memory (tests/local)."""

import asyncio
import json
from abc import ABC, abstractmethod
from typing import Optional

from app.config import get_settings
from app.models import Cart, ConfirmationRecord, Order, UserProfile


class StorageError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class StorageBackend(ABC):
    """Abstract persistence interface for users, carts, confirmations, orders, and eval sessions."""

    @abstractmethod
    async def get_profile(self, user_id: str) -> Optional[UserProfile]: ...

    @abstractmethod
    async def save_profile(self, profile: UserProfile) -> None: ...

    @abstractmethod
    async def get_cart(self, user_id: str) -> Cart: ...

    @abstractmethod
    async def save_cart(self, cart: Cart) -> None: ...

    @abstractmethod
    async def save_confirmation(self, record: ConfirmationRecord) -> None: ...

    @abstractmethod
    async def get_confirmation(self, confirmation_id: str) -> Optional[ConfirmationRecord]: ...

    @abstractmethod
    async def consume_confirmation_and_create_order(
        self,
        confirmation_id: str,
        user_id: str,
        order: Optional[Order],
        next_stage_record: Optional[ConfirmationRecord] = None,
    ) -> ConfirmationRecord:
        """Atomically mark confirmation used and either create an order or save second-stage confirmation."""

    @abstractmethod
    async def get_order(self, order_id: str) -> Optional[Order]: ...

    @abstractmethod
    async def list_orders(self, user_id: str, limit: int = 20) -> list[Order]: ...

    @abstractmethod
    async def cancel_order_record(self, order_id: str, user_id: str, cancelled_at: float) -> Order: ...

    @abstractmethod
    async def save_eval_session(self, token_digest: str, user_id: str, expires_at: float) -> None: ...

    @abstractmethod
    async def get_eval_session(self, token_digest: str) -> Optional[dict]: ...


class MemoryStorage(StorageBackend):
    """Thread/async-safe in-memory storage for unit tests and local dev without Firebase."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.profiles: dict[str, UserProfile] = {}
        self.carts: dict[str, Cart] = {}
        self.confirmations: dict[str, ConfirmationRecord] = {}
        self.orders: dict[str, Order] = {}
        self.eval_sessions: dict[str, dict] = {}

    async def get_profile(self, user_id: str) -> Optional[UserProfile]:
        p = self.profiles.get(user_id)
        return p.model_copy(deep=True) if p else None

    async def save_profile(self, profile: UserProfile) -> None:
        async with self._lock:
            self.profiles[profile.user_id] = profile.model_copy(deep=True)

    async def get_cart(self, user_id: str) -> Cart:
        c = self.carts.get(user_id)
        if c is None:
            return Cart(user_id=user_id)
        return c.model_copy(deep=True)

    async def save_cart(self, cart: Cart) -> None:
        async with self._lock:
            self.carts[cart.user_id] = cart.model_copy(deep=True)

    async def save_confirmation(self, record: ConfirmationRecord) -> None:
        async with self._lock:
            self.confirmations[record.confirmation_id] = record.model_copy(deep=True)

    async def get_confirmation(self, confirmation_id: str) -> Optional[ConfirmationRecord]:
        rec = self.confirmations.get(confirmation_id)
        return rec.model_copy(deep=True) if rec else None

    async def consume_confirmation_and_create_order(
        self,
        confirmation_id: str,
        user_id: str,
        order: Optional[Order],
        next_stage_record: Optional[ConfirmationRecord] = None,
    ) -> ConfirmationRecord:
        async with self._lock:
            rec = self.confirmations.get(confirmation_id)
            if rec is None or rec.user_id != user_id:
                raise StorageError("INVALID_CONFIRMATION", "Confirmation ID not found.")
            if rec.used:
                raise StorageError("CONFIRMATION_USED", "Confirmation ID has already been used.")
            rec.used = True
            self.confirmations[confirmation_id] = rec
            if next_stage_record is not None:
                self.confirmations[next_stage_record.confirmation_id] = next_stage_record.model_copy(deep=True)
            if order is not None:
                self.orders[order.order_id] = order.model_copy(deep=True)
                self.carts[user_id] = Cart(user_id=user_id, version=rec.cart_version + 1)
            return rec.model_copy(deep=True)

    async def get_order(self, order_id: str) -> Optional[Order]:
        o = self.orders.get(order_id)
        return o.model_copy(deep=True) if o else None

    async def list_orders(self, user_id: str, limit: int = 20) -> list[Order]:
        items = [o.model_copy(deep=True) for o in self.orders.values() if o.user_id == user_id]
        items.sort(key=lambda x: x.placed_at, reverse=True)
        return items[:limit]

    async def cancel_order_record(self, order_id: str, user_id: str, cancelled_at: float) -> Order:
        async with self._lock:
            o = self.orders.get(order_id)
            if o is None or o.user_id != user_id:
                raise StorageError("ORDER_NOT_FOUND", "Order not found.")
            if o.cancelled_at is not None:
                raise StorageError("ALREADY_CANCELLED", "Order is already cancelled.")
            o.cancelled_at = cancelled_at
            self.orders[order_id] = o
            return o.model_copy(deep=True)

    async def save_eval_session(self, token_digest: str, user_id: str, expires_at: float) -> None:
        async with self._lock:
            self.eval_sessions[token_digest] = {"user_id": user_id, "expires_at": expires_at}

    async def get_eval_session(self, token_digest: str) -> Optional[dict]:
        return self.eval_sessions.get(token_digest)


class FirestoreStorage(StorageBackend):
    """Firestore-backed persistence using firebase-admin transactions."""

    def __init__(self, db) -> None:
        self.db = db

    async def get_profile(self, user_id: str) -> Optional[UserProfile]:
        def _run():
            doc = self.db.collection("users").document(user_id).get()
            return UserProfile(**doc.to_dict()) if doc.exists else None
        return await asyncio.to_thread(_run)

    async def save_profile(self, profile: UserProfile) -> None:
        def _run():
            self.db.collection("users").document(profile.user_id).set(profile.model_dump())
        await asyncio.to_thread(_run)

    async def get_cart(self, user_id: str) -> Cart:
        def _run():
            doc = self.db.collection("carts").document(user_id).get()
            return Cart(**doc.to_dict()) if doc.exists else Cart(user_id=user_id)
        return await asyncio.to_thread(_run)

    async def save_cart(self, cart: Cart) -> None:
        def _run():
            self.db.collection("carts").document(cart.user_id).set(cart.model_dump())
        await asyncio.to_thread(_run)

    async def save_confirmation(self, record: ConfirmationRecord) -> None:
        def _run():
            self.db.collection("confirmations").document(record.confirmation_id).set(record.model_dump())
        await asyncio.to_thread(_run)

    async def get_confirmation(self, confirmation_id: str) -> Optional[ConfirmationRecord]:
        def _run():
            doc = self.db.collection("confirmations").document(confirmation_id).get()
            return ConfirmationRecord(**doc.to_dict()) if doc.exists else None
        return await asyncio.to_thread(_run)

    async def consume_confirmation_and_create_order(
        self,
        confirmation_id: str,
        user_id: str,
        order: Optional[Order],
        next_stage_record: Optional[ConfirmationRecord] = None,
    ) -> ConfirmationRecord:
        from google.cloud import firestore

        def _run():
            tx = self.db.transaction()
            conf_ref = self.db.collection("confirmations").document(confirmation_id)

            @firestore.transactional
            def _in_tx(transaction):
                snap = conf_ref.get(transaction=transaction)
                if not snap.exists:
                    raise StorageError("INVALID_CONFIRMATION", "Confirmation ID not found.")
                rec = ConfirmationRecord(**snap.to_dict())
                if rec.user_id != user_id:
                    raise StorageError("INVALID_CONFIRMATION", "Confirmation ID not found.")
                if rec.used:
                    raise StorageError("CONFIRMATION_USED", "Confirmation ID has already been used.")
                transaction.update(conf_ref, {"used": True})
                if next_stage_record is not None:
                    next_ref = self.db.collection("confirmations").document(next_stage_record.confirmation_id)
                    transaction.set(next_ref, next_stage_record.model_dump())
                if order is not None:
                    order_ref = self.db.collection("orders").document(order.order_id)
                    transaction.set(order_ref, order.model_dump())
                    cart_ref = self.db.collection("carts").document(user_id)
                    transaction.set(cart_ref, Cart(user_id=user_id, version=rec.cart_version + 1).model_dump())
                rec.used = True
                return rec

            return _in_tx(tx)

        return await asyncio.to_thread(_run)

    async def get_order(self, order_id: str) -> Optional[Order]:
        def _run():
            doc = self.db.collection("orders").document(order_id).get()
            return Order(**doc.to_dict()) if doc.exists else None
        return await asyncio.to_thread(_run)

    async def list_orders(self, user_id: str, limit: int = 20) -> list[Order]:
        def _run():
            q = self.db.collection("orders").where("user_id", "==", user_id)
            docs = [Order(**d.to_dict()) for d in q.stream()]
            docs.sort(key=lambda x: x.placed_at, reverse=True)
            return docs[:limit]
        return await asyncio.to_thread(_run)

    async def cancel_order_record(self, order_id: str, user_id: str, cancelled_at: float) -> Order:
        def _run():
            ref = self.db.collection("orders").document(order_id)
            snap = ref.get()
            if not snap.exists:
                raise StorageError("ORDER_NOT_FOUND", "Order not found.")
            o = Order(**snap.to_dict())
            if o.user_id != user_id:
                raise StorageError("ORDER_NOT_FOUND", "Order not found.")
            if o.cancelled_at is not None:
                raise StorageError("ALREADY_CANCELLED", "Order is already cancelled.")
            ref.update({"cancelled_at": cancelled_at})
            o.cancelled_at = cancelled_at
            return o
        return await asyncio.to_thread(_run)

    async def save_eval_session(self, token_digest: str, user_id: str, expires_at: float) -> None:
        def _run():
            self.db.collection("eval_sessions").document(token_digest).set(
                {"user_id": user_id, "expires_at": expires_at}
            )
        await asyncio.to_thread(_run)

    async def get_eval_session(self, token_digest: str) -> Optional[dict]:
        def _run():
            doc = self.db.collection("eval_sessions").document(token_digest).get()
            return doc.to_dict() if doc.exists else None
        return await asyncio.to_thread(_run)


_firebase_app = None
_storage_instance: Optional[StorageBackend] = None


def init_firebase_if_configured():
    """Initialize firebase_admin once if credentials are present."""
    global _firebase_app
    if _firebase_app is not None:
        return _firebase_app
    settings = get_settings()
    import firebase_admin
    from firebase_admin import credentials

    if firebase_admin._apps:
        _firebase_app = firebase_admin.get_app()
        return _firebase_app

    if settings.firebase_service_account_json:
        cred_dict = json.loads(settings.firebase_service_account_json)
        cred = credentials.Certificate(cred_dict)
        _firebase_app = firebase_admin.initialize_app(cred)
    elif settings.firebase_service_account_path:
        cred = credentials.Certificate(settings.firebase_service_account_path)
        _firebase_app = firebase_admin.initialize_app(cred)
    return _firebase_app


def get_storage() -> StorageBackend:
    global _storage_instance
    if _storage_instance is not None:
        return _storage_instance
    settings = get_settings()
    if settings.storage_backend.lower() == "firestore":
        app = init_firebase_if_configured()
        if app is None:
            raise RuntimeError("STORAGE_BACKEND=firestore requires Firebase service account credentials.")
        from firebase_admin import firestore
        _storage_instance = FirestoreStorage(firestore.client(app))
    else:
        _storage_instance = MemoryStorage()
    return _storage_instance


def set_storage_for_tests(storage: StorageBackend) -> None:
    global _storage_instance
    _storage_instance = storage
