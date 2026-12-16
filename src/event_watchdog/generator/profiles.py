"""Baseline behavior of the five simulated services."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ServiceProfile:
    name: str
    rpm: float  # requests per minute at a daily-pattern factor of 1.0 and rate scale 1.0
    error_rate: float  # baseline share of requests that log an ERROR
    warn_rate: float
    latency_ms: float  # median latency
    info_messages: tuple[str, ...]
    warn_messages: tuple[str, ...]
    error_messages: tuple[str, ...]  # "normal" background errors; known signatures


SERVICES: dict[str, ServiceProfile] = {
    p.name: p
    for p in (
        ServiceProfile(
            "gateway", 100, 0.005, 0.02, 40,
            ("GET /api/products 200", "GET /api/cart 200", "POST /api/checkout 200"),
            ("Slow upstream response from {dep}", "Rate limit close for client"),
            ("Upstream connection reset", "Request body too large"),
        ),
        ServiceProfile(
            "checkout", 50, 0.010, 0.02, 120,
            ("Order created", "Cart validated", "Checkout session started"),
            ("Retrying inventory reservation", "Coupon lookup slow"),
            ("Order validation failed: missing address", "Cart not found"),
        ),
        ServiceProfile(
            "payments", 40, 0.010, 0.02, 180,
            ("Payment authorized", "Refund processed", "Payment intent created"),
            ("Card processor latency high", "3DS challenge retry"),
            ("Card declined by issuer", "Invalid card number"),
        ),
        ServiceProfile(
            "auth", 60, 0.005, 0.01, 25,
            ("Token issued", "Session refreshed", "Login succeeded"),
            ("Password attempt limit near", "Token close to expiry"),
            ("Invalid credentials", "Token signature mismatch"),
        ),
        ServiceProfile(
            "inventory", 50, 0.008, 0.02, 60,
            ("Stock reserved", "Stock released", "Catalog synced"),
            ("Cache miss rate high", "Reservation contention"),
            ("SKU not found", "Reservation conflict"),
        ),
    )
}  # fmt: skip

# Who suffers when a service fails (used by dependency_timeout).
DEPENDENTS: dict[str, tuple[str, ...]] = {
    "payments": ("checkout",),
    "inventory": ("checkout",),
    "auth": ("gateway",),
    "checkout": ("gateway",),
    "gateway": (),
}
