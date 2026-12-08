import asyncio
import json
import unittest

import httpx

from shipink import AsyncShipink, ErrorCode, ShipinkAuthError, ShipinkError, ShipinkTimeoutError

ONE_ORDER = '{"success":true,"meta":{"status":200},"data":{"id":"fF3jGNEosBXM","status":"created"}}'
ONE_SHIPMENT = '{"success":true,"data":{"id":"17ebb574","tracking":{"id":"SP123"}}}'
NEW_SHIPMENT = {
    "order_id": "Nc220IyHvpV_",
    "carrier_service_id": "aras_standart",
    "carrier_account_id": "efd4158f",
    "warehouse_id": "b4213a03",
    "packages": [{"weight": 1, "weight_unit": "kg"}],
}


class FakeAPI:
    """The async twin of the one in test_client.py."""

    def __init__(self, handler, **options):
        self.handler = handler
        self.calls = []
        self.delays = []
        self.now = 1000.0
        self.latency = 0.0
        self.token = None
        self._tokens = 0

        async def sleep(seconds):
            self.delays.append(seconds)

        self.client = AsyncShipink(
            "user@example.com",
            "secret",
            environment="test",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(self._serve)),
            _now=lambda: self.now,
            _sleep=sleep,
            **options,
        )

    async def _serve(self, request: httpx.Request) -> httpx.Response:
        call = {
            "method": request.method,
            "path": request.url.raw_path.decode(),
            "token": request.headers.get("Authorization", "").replace("Bearer ", "") or None,
            "body": request.content.decode() or None,
            "language": request.headers.get("X-Language"),
        }
        self.calls.append(call)
        if self.latency:
            await asyncio.sleep(self.latency)

        if call["path"] == "/token":
            answer = self.token(call) if self.token else None
            if answer is None:
                self._tokens += 1
                n = self._tokens
                answer = (200, f'{{"access_token":"access-{n}","refresh_token":"refresh-{n}","expires_in":3600}}')
        else:
            answer = self.handler(call)
        return httpx.Response(answer[0], content=answer[1].encode())

    @property
    def api_calls(self):
        return [c for c in self.calls if c["path"] != "/token"]

    @property
    def token_calls(self):
        return [c for c in self.calls if c["path"] == "/token"]


def always(status, body):
    return lambda call: (status, body)


class AsyncClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_calls_share_one_login(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.latency = 0.02

        orders = await asyncio.gather(*(api.client.orders.get(f"o{i}") for i in range(25)))

        self.assertEqual(len(orders), 25)
        self.assertEqual(len(api.token_calls), 1)
        self.assertEqual({c["token"] for c in api.api_calls}, {"access-1"})

    async def test_renews_with_the_refresh_token_and_falls_back_to_login(self):
        api = FakeAPI(always(200, ONE_ORDER))

        await api.client.orders.get("a")
        api.now += 3600 - 30
        await api.client.orders.get("b")
        self.assertEqual(api.token_calls[1]["body"], '{"refresh_token":"refresh-1"}')

        api.token = lambda call: (401, '{"error":"invalid_grant"}') if "refresh_token" in call["body"] else None
        api.now += 2 * 3600
        await api.client.orders.get("c")
        self.assertIn("password", api.token_calls[-1]["body"])
        self.assertEqual(len(api.token_calls), 4)

    async def test_a_rejected_token_is_renewed_and_the_request_sent_once_more(self):
        api = FakeAPI(lambda call: (401, "") if call["token"] == "access-1" else (200, ONE_ORDER))

        order = await api.client.orders.get("a")

        self.assertEqual(order["id"], "fF3jGNEosBXM")
        self.assertEqual([c["token"] for c in api.api_calls], ["access-1", "access-2"])

    async def test_wrong_credentials_are_an_auth_error(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.token = lambda call: (401, '{"error":"invalid_grant","error_description":"Invalid user credentials"}')

        with self.assertRaises(ShipinkAuthError) as raised:
            await api.client.orders.get("a")
        self.assertEqual(raised.exception.code, "invalid_grant")

    async def test_lists_pages_and_iterates_all(self):
        def page_of(n, count):
            items = ",".join(['{"id":"p%d"}' % n] * count)
            return '{"success":true,"meta":{"total":150},"data":[' + items + "]}"

        api = FakeAPI(lambda call: (200, page_of(1, 100) if "page=1&" in call["path"] else page_of(2, 50)))

        page = await api.client.cards.list(page=1, limit=100)
        self.assertEqual((len(page.items), page.total, page.has_more), (100, 150, True))

        seen = [card["id"] async for card in api.client.cards.all()]
        self.assertEqual(len(seen), 150)
        self.assertEqual(api.api_calls[-1]["path"], "/cards?page=2&limit=100")

    async def test_create_shipment_body_language_and_retry(self):
        answers = iter(
            [(503, '{"success":false,"meta":{"code":"CARRIER_UNAVAILABLE","message":"down"}}'), (200, ONE_SHIPMENT)]
        )
        api = FakeAPI(lambda call: next(answers))

        shipment = await api.client.shipments.create(NEW_SHIPMENT, label_language="en")

        self.assertEqual(shipment["tracking"]["id"], "SP123")
        self.assertEqual(len(api.api_calls), 2)
        self.assertEqual(api.delays, [1.0])
        self.assertEqual(api.api_calls[0]["language"], "en")
        self.assertEqual(json.loads(api.api_calls[0]["body"]), NEW_SHIPMENT)

    async def test_errors_and_what_is_not_repeated(self):
        api = FakeAPI(always(400, '{"success":false,"meta":{"code":"INVALID_INPUT","message":"bad"}}'))
        with self.assertRaises(ShipinkError) as raised:
            await api.client.shipments.create(NEW_SHIPMENT)
        self.assertEqual(raised.exception.code, ErrorCode.INVALID_INPUT)
        self.assertEqual(len(api.api_calls), 1)

        def timeout(call):
            raise httpx.ReadTimeout("timed out")

        api = FakeAPI(timeout)
        with self.assertRaises(ShipinkTimeoutError):
            await api.client.orders.get("a")
        self.assertEqual(len(api.api_calls), 1)

    async def test_reads_are_repeated_on_network_errors_and_delete_works(self):
        state = {"n": 0}

        def handler(call):
            state["n"] += 1
            if state["n"] == 1:
                raise httpx.ConnectError("connection reset")
            return 200, '{"success":true,"meta":{"message":"ok"}}'

        api = FakeAPI(handler)
        self.assertEqual(await api.client.carriers.list(), [])
        self.assertEqual(len(api.api_calls), 2)
        self.assertIsNone(await api.client.orders.delete("a"))

    async def test_context_manager_closes_only_its_own_client(self):
        async with AsyncShipink("u", "p") as shipink:
            own = shipink._http
        self.assertTrue(own.is_closed)

        api = FakeAPI(always(200, ONE_ORDER))
        async with api.client:
            pass
        self.assertFalse(api.client._http.is_closed)


if __name__ == "__main__":
    unittest.main()
