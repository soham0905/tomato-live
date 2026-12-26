"""Request and response shapes form the public API contract."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class Coordinates(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    role: Literal["customer", "restaurant", "rider"]
    display_name: str = Field(min_length=2, max_length=120)
    location: Coordinates | None = None
    capacity: int = Field(default=1, ge=1, le=3)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ActorProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: EmailStr
    role: str
    display_name: str
    capacity: int


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    actor: ActorProfile


class OrderItem(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    quantity: int = Field(ge=1, le=50)
    unit_price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


class CreateOrderRequest(BaseModel):
    restaurant_id: str = Field(min_length=36, max_length=36)
    dropoff_lat: float = Field(ge=-90, le=90)
    dropoff_lng: float = Field(ge=-180, le=180)
    items: list[OrderItem] = Field(min_length=1, max_length=30)


class OrderResponse(BaseModel):
    id: str
    status: str
    total: Decimal
    restaurant_id: str
    customer_id: str
    rider_id: str | None


class StatusUpdateRequest(BaseModel):
    status: Literal["READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


class RiderLocationRequest(Coordinates):
    speed_kmh: float = Field(default=0, ge=0, le=160)


class RiderLocationResponse(BaseModel):
    rider_id: str
    online: bool
    lat: float | None
    lng: float | None


class PaymentWebhook(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: Literal["payment.succeeded"]
    data: dict


class EvalActorsRequest(BaseModel):
    riders: int = Field(ge=0, le=200)
    restaurants: int = Field(ge=0, le=100)
    customers: int = Field(ge=0, le=400)
    near: Coordinates
    rider_capacity: int = Field(default=2, ge=1, le=3)


class EvalActor(BaseModel):
    id: str
    token: str
    capacity: int | None = None


class EvalActorsResponse(BaseModel):
    riders: list[EvalActor]
    restaurants: list[EvalActor]
    customers: list[EvalActor]


class OfferResponse(BaseModel):
    offer_id: str
    order_id: str


class RiderOffersResponse(BaseModel):
    offers: list[OfferResponse]


class SupportAskRequest(BaseModel):
    order_id: str
    question: str = Field(min_length=3, max_length=500)


class SupportAskResponse(BaseModel):
    answer: str
    delay_reason: str
    sources: list[str]

