from __future__ import annotations

import asyncio
import time
from types import TracebackType
from typing import Any, AsyncIterator, Awaitable, Callable, List, Mapping, Optional, Tuple, Type
from urllib.parse import quote

import httpx

from . import _core
from .errors import ShipinkAuthError, ShipinkError, ShipinkTimeoutError
from .types import (
    AddressBookEntry,
    AddressBookRequest,
    Card,
    Carrier,
    CarrierAccount,
    CarrierService,
    Order,
    OrderCreateRequest,
    OrderUpdateRequest,
    Page,
    Rate,
    RateRequest,
    Shipment,
    ShipmentCreateRequest,
    Tracking,
    Warehouse,
    WarehouseRequest,
)

Filters = Optional[Mapping[str, Optional[str]]]


class _AsyncTransport:
    """The async twin of ``_client._Transport``; the rules live in ``_core``."""

    def __init__(
        self,
        config: _core.Config,
        http: httpx.AsyncClient,
        now: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self.config = config
        self._http = http
        self._now = now
        self._sleep = sleep
        self._state = _core.TokenState()
        self._lock: Optional[asyncio.Lock] = None

    # ─── Token ───────────────────────────────────────────────────────────────

    async def _token(self) -> str:
        """Logs in once, keeps the token, and renews it shortly before it expires.

        Tasks that arrive during a renewal wait for it instead of starting their own.
        """
        state = self._state
        if state.valid(self._now()):
            return state.access  # type: ignore[return-value]

        if self._lock is None:
            self._lock = asyncio.Lock()  # created here so it belongs to the running loop
        async with self._lock:
            state = self._state
            if state.valid(self._now()):
                return state.access  # type: ignore[return-value]

            token = None
            if state.refresh:
                try:
                    token = await self._request_token({"refresh_token": state.refresh})
                except ShipinkAuthError:
                    # The refresh token expired too: full login, and do not offer it again.
                    self._state = _core.TokenState()
            if token is None:
                token = await self._request_token(
                    {"username": self.config.username, "password": self.config.password}
                )

            self._state = _core.new_token_state(token, self._now())
            return self._state.access  # type: ignore[return-value]

    def _invalidate(self, token: str) -> None:
        if self._state.access == token:
            self._state = self._state.without_access()

    async def _request_token(self, payload: Mapping[str, str]) -> Mapping[str, Any]:
        status, content = await self._raw("POST", "/token", None, _core.encode(payload), self.config.timeout, None)
        return _core.read_token(status, content)

    # ─── Requests ────────────────────────────────────────────────────────────

    async def _raw(
        self,
        method: str,
        path: str,
        token: Optional[str],
        content: Optional[bytes],
        timeout: float,
        language: Optional[str],
    ) -> Tuple[int, bytes]:
        try:
            response = await self._http.request(
                method,
                self.config.base_url + path,
                headers=_core.headers(token, content is not None, language),
                content=content,
                timeout=timeout,
            )
        except httpx.TimeoutException as error:
            raise ShipinkTimeoutError(method, path, timeout) from error
        return response.status_code, response.content

    async def send(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        timeout: Optional[float] = None,
        language: Optional[str] = None,
    ) -> Tuple[Any, Optional[int]]:
        content = _core.encode(body)
        timeout = timeout or self.config.timeout
        is_read = method == "GET"
        reauthenticated = False
        attempt = 0

        while True:
            token = await self._token()
            try:
                status, answer = await self._raw(method, path, token, content, timeout, language)
            except httpx.TransportError:
                # A read that failed on the network is always safe to repeat. (A timeout is not
                # repeated: it was turned into ShipinkTimeoutError above.)
                if not (is_read and attempt < self.config.max_retries):
                    raise
                await self._sleep(_core.backoff(attempt))
                attempt += 1
                continue

            if status == 401 and not reauthenticated:
                # The token was rejected before its time: get a new one and try once more.
                reauthenticated = True
                self._invalidate(token)
                continue

            try:
                return _core.decode(status, answer)
            except ShipinkError as error:
                retry = error.retryable or (is_read and _core.is_gateway_error(status))
                if not (retry and attempt < self.config.max_retries):
                    raise
            await self._sleep(_core.backoff(attempt))
            attempt += 1

    # ─── What the resources call ─────────────────────────────────────────────

    async def one(self, method: str, path: str, body: Any = None, **options: Any) -> Any:
        data, _ = await self.send(method, path, body, **options)
        return _core.require(data, path)

    async def many(self, method: str, path: str, body: Any = None) -> List[Any]:
        data, _ = await self.send(method, path, body)
        return data if isinstance(data, list) else []

    async def remove(self, path: str) -> None:
        await self.send("DELETE", path)

    async def page(self, path: str, page: int, limit: int, filters: Filters = None) -> Page[Any]:
        data, total = await self.send("GET", _core.page_path(path, page, limit, filters))
        return _core.make_page(data, total, page, limit)

    async def all(self, path: str, filters: Filters = None) -> AsyncIterator[Any]:
        number = 1
        while True:
            result = await self.page(path, number, 100, filters)
            for item in result.items:
                yield item
            if not result.has_more:
                return
            number += 1


class AsyncOrders:
    """Orders. An order must exist before a shipment can be created for it."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, page: int = 1, limit: int = 10) -> Page[Order]:
        """One page of orders. ``limit`` is at most 100."""
        return await self._t.page("/orders", page, limit)

    def all(self) -> AsyncIterator[Order]:
        """Every order, fetched page by page as you iterate (``async for``)."""
        return self._t.all("/orders")

    async def get(self, order_id: str) -> Order:
        return await self._t.one("GET", _core.path_id("/orders", order_id))  # type: ignore[no-any-return]

    async def create(self, order: OrderCreateRequest) -> Order:
        return await self._t.one("POST", "/orders", order)  # type: ignore[no-any-return]

    async def update(self, order_id: str, changes: OrderUpdateRequest) -> Order:
        return await self._t.one("PUT", _core.path_id("/orders", order_id), changes)  # type: ignore[no-any-return]

    async def delete(self, order_id: str) -> None:
        await self._t.remove(_core.path_id("/orders", order_id))


class AsyncShipments:
    """Shipments and their labels."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, page: int = 1, limit: int = 10) -> Page[Shipment]:
        """One page of shipments. ``limit`` is at most 100."""
        return await self._t.page("/shipments", page, limit)

    def all(self) -> AsyncIterator[Shipment]:
        """Every shipment, fetched page by page as you iterate (``async for``)."""
        return self._t.all("/shipments")

    async def get(self, shipment_id: str) -> Shipment:
        return await self._t.one("GET", _core.path_id("/shipments", shipment_id))  # type: ignore[no-any-return]

    async def create(self, shipment: ShipmentCreateRequest, *, label_language: Optional[str] = None) -> Shipment:
        """Creates a shipment and its label. It waits for the carrier and can take up to 45 seconds.

        It is not idempotent. It is repeated automatically only when the API says no shipment was
        created (``ShipinkError.retryable``). If it ends in a ``ShipinkTimeoutError`` or a network
        error, the shipment may exist: look for your order in ``list()`` before sending it again,
        or you may buy a second label.

        :param label_language: language of the label, ``"tr"`` or ``"en"``.
        """
        return await self._t.one(  # type: ignore[no-any-return]
            "POST", "/shipments", shipment, timeout=self._t.config.shipment_timeout, language=label_language
        )

    async def delete(self, shipment_id: str) -> None:
        """Cancels a shipment.

        Only pending or cancelled shipments can be deleted; one that was handed to the carrier or
        delivered answers ``INVALID_INPUT``.
        """
        await self._t.remove(_core.path_id("/shipments", shipment_id))


class AsyncRates:
    """Shipping prices."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def calculate(self, request: RateRequest) -> List[Rate]:
        """Prices from the carriers available for these packages and this recipient.

        Prices exclude VAT, and a price of 0 means "no price for this route" (see ``has_price``).
        """
        return await self._t.many("POST", "/rates", request)


class AsyncTrackings:
    """Delivery status."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def get(self, tracking_number: str) -> Tracking:
        """:param tracking_number: ``shipment["tracking"]["id"]``"""
        return await self._t.one("GET", _core.path_id("/trackings", tracking_number))  # type: ignore[no-any-return]


class AsyncAddresses:
    """The address book: saved customer and recipient addresses."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(
        self,
        *,
        page: int = 1,
        limit: int = 10,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        email: Optional[str] = None,
    ) -> Page[AddressBookEntry]:
        """One page of the address book, optionally filtered by name, main phone or main e-mail."""
        return await self._t.page("/addresses", page, limit, {"name": name, "phone": phone, "email": email})

    def all(
        self, *, name: Optional[str] = None, phone: Optional[str] = None, email: Optional[str] = None
    ) -> AsyncIterator[AddressBookEntry]:
        """Every matching entry, fetched page by page as you iterate (``async for``)."""
        return self._t.all("/addresses", {"name": name, "phone": phone, "email": email})

    async def get(self, address_id: str) -> AddressBookEntry:
        return await self._t.one("GET", _core.path_id("/addresses", address_id))  # type: ignore[no-any-return]

    async def create(self, entry: AddressBookRequest) -> AddressBookEntry:
        return await self._t.one("POST", "/addresses", entry)  # type: ignore[no-any-return]

    async def update(self, address_id: str, changes: AddressBookRequest) -> AddressBookEntry:
        """Only the fields you send are changed."""
        return await self._t.one("PUT", _core.path_id("/addresses", address_id), changes)  # type: ignore[no-any-return]

    async def delete(self, address_id: str) -> None:
        await self._t.remove(_core.path_id("/addresses", address_id))


class AsyncWarehouses:
    """Warehouses: the addresses you ship from."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, page: int = 1, limit: int = 10) -> Page[Warehouse]:
        """One page of warehouses. ``limit`` is at most 100."""
        return await self._t.page("/warehouses", page, limit)

    def all(self) -> AsyncIterator[Warehouse]:
        """Every warehouse, fetched page by page as you iterate (``async for``)."""
        return self._t.all("/warehouses")

    async def get(self, warehouse_id: str) -> Warehouse:
        return await self._t.one("GET", _core.path_id("/warehouses", warehouse_id))  # type: ignore[no-any-return]

    async def create(self, warehouse: WarehouseRequest) -> Warehouse:
        return await self._t.one("POST", "/warehouses", warehouse)  # type: ignore[no-any-return]

    async def update(self, warehouse_id: str, changes: WarehouseRequest) -> Warehouse:
        return await self._t.one("PUT", _core.path_id("/warehouses", warehouse_id), changes)  # type: ignore[no-any-return]

    async def delete(self, warehouse_id: str) -> None:
        await self._t.remove(_core.path_id("/warehouses", warehouse_id))


class AsyncCarriers:
    """Carriers available in Shipink."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> List[Carrier]:
        return await self._t.many("GET", "/carriers")


class AsyncCarrierServices:
    """Services the carriers offer."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, carrier_id: Optional[str] = None) -> List[CarrierService]:
        """:param carrier_id: only this carrier's services, e.g. ``"sendeo"``."""
        path = "/carrier-services"
        if carrier_id:
            path += "?carrier_id=" + quote(carrier_id, safe="")
        return await self._t.many("GET", path)


class AsyncCarrierAccounts:
    """Carrier accounts linked to your Shipink account."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, page: int = 1, limit: int = 10) -> Page[CarrierAccount]:
        """One page of carrier accounts. ``limit`` is at most 100."""
        return await self._t.page("/carrier-accounts", page, limit)

    def all(self) -> AsyncIterator[CarrierAccount]:
        """Every carrier account, fetched page by page as you iterate (``async for``)."""
        return self._t.all("/carrier-accounts")


class AsyncCards:
    """Payment cards. A card id is needed to create shipments on Shipink agreements."""

    def __init__(self, transport: _AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, page: int = 1, limit: int = 10) -> Page[Card]:
        """One page of cards. ``limit`` is at most 100."""
        return await self._t.page("/cards", page, limit)

    def all(self) -> AsyncIterator[Card]:
        """Every card, fetched page by page as you iterate (``async for``)."""
        return self._t.all("/cards")


class AsyncShipink:
    """Async client for the Shipink API. Same calls as :class:`shipink.Shipink`, awaited. ::

        async with AsyncShipink("user@example.com", "password", environment="test") as shipink:
            order = await shipink.orders.create({...})

    Create one and share it for the life of the application. See :class:`shipink.Shipink` for the
    parameters; ``http_client`` is an ``httpx.AsyncClient`` here.
    """

    def __init__(
        self,
        username: str,
        password: str,
        *,
        environment: str = "production",
        base_url: Optional[str] = None,
        timeout: float = 30.0,
        shipment_timeout: float = 60.0,
        max_retries: int = 2,
        http_client: Optional[httpx.AsyncClient] = None,
        _now: Callable[[], float] = time.monotonic,
        _sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        config = _core.make_config(username, password, environment, base_url, timeout, shipment_timeout, max_retries)
        self._owned = http_client is None
        self._http = http_client or httpx.AsyncClient()
        transport = _AsyncTransport(config, self._http, _now, _sleep)

        self.orders = AsyncOrders(transport)
        self.shipments = AsyncShipments(transport)
        self.rates = AsyncRates(transport)
        self.trackings = AsyncTrackings(transport)
        #: The address book.
        self.addresses = AsyncAddresses(transport)
        self.warehouses = AsyncWarehouses(transport)
        self.carriers = AsyncCarriers(transport)
        self.carrier_services = AsyncCarrierServices(transport)
        self.carrier_accounts = AsyncCarrierAccounts(transport)
        self.cards = AsyncCards(transport)

    async def aclose(self) -> None:
        """Closes the connections. Not needed when you passed your own ``http_client``."""
        if self._owned:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncShipink":
        return self

    async def __aexit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        await self.aclose()
