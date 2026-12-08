"""Python client for the Shipink shipping API (https://docs.shipink.io/api). ::

    from shipink import Shipink

    shipink = Shipink("user@example.com", "password", environment="test")
    order = shipink.orders.create({...})

``AsyncShipink`` offers the same calls for asyncio. The request and answer types
(``Order``, ``ShipmentCreateRequest``, ...) are in ``shipink.types``.
"""

from ._async_client import AsyncShipink
from ._client import Shipink
from ._core import VERSION as __version__
from .errors import ErrorCode, ShipinkAuthError, ShipinkError, ShipinkTimeoutError
from .types import Page, TrackingStatusCode, has_price, is_label_ready, requires_card

__all__ = [
    "AsyncShipink",
    "ErrorCode",
    "Page",
    "Shipink",
    "ShipinkAuthError",
    "ShipinkError",
    "ShipinkTimeoutError",
    "TrackingStatusCode",
    "__version__",
    "has_price",
    "is_label_ready",
    "requires_card",
]
