import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from airilyio import ApiError, Client, Retirement, RetirementRequest

ID = "ins_" + "a" * 32
ATTEMPT = "01978776-b7b8-742d-b428-cfbfcbe0fb7a"
INPUT = {"name": "Demo", "region": "local", "product": "scoplen", "offering": "team"}
INSTANCE = dict(
    INPUT,
    id=ID,
    account_id="acct",
    availability_zone="local-a",
    desired_state="running",
    observed_state="pending",
)
OPERATION = {"id": "op_1", "instance_id": ID, "status": "queued", "created_at": "2026-01-01T00:00:00Z"}
EXAMPLE = "example-only"
RETIREMENT: Retirement = {
    "instance_id": ID,
    "revision": 0,
    "deletion_protected": False,
    "state": "active",
    "can_cancel": False,
    "grace_seconds": 259200,
    "can_manage": True,
}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.replies = []
        calls, replies = self.calls, self.replies

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                calls.append((self.command, self.path, self.headers, body))
                status, payload, *headers = replies.pop(0) if replies else (500, {})
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                if headers:
                    for key, value in headers[0].items():
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

            do_POST = do_GET

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.client = Client(origin=f"http://127.0.0.1:{server.server_port}", access_token=EXAMPLE)

    def test_resources(self):
        self.replies.extend(
            [
                (200, {"data": {"accounts": [{"id": "acct", "name": "Example", "kind": "organization"}]}}),
                (202, {"data": {"instance": INSTANCE, "operation": OPERATION}}),
                (200, {"data": {"instances": [INSTANCE]}}),
                (200, {"data": INSTANCE}),
                (200, {"data": OPERATION}),
                (
                    200,
                    {
                        "data": {
                            "events": [{"account_id": "acct", "instance_id": ID, "quantity": "0.000000001"}]
                        }
                    },
                ),
                (
                    200,
                    {
                        "data": {
                            "account_id": "acct",
                            "book": "test",
                            "currency": "USD",
                            "balance": "1.000000000000000001",
                            "available": "1.000000000000000001",
                            "reserved": "0",
                            "entries": [],
                            "entry_count": 0,
                        }
                    },
                ),
            ]
        )
        c = self.client
        self.assertEqual(c.list_accounts(limit=1, after="first")["accounts"][0]["id"], "acct")
        self.assertEqual(c.create_instance("acct", INPUT, "same-key")["operation"], OPERATION)
        self.assertEqual(c.list_instances("acct")["instances"], [INSTANCE])
        self.assertEqual(c.get_instance("acct", ID), INSTANCE)
        self.assertEqual(c.get_operation("acct", "op_1"), OPERATION)
        events = c.list_usage_events("acct", source="runtime", event_id="A_1", from_=OPERATION["created_at"])
        self.assertEqual(events["events"][0]["quantity"], "0.000000001")
        self.assertEqual(c.get_billing_ledger("acct")["balance"], "1.000000000000000001")
        self.assertEqual(
            [c[1] for c in self.calls],
            [
                "/api/v1/accounts?limit=1&after=first",
                "/api/v1/accounts/acct/instances",
                "/api/v1/accounts/acct/instances",
                "/api/v1/accounts/acct/instances/" + ID,
                "/api/v1/accounts/acct/operations/op_1",
                "/api/v1/accounts/acct/usage?source=runtime&event_id=A_1&from=2026-01-01T00%3A00%3A00Z",
                "/api/v1/accounts/acct/billing/ledger",
            ],
        )
        self.assertTrue(all(c[2]["Authorization"] == "Bearer " + EXAMPLE for c in self.calls))
        self.assertEqual(self.calls[1][0], "POST")
        self.assertEqual(self.calls[1][2]["Idempotency-Key"], "same-key")
        self.assertEqual(json.loads(self.calls[1][3]), INPUT)

    def test_retirement(self):
        path = f"/api/v1/accounts/acct/instances/{ID}/retirement"
        self.replies.append((200, {"data": RETIREMENT}))
        status = self.client.get_instance_retirement("acct", ID)
        self.assertEqual(status, RETIREMENT)
        self.assertEqual(self.calls[0][:2], ("GET", path))
        self.assertIsNone(self.calls[0][2]["Idempotency-Key"])
        for action in ("protect", "unprotect", "schedule", "cancel"):
            request: RetirementRequest = {"action": action, "revision": status["revision"]}
            if action in ("unprotect", "schedule"):
                request["confirmation"] = ID
            current = dict(RETIREMENT, revision=status["revision"] + 1, deletion_protected=action == "protect")
            if action == "schedule":
                current.update(state="scheduled", can_cancel=True, due_at="2026-01-04T00:00:00.123456Z")
            self.replies.append((200, {"data": current}))
            key = f"job-{action}"
            status = self.client.change_instance_retirement("acct", ID, request, key)
            self.assertEqual(status, current)
            method, target, headers, body = self.calls[-1]
            self.assertEqual((method, target), ("POST", path))
            self.assertEqual(headers["Idempotency-Key"], key)
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertEqual(json.loads(body), request)

    def test_retirement_validation(self):
        valid = {"action": "protect", "revision": 0}
        for request in [
            {},
            {"action": "protect"},
            dict(valid, action="delete"),
            dict(valid, confirmation=ID),
            dict(valid, action="cancel", confirmation=None),
            dict(valid, action="schedule"),
            dict(valid, action="unprotect", confirmation="ins_" + "b" * 32),
            dict(valid, revision=-1),
            dict(valid, revision=True),
            dict(valid, revision=2**63),
            dict(valid, account_id="other"),
        ]:
            with self.subTest(request=request), self.assertRaises(ValueError):
                self.client.change_instance_retirement("acct", ID, request, "key")
        with self.assertRaises(ValueError):
            self.client.get_instance_retirement("acct", ID + "/other")
        with self.assertRaises(ValueError):
            self.client.change_instance_retirement("acct", ID, valid, "BAD")
        self.assertFalse(self.calls)

    def test_retirement_reconciliation(self):
        request = {"action": "schedule", "confirmation": ID, "revision": 0}
        self.replies.extend(
            [
                (409, {"error": {"code": "RETIREMENT_CONFLICT"}}),
                (503, {"error": {"code": "UNAVAILABLE"}}),
                (200, {"data": dict(RETIREMENT, instance_id="ins_" + "b" * 32)}),
                (200, {"data": dict(RETIREMENT, revision=2)}),
            ]
        )
        for code, uncertain in (
            ("RETIREMENT_CONFLICT", False),
            ("UNAVAILABLE", True),
            ("INVALID_RESPONSE", True),
        ):
            with self.assertRaises(ApiError) as failure:
                self.client.change_instance_retirement("acct", ID, request, "stored-key")
            self.assertEqual(failure.exception.code, code)
            self.assertEqual(failure.exception.uncertain, uncertain)
        status = self.client.change_instance_retirement("acct", ID, request, "stored-key")
        self.assertEqual(status["revision"], 2)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(len({(c[2]["Idempotency-Key"], c[3]) for c in self.calls}), 1)

    def test_retirement_invalid_response(self):
        for fields in [
            {"state": "unknown"},
            {"revision": False},
            {"can_cancel": 1},
            {"can_manage": "false"},
            {"deletion_protected": None},
            {"grace_seconds": 3599},
            {"due_at": "invalid"},
            {"activation_deadline": "2026-02-30T12:00:00Z"},
            {"retired_at": "2026-12-01T02:00:00"},
        ]:
            self.replies.append((200, {"data": {**RETIREMENT, **fields}}))
            with self.subTest(fields=fields):
                with self.assertRaises(ApiError) as failure:
                    self.client.get_instance_retirement("acct", ID)
                self.assertEqual(failure.exception.code, "INVALID_RESPONSE")
                self.assertFalse(failure.exception.uncertain)

    def test_binding(self):
        origin = "https://team.example.com"
        binding = {
            "cloud_account_id": "acct",
            "instance_id": ID,
            "organization_id": ATTEMPT,
            "deployment_origin": origin,
            "attempt_id": ATTEMPT,
            "redeemed_at": OPERATION["created_at"],
            "bound_at": OPERATION["created_at"],
        }
        self.replies.extend(
            [
                (200, {"data": None}),
                (
                    201,
                    {
                        "data": {
                            "id": ATTEMPT,
                            "cloud_account_id": "acct",
                            "allocation_id": ID,
                            "deployment_origin": origin,
                            "console_url": "https://cloud.example.com/scoplen/instances/" + ID,
                            "cloud_origin": "https://cloud.example.com",
                            "expires_at": OPERATION["created_at"],
                        }
                    },
                ),
                (202, {"data": {"status": "pending"}}),
                (200, {"data": binding}),
                (404, {"error": {"code": "NOT_FOUND"}}),
            ]
        )
        c = self.client
        self.assertIsNone(c.get_team_organization_binding("acct", ID))
        attempt = c.start_team_organization_binding("acct", ID, "bind")
        self.assertEqual(attempt["id"], ATTEMPT)
        self.assertEqual(attempt["console_url"], "https://cloud.example.com/scoplen/instances/" + ID)
        self.assertEqual(c.complete_team_organization_binding("acct", ID, ATTEMPT), {"status": "pending"})
        self.assertEqual(c.complete_team_organization_binding("acct", ID, ATTEMPT), binding)
        with self.assertRaises(ApiError) as failure:
            c.complete_team_organization_binding("acct", ID, ATTEMPT)
        self.assertTrue(failure.exception.uncertain)
        base = "/api/v1/accounts/acct/instances/" + ID + "/organization-binding"
        self.assertEqual(self.calls[0][1], base)
        self.assertEqual(self.calls[1][1], base + "s")
        self.assertEqual(self.calls[2][1], base + "s/" + ATTEMPT + "/complete")
        self.assertEqual(self.calls[1][2]["Idempotency-Key"], "bind")
        self.assertIsNone(self.calls[2][2]["Idempotency-Key"])
        self.assertTrue(
            all(c[0] == "POST" and not c[3] and not c[2].get("Content-Type") for c in self.calls[1:])
        )

    def test_unsafe_binding_link(self):
        cloud = "https://cloud.example.com"
        origin = "https://team.example.com"
        path = "/scoplen/instances/" + ID
        attempt = {
            "id": ATTEMPT,
            "cloud_account_id": "acct",
            "allocation_id": ID,
            "deployment_origin": origin,
            "cloud_origin": cloud,
            "console_url": cloud + path,
            "expires_at": OPERATION["created_at"],
        }
        invalid = [
            {"console_url": origin + "/bind-team#" + ATTEMPT},
            {"console_url": origin + path},
            {"console_url": cloud + path + "#redirect"},
            {"console_url": cloud + path[:-1] + "b"},
            {"deployment_origin": "http://team.example.com"},
            {"allocation_id": "ins_" + "b" * 32},
            {"cloud_account_id": "another"},
        ]
        for bad_origin in ("http://127.0.0.1", "https://bad@host", cloud + "/redirect", cloud + ":99999"):
            invalid.append({"cloud_origin": bad_origin, "console_url": bad_origin + path})
        for fields in invalid:
            self.replies.append((201, {"data": {**attempt, **fields}}))
            with self.subTest(fields=fields):
                with self.assertRaises(ApiError) as failure:
                    self.client.start_team_organization_binding("acct", ID, "bind")
                self.assertTrue(failure.exception.uncertain)
                self.assertEqual(failure.exception.code, "INVALID_RESPONSE")

    def test_errors(self):
        self.replies.extend(
            [
                (307, {}, {"Location": "/redirect"}),
                (503, {"error": {"code": "UNAVAILABLE"}}),
                (202, {"data": {"instance": INSTANCE, "operation": dict(OPERATION, instance_id="wrong")}}),
                (202, b"x" * (4 * 1024 * 1024 + 1)),
                (429, {"error": {"code": "PERSONAL_ACTIVATION_RATE_LIMITED"}}, {"Retry-After": "45"}),
                (401, {"error": {"code": EXAMPLE}}),
            ]
        )
        for status in (307, 503, 202, 202, 429):
            with self.assertRaises(ApiError) as failure:
                self.client.create_instance("acct", INPUT, "same-key")
            self.assertEqual(failure.exception.status, status)
            self.assertEqual(failure.exception.uncertain, status != 429)
            if status == 429:
                self.assertEqual(failure.exception.retry_after_seconds, 45)
        with self.assertRaises(ApiError) as failure:
            self.client.list_accounts()
        self.assertNotIn(EXAMPLE, str(failure.exception))
        self.assertEqual(len(self.calls), 6)

    def test_validation(self):
        for origin in [
            "http://external.invalid",
            "http://localhost",
            "http://127.1",
            "https://x@host",
            "https://host/?a=b",
        ]:
            with self.assertRaises(ValueError):
                Client(origin=origin, access_token=EXAMPLE)
        with self.assertRaises(ValueError):
            Client(origin="https://api.example.com", access_token="a\r\nb")
        with self.assertRaises(ValueError):
            self.client.list_instances("../other")
        with self.assertRaises(ValueError):
            self.client.list_accounts(limit=True)
        with self.assertRaises(ValueError):
            self.client.list_usage_events("acct", source="test")
        with self.assertRaises(ValueError):
            self.client.create_instance("acct", INPUT, "INVALID")
        self.assertFalse(self.calls)
