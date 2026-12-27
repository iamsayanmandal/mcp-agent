"""Pydantic data models for Twiggy Genie."""

from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class DietType(str, Enum):
    VEG = "veg"
    JAIN = "jain"
    EGGETARIAN = "eggetarian"
    NONVEG = "nonveg"


class VegType(str, Enum):
    VEG = "veg"
    EGG = "egg"
    NONVEG = "nonveg"


class OrderStatus(str, Enum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str = ""  # Internal only; never exposed to AI/MCP tools
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int


class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int = Field(gt=0)
    prep_minutes: int = Field(ge=0)
    rating: float


class UserProfile(BaseModel):
    user_id: str
    email: str = ""
    name: str = ""
    city: str = "Bengaluru"
    address: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None
    is_estimated_location: bool = True
    diet: DietType = DietType.VEG
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = Field(default=500, gt=0)
    profile_version: int = 1
    is_eval: bool = False


class CartItem(BaseModel):
    dish_id: str
    name: str
    price: int
    quantity: int = Field(gt=0)
    prep_minutes: int
    veg_type: VegType
    jain_friendly: bool
    spice_level: int
    allergens: list[str]


class Cart(BaseModel):
    user_id: str
    restaurant_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    items: list[CartItem] = Field(default_factory=list)
    active_exclusions: list[str] = Field(default_factory=list)
    active_budget: Optional[int] = None
    version: int = 1


class ConfirmationRecord(BaseModel):
    confirmation_id: str
    user_id: str
    cart_version: int
    profile_version: int
    restaurant_id: str
    restaurant_name: str
    items: list[CartItem]
    total: int
    eta_minutes: int
    eta_is_estimate: bool = True
    address_snapshot: str
    created_at: float
    expires_at: float
    stage: str = "initial"  # "initial" or "high_value_final"
    used: bool = False


class Order(BaseModel):
    order_id: str
    user_id: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartItem]
    total: int
    eta_minutes: int
    eta_is_estimate: bool = True
    address_snapshot: str
    placed_at: float
    cancelled_at: Optional[float] = None


class EvalTokenRequest(BaseModel):
    diet: DietType = DietType.VEG
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = Field(default=500, gt=0)


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    city: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    diet: Optional[DietType] = None
    allergens: Optional[list[str]] = None
    default_budget: Optional[int] = Field(default=None, gt=0)
