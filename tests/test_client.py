import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

import httpx

from shipink import (
    ErrorCode,
    Shipink,
    ShipinkAuthError,
    ShipinkError,
    ShipinkTimeoutError,
    has_price,
    is_label_ready,
    requires_card,
)

ONE_ORDER = (
    '{"success":true,"meta":{"status":200,"message":"ok"},'
    '"data":{"id":"fF3jGNEosBXM","status":"created","price":1500.50,"currency":"TRY"}}'
)

NEW_SHIPMENT = {
    "order_id": "Nc220IyHvpV_",
    "carrier_service_id": "aras_standart",
    "carrier_account_id": "efd4158f",
    "warehouse_id": "b4213a03",
    "packages": [{"weight": 1, "weight_unit": "kg", "length": 20, "width": 15, "height": 10, "dimension_unit": "cm"}],
    "payment": {"type": "CODCash", "amount": 599.8, "currency": "TRY"},
    "incoterm": "DAP",
}

ONE_SHIPMENT = """{"success":true,"meta":{"status":200},"data":{"id":"17ebb574","order_id":"Nc220IyHvpV_",
  "carrier":{"shipment_id":"507855220681824288","carrier_id":"aras"},
  "document":{"labels":[{"process":"ready","pdf":"https://access.shipink.io/document/label.pdf"}],"etgb_form":{"url":"https://x/etgb.pdf"}},
  "tracking":{"id":"SP123","status":"pending"},"customs":{"incoterm":"DAP","reason":"sale"},"rate":{"estimated_price":45.00}}}"""


class FakeAPI:
    """Stands in for the Shipink API. Answers /token itself and hands everything else to ``handler``.

    ``handler(call)`` returns ``(status, body)`` or raises to simulate a network error.
    """

    def __init__(self, handler, **options):
        self.handler = handler
        self.calls = []
        self.delays = []
        self.now = 1000.0
        self.latency = 0.0
        self.token = None  # (call) -> (status, body) | None, overrides the built-in /token answer
        self._tokens = 0
        self._lock = threading.Lock()
        self.client = Shipink(
            "user@example.com",
            "secret",
            environment="test",
            http_client=httpx.Client(transport=httpx.MockTransport(self._serve)),
            _now=lambda: self.now,
            _sleep=self.delays.append,
            **options,
        )

    def _serve(self, request: httpx.Request) -> httpx.Response:
        call = {
            "method": request.method,
            "path": request.url.raw_path.decode(),
            "token": request.headers.get("Authorization", "").replace("Bearer ", "") or None,
            "body": request.content.decode() or None,
            "language": request.headers.get("X-Language"),
        }
        with self._lock:
            self.calls.append(call)
        if self.latency:
            time.sleep(self.latency)

        if call["path"] == "/token":
            answer = self.token(call) if self.token else None
            if answer is None:
                with self._lock:
                    self._tokens += 1
                    n = self._tokens
                answer = (
                    200,
                    f'{{"access_token":"access-{n}","refresh_token":"refresh-{n}","expires_in":3600,"token_type":"Bearer"}}',
                )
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


class TokenTests(unittest.TestCase):
    def test_logs_in_once_and_sends_the_token(self):
        api = FakeAPI(always(200, ONE_ORDER))

        api.client.orders.get("a")
        api.client.orders.get("b")

        self.assertEqual(len(api.token_calls), 1)
        self.assertEqual(json.loads(api.token_calls[0]["body"]), {"username": "user@example.com", "password": "secret"})
        self.assertEqual([c["token"] for c in api.api_calls], ["access-1", "access-1"])

    def test_concurrent_calls_share_one_login(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.latency = 0.02

        with ThreadPoolExecutor(max_workers=25) as pool:
            list(pool.map(lambda i: api.client.orders.get(f"o{i}"), range(25)))

        self.assertEqual(len(api.token_calls), 1)
        self.assertEqual(len(api.api_calls), 25)

    def test_renews_with_the_refresh_token_before_expiry(self):
        api = FakeAPI(always(200, ONE_ORDER))

        api.client.orders.get("a")
        api.now += 3600 - 30  # inside the one-minute safety margin
        api.client.orders.get("b")

        self.assertEqual(len(api.token_calls), 2)
        self.assertEqual(api.token_calls[1]["body"], '{"refresh_token":"refresh-1"}')
        self.assertEqual(api.api_calls[1]["token"], "access-2")

    def test_logs_in_again_when_the_refresh_token_has_expired(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.token = lambda call: (
            (401, '{"error":"invalid_grant","error_description":"Token is not active"}')
            if "refresh_token" in call["body"]
            else None
        )

        api.client.orders.get("a")
        api.now += 2 * 3600
        api.client.orders.get("b")

        self.assertEqual(len(api.token_calls), 3)  # login, failed refresh, login
        self.assertIn("password", api.token_calls[2]["body"])

    def test_a_rejected_token_is_renewed_and_the_request_sent_once_more(self):
        api = FakeAPI(lambda call: (401, "") if call["token"] == "access-1" else (200, ONE_ORDER))

        order = api.client.orders.get("a")

        self.assertEqual(order["id"], "fF3jGNEosBXM")
        self.assertEqual([c["token"] for c in api.api_calls], ["access-1", "access-2"])

    def test_a_second_401_is_reported(self):
        api = FakeAPI(always(401, ""))

        with self.assertRaises(ShipinkError) as raised:
            api.client.orders.get("a")

        self.assertEqual(raised.exception.status, 401)
        self.assertEqual(len(api.api_calls), 2)

    def test_wrong_credentials_are_an_auth_error(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.token = lambda call: (401, '{"error":"invalid_grant","error_description":"Invalid user credentials"}')

        with self.assertRaises(ShipinkAuthError) as raised:
            api.client.orders.get("a")

        error = raised.exception
        self.assertIsInstance(error, ShipinkError)
        self.assertEqual((error.status, error.code, str(error)), (401, "invalid_grant", "Invalid user credentials"))
        self.assertEqual(api.api_calls, [])

    def test_missing_credentials_fail_at_construction(self):
        with self.assertRaises(ValueError):
            Shipink("user@example.com", "")


class AnswerTests(unittest.TestCase):
    def test_reads_a_wrapped_list_and_its_total(self):
        api = FakeAPI(
            always(
                200,
                """{"success":true,"meta":{"status":200,"message":"orders successfully received","total":42},
                    "data":[{"id":"fF3jGNEosBXM",
                             "customer":{"name":"Ali Yılmaz","address":{"street":"Örnek Sokak No:1","city":"Maltepe","state":"İstanbul","zip":"34857","country_code":"TR"}},
                             "items":[{"name":"T-Shirt","quantity":2,"price":299.90}],
                             "currency":"TRY","price":599.80,"status":"shipped","created_at":"2026-03-01T10:00:00Z"}]}""",
            )
        )

        page = api.client.orders.list(page=2, limit=1)

        self.assertEqual(api.api_calls[0]["path"], "/orders?page=2&limit=1")
        self.assertEqual((page.total, page.has_more, len(page.items)), (42, True, 1))
        self.assertEqual(page.items[0]["customer"]["address"]["state"], "İstanbul")
        self.assertEqual(page.items[0]["items"][0]["price"], 299.9)

    def test_reads_an_unwrapped_object_as_the_docs_show_it(self):
        api = FakeAPI(
            always(
                200,
                """{"id":"track_abc123","direction":"outgoing",
                    "carrier":{"shipment_id":"507855220681824288"},
                    "status":{"code":"in-transit","message":"Kargo transfer merkezinde","location":"Ankara","date":"2024-03-16T08:30:00Z"},
                    "history":[{"code":"pending"},{"code":"in-transit","location":"Ankara"}]}""",
            )
        )

        tracking = api.client.trackings.get("507855220681824288")

        self.assertEqual(api.api_calls[0]["path"], "/trackings/507855220681824288")
        self.assertEqual(tracking["status"]["code"], "in-transit")
        self.assertEqual(len(tracking["history"]), 2)

    def test_reads_rates_wrapped_or_not_with_their_helpers(self):
        rates = """[{"id":"0-hepsijet_standart","carrier_account_id":"4a2e",
                     "carrier_service":{"id":"hepsijet_standart","price":29.90,"provider":"shipink","charge":35.88},"cheapest":true},
                    {"id":"1-yurtici_standart","carrier_service":{"id":"yurtici_standart","price":0,"provider":"user"}}]"""
        request = {
            "warehouse_id": "96bfcda0",
            "recipient": [{"city": "Serdivan", "state": "Sakarya", "country_code": "TR"}],
            "packages": [{"weight": 10, "weight_unit": "kg"}],
            "payment_type": ["CODCash"],
        }

        for body in ('{"data":' + rates + "}", rates):
            api = FakeAPI(always(200, body))
            result = api.client.rates.calculate(request)

            self.assertEqual(json.loads(api.api_calls[0]["body"]), request)
            self.assertEqual(len(result), 2)
            self.assertTrue(has_price(result[0]) and requires_card(result[0]))
            self.assertFalse(has_price(result[1]) or requires_card(result[1]))  # 0 = no price for this route

    def test_delete_accepts_a_message_only_answer(self):
        api = FakeAPI(always(200, '{"success":true,"meta":{"status":200,"message":"deleted"}}'))

        self.assertIsNone(api.client.warehouses.delete("96bfcda0-444f"))
        self.assertEqual((api.api_calls[0]["method"], api.api_calls[0]["path"]), ("DELETE", "/warehouses/96bfcda0-444f"))

    def test_all_walks_the_pages(self):
        def page_of(n, count):
            items = ",".join(['{"id":"p%d"}' % n] * count)
            return '{"success":true,"meta":{"total":150},"data":[' + items + "]}"

        api = FakeAPI(lambda call: (200, page_of(1, 100) if "page=1&" in call["path"] else page_of(2, 50)))

        seen = [card["id"] for card in api.client.cards.all()]

        self.assertEqual(len(seen), 150)
        self.assertEqual([c["path"] for c in api.api_calls], ["/cards?page=1&limit=100", "/cards?page=2&limit=100"])

    def test_filters_and_ids_are_escaped(self):
        api = FakeAPI(always(200, '{"success":true,"data":[]}'))

        page = api.client.addresses.list(name="Ali Yılmaz", phone="+90555")
        api.client.carrier_services.list(carrier_id="a b")

        self.assertEqual((page.items, page.has_more), ([], False))
        self.assertEqual(api.api_calls[0]["path"], "/addresses?page=1&limit=10&name=Ali+Y%C4%B1lmaz&phone=%2B90555")
        self.assertEqual(api.api_calls[1]["path"], "/carrier-services?carrier_id=a%20b")

    def test_update_sends_the_body_as_given_and_a_bad_page_is_refused(self):
        api = FakeAPI(always(200, ONE_ORDER))

        api.client.orders.update("a b", {"note": "kırılacak", "price": 0})
        self.assertEqual(api.api_calls[0]["path"], "/orders/a%20b")
        self.assertEqual(api.api_calls[0]["body"], '{"note":"kırılacak","price":0}')

        with self.assertRaises(ValueError):
            api.client.orders.list(limit=500)
        self.assertEqual(len(api.api_calls), 1)


class ErrorTests(unittest.TestCase):
    def test_an_error_answer_carries_code_and_details(self):
        api = FakeAPI(
            always(
                400,
                """{"success":false,"meta":{"status":400,"code":"INVALID_INPUT","message":"There is some problem with the data you submitted.",
                    "details":[{"field":"name","error":"cannot be blank"},{"field":"carrier_error","error":"Alıcı telefonu hatalı"}]}}""",
            )
        )

        with self.assertRaises(ShipinkError) as raised:
            api.client.orders.create({})

        error = raised.exception
        self.assertEqual((error.status, error.code), (400, ErrorCode.INVALID_INPUT))
        self.assertEqual(str(error), "There is some problem with the data you submitted.")
        self.assertEqual(len(error.details), 2)
        self.assertEqual(error.carrier_error, "Alıcı telefonu hatalı")
        self.assertFalse(error.retryable)
        self.assertEqual(len(api.api_calls), 1)

    def test_success_false_with_http_200_is_an_error(self):
        api = FakeAPI(always(200, '{"success":false,"meta":{"code":"NOT_FOUND","message":"not found"}}'))

        with self.assertRaises(ShipinkError) as raised:
            api.client.shipments.get("x")
        self.assertEqual(raised.exception.code, ErrorCode.NOT_FOUND)

    def test_a_gateway_page_that_is_not_json(self):
        api = FakeAPI(always(502, "<html>Bad Gateway</html>"), max_retries=0)

        with self.assertRaises(ShipinkError) as raised:
            api.client.carriers.list()

        self.assertEqual((raised.exception.status, raised.exception.code), (502, None))
        self.assertIn("Bad Gateway", raised.exception.body)
        self.assertEqual(len(api.api_calls), 1)


class ShipmentAndRetryTests(unittest.TestCase):
    def test_create_shipment_sends_the_body_and_the_label_language(self):
        api = FakeAPI(always(200, ONE_SHIPMENT))

        shipment = api.client.shipments.create(NEW_SHIPMENT, label_language="en")

        call = api.api_calls[0]
        self.assertEqual((call["method"], call["path"], call["language"]), ("POST", "/shipments", "en"))
        self.assertEqual(json.loads(call["body"]), NEW_SHIPMENT)
        self.assertEqual(shipment["id"], "17ebb574")
        self.assertTrue(is_label_ready(shipment["document"]["labels"][0]))
        self.assertEqual(shipment["customs"]["incoterm"], "DAP")
        self.assertEqual(shipment["tracking"]["id"], "SP123")

    def test_create_shipment_is_repeated_when_the_api_says_nothing_was_created(self):
        for status, code in ((503, "CARRIER_UNAVAILABLE"), (504, "SHIPMENT_CARRIER_REQUEST_TIMEOUT")):
            answers = iter(
                [(status, '{"success":false,"meta":{"code":"%s","message":"carrier"}}' % code)] * 2
                + [(200, ONE_SHIPMENT)]
            )
            api = FakeAPI(lambda call: next(answers))

            shipment = api.client.shipments.create(NEW_SHIPMENT)

            self.assertEqual(shipment["id"], "17ebb574")
            self.assertEqual(len(api.api_calls), 3)
            self.assertEqual(api.delays, [1.0, 2.0])

    def test_create_shipment_gives_up_after_the_configured_retries(self):
        api = FakeAPI(always(503, '{"success":false,"meta":{"code":"CARRIER_UNAVAILABLE","message":"down"}}'))

        with self.assertRaises(ShipinkError) as raised:
            api.client.shipments.create(NEW_SHIPMENT)

        self.assertTrue(raised.exception.retryable)
        self.assertEqual(len(api.api_calls), 3)  # first try + 2 retries

    def test_create_shipment_is_not_repeated_on_other_errors(self):
        cases = (
            (400, '{"success":false,"meta":{"code":"INVALID_INPUT","message":"bad"}}'),
            (502, "<html>Bad Gateway</html>"),
            (504, ""),  # a gateway timeout without the API's code: the shipment may exist
        )
        for status, body in cases:
            api = FakeAPI(always(status, body))
            with self.assertRaises(ShipinkError):
                api.client.shipments.create(NEW_SHIPMENT)
            self.assertEqual(len(api.api_calls), 1, status)

    def test_reads_are_repeated_on_gateway_errors(self):
        answers = iter([(502, "<html/>"), (200, ONE_ORDER)])
        api = FakeAPI(lambda call: next(answers))

        api.client.orders.get("a")
        self.assertEqual(len(api.api_calls), 2)

    def test_reads_are_repeated_on_network_errors_but_writes_are_not(self):
        state = {"n": 0}

        def handler(call):
            state["n"] += 1
            if state["n"] == 1:
                raise httpx.ConnectError("connection reset")
            return 200, ONE_ORDER

        api = FakeAPI(handler)
        api.client.orders.get("a")
        self.assertEqual(len(api.api_calls), 2)

        state["n"] = 0
        with self.assertRaises(httpx.ConnectError):
            api.client.orders.create({})
        self.assertEqual(len(api.api_calls), 3)

    def test_a_timeout_is_a_timeout_error_and_is_not_repeated(self):
        def handler(call):
            raise httpx.ReadTimeout("timed out")

        api = FakeAPI(handler)

        for send in (lambda: api.client.shipments.create(NEW_SHIPMENT), lambda: api.client.orders.get("a")):
            with self.assertRaises(ShipinkTimeoutError) as raised:
                send()
            self.assertIn("may still have been processed", str(raised.exception))
        self.assertEqual(len(api.api_calls), 2)
        self.assertEqual(raised.exception.timeout, 30.0)


class ReviewTests(unittest.TestCase):
    def test_a_login_service_that_is_down_is_not_an_auth_error(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.token = lambda call: (503, "<html>Service Unavailable</html>")

        with self.assertRaises(ShipinkError) as raised:
            api.client.orders.get("a")

        self.assertNotIsInstance(raised.exception, ShipinkAuthError)
        self.assertEqual(raised.exception.status, 503)

    def test_a_failing_refresh_is_not_mistaken_for_an_expired_one(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.client.orders.get("a")

        api.token = lambda call: (502, "")
        api.now += 2 * 3600
        with self.assertRaises(ShipinkError) as raised:
            api.client.orders.get("b")
        self.assertEqual(raised.exception.status, 502)
        self.assertEqual(len(api.token_calls), 2)  # login, failed refresh; no second login

        # The refresh token is still good once the service is back.
        api.token = None
        api.client.orders.get("c")
        self.assertEqual(api.token_calls[2]["body"], '{"refresh_token":"refresh-1"}')

    def test_a_rejected_refresh_token_is_not_offered_again(self):
        api = FakeAPI(always(200, ONE_ORDER))
        api.client.orders.get("a")

        api.token = lambda call: (401, '{"error":"invalid_grant"}')
        api.now += 2 * 3600
        for order_id in ("b", "c"):
            with self.assertRaises(ShipinkAuthError):
                api.client.orders.get(order_id)

        self.assertEqual(len(api.token_calls), 4)  # login; refresh + login; login only
        self.assertIn("password", api.token_calls[3]["body"])

    def test_helpers_accept_a_null_carrier_service(self):
        rate = {"id": "r1", "carrier_service": None}

        self.assertFalse(has_price(rate))
        self.assertFalse(requires_card(rate))

    def test_a_2xx_answer_that_is_not_json_is_an_error(self):
        api = FakeAPI(always(200, "<html>Welcome to the proxy</html>"))

        with self.assertRaises(ShipinkError) as raised:
            api.client.carriers.list()

        self.assertEqual(raised.exception.status, 200)
        self.assertIn("not JSON", str(raised.exception))

if __name__ == "__main__":
    unittest.main()
