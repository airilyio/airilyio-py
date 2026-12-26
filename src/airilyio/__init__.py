"""Synchronous client for the airily.io v1 API."""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, NotRequired, TypedDict, cast
from urllib.parse import SplitResult, urlencode, urlsplit

__all__ = ["Client", "ApiError", "InstanceRequest", "RetirementRequest", "Retirement"]

_IDENTIFIER = r"[a-z0-9][a-z0-9_-]{0,95}"
_ALLOCATION = r"ins_[a-f0-9]{32}"
_INSTANCE = _ALLOCATION + r"|i-spl-[st][a-z0-9]{17}|i-spl-ha[a-z0-9]{16}"
_ATTEMPT = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_LOCATION = r"(?=.{1,63}$)[a-z][a-z0-9]*(-[a-z0-9]+)*"
_LABEL = r"[a-z][a-z0-9_]{0,63}"
_TIMESTAMP = r"(?!0000)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z"
_MAX_RESPONSE = 4 * 1024 * 1024
_ERROR_CODES = frozenset(
    {
        "INVALID_QUERY",
        "INVALID_CURSOR",
        "INVALID_REQUEST",
        "INVALID_AVAILABILITY_ZONE",
        "UNAUTHENTICATED",
        "NOT_FOUND",
        "IDEMPOTENCY_CONFLICT",
        "RETIREMENT_CONFLICT",
        "ORGANIZATION_BINDING_CONFLICT",
        "OFFERING_UNAVAILABLE",
        "PERSONAL_ALREADY_ALLOCATED",
        "PERSONAL_CAPACITY_EXHAUSTED",
        "PERSONAL_ACTIVATION_RATE_LIMITED",
        "UNAVAILABLE",
    }
)


class InstanceRequest(TypedDict):
    product: Literal["auth", "scoplen"]
    offering: Literal["personal", "team", "instance"]
    name: str
    region: str
    availability_zone: NotRequired[str | None]


class RetirementRequest(TypedDict):
    action: Literal["protect", "unprotect", "schedule", "cancel"]
    revision: int
    confirmation: NotRequired[str]


class Retirement(TypedDict):
    instance_id: str
    revision: int
    deletion_protected: bool
    state: Literal["active", "scheduled", "review", "retired"]
    due_at: NotRequired[str]
    activation_deadline: NotRequired[str]
    can_cancel: bool
    retired_at: NotRequired[str]
    grace_seconds: int
    can_manage: bool


class ApiError(Exception):
    """A sanitized response or transport failure. Status zero means no HTTP response."""

    def __init__(self, code: str, status: int, uncertain: bool, retry_after_seconds: int = 0):
        self.code = code
        self.status = status
        self.uncertain = uncertain
        self.retry_after_seconds = retry_after_seconds
        super().__init__(code + (": write outcome unknown" if uncertain else ""))


def _check(value: object, pattern: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value, re.ASCII):
        raise ValueError("Invalid " + field)
    return value


def _account(account_id: str) -> str:
    return "/" + _check(account_id, _IDENTIFIER, "account ID")


def _instance_path(account_id: str, instance_id: str) -> str:
    return _account(account_id) + "/instances/" + _check(instance_id, _INSTANCE, "instance ID")


def _query(limit: int | None, after: str | None, cursor: str = _IDENTIFIER, **filters: str | None) -> str:
    params: dict[str, str | int] = {}
    if limit is not None:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("Invalid limit")
        params["limit"] = limit
    if after is not None:
        params["after"] = _check(after, cursor, "cursor")
    if (filters.get("source") is None) != (filters.get("event_id") is None):
        raise ValueError("Supply both source and event_id")
    patterns = {
        "instance_id": _INSTANCE,
        "product": "auth|scoplen",
        "meter": _LABEL,
        "source": _LABEL,
        "event_id": r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}",
        "from_": _TIMESTAMP,
        "to": _TIMESTAMP,
    }
    for key, value in filters.items():
        if value is not None:
            params[key.removesuffix("_")] = _check(value, patterns[key], key)
    return "?" + urlencode(params) if params else ""


def _creation(data: InstanceRequest) -> bytes:
    if not isinstance(data, dict) or data.keys() - {
        "name",
        "product",
        "offering",
        "region",
        "availability_zone",
    }:
        raise ValueError("Invalid instance request")
    if (data.get("product"), data.get("offering")) not in (
        ("scoplen", "personal"),
        ("scoplen", "team"),
        ("auth", "instance"),
    ):
        raise ValueError("Invalid product or offering")
    name = data.get("name")
    if (
        not isinstance(name, str)
        or not name
        or name != name.strip()
        or len(name.encode()) > 120
        or re.search(r"[\x00-\x1f\x7f-\x9f]", name)
    ):
        raise ValueError("Invalid name")
    _check(data.get("region"), _LOCATION, "region")
    zone = data.get("availability_zone")
    if zone is not None:
        _check(zone, _LOCATION, "availability zone")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _revision(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _retirement_change(data: RetirementRequest, instance_id: str) -> bytes:
    if not isinstance(data, dict) or data.keys() - {"action", "revision", "confirmation"}:
        raise ValueError("Invalid retirement request")
    action = data.get("action")
    if action not in ("protect", "unprotect", "schedule", "cancel") or not _revision(data.get("revision")):
        raise ValueError("Invalid retirement action or revision")
    expected = instance_id if action in ("unprotect", "schedule") else ""
    if data.get("confirmation", "") != expected:
        raise ValueError("Invalid retirement confirmation")
    return json.dumps(data, separators=(",", ":")).encode()


def _response(response: http.client.HTTPResponse) -> dict[str, Any]:
    if response.getheader("Content-Type", "").split(";")[0].strip().lower() != "application/json":
        raise ValueError
    body = response.read(_MAX_RESPONSE + 1)
    if len(body) > _MAX_RESPONSE or response.length:
        raise ValueError
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError
    return payload


_Record = dict[str, Any]


def _strings(item: Any, *fields: str) -> bool:
    return isinstance(item, dict) and all(isinstance(item.get(k), str) and item[k] for k in fields)


def _instance(item: Any, account_id: str) -> bool:
    return (
        _strings(
            item,
            "id",
            "region",
            "availability_zone",
            "product",
            "offering",
            "name",
            "desired_state",
            "observed_state",
        )
        and item.get("account_id") == account_id
        and re.fullmatch(_INSTANCE, item["id"]) is not None
    )


def _retirement(item: _Record, instance_id: str) -> bool:
    for field in ("due_at", "activation_deadline", "retired_at"):
        if field in item:
            value = item[field]
            if not isinstance(value, str) or not re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", value, re.ASCII
            ):
                return False
            try:
                datetime.fromisoformat(value)
            except ValueError:
                return False
    grace = item.get("grace_seconds")
    return (
        item.get("instance_id") == instance_id
        and _revision(item.get("revision"))
        and item.get("state") in ("active", "scheduled", "review", "retired")
        and type(grace) is int
        and 3600 <= grace <= 31536000
        and all(type(item.get(k)) is bool for k in ("deletion_protected", "can_cancel", "can_manage"))
    )


def _operation(item: Any) -> bool:
    return (
        _strings(item, "id", "instance_id", "status", "created_at")
        and re.fullmatch(_INSTANCE, item["instance_id"]) is not None
    )


def _origin(origin: str) -> SplitResult:
    _check(origin, r"https?://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?/?", "origin")
    try:
        target = urlsplit(origin)
        if not target.hostname or target.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("Invalid origin") from None
    if target.scheme == "http" and target.hostname not in {"127.0.0.1", "::1"}:
        raise ValueError("Use HTTPS or an explicit loopback address")
    return target


def _valid_origin(value: Any) -> bool:
    try:
        origin = _origin(value)
        return origin.scheme == "https" and not origin.path
    except ValueError:
        return False


def _binding(item: _Record, account_id: str, instance_id: str) -> bool:
    return (
        item.get("cloud_account_id") == account_id
        and item.get("instance_id") == instance_id
        and "status" not in item
        and _valid_origin(item.get("deployment_origin"))
        and _strings(item, "attempt_id", "organization_id", "deployment_origin", "redeemed_at", "bound_at")
        and all(re.fullmatch(_ATTEMPT, item[k]) for k in ("attempt_id", "organization_id"))
    )


class Client:
    """Use a trusted HTTPS API origin and a short-lived human access token."""

    __slots__ = ("_origin", "_timeout", "_token")

    def __init__(self, *, origin: str, access_token: str, timeout: float = 20):
        if type(timeout) not in (int, float) or not 0 < timeout <= 300:
            raise ValueError("Invalid timeout")
        self._origin = _origin(origin)
        self._token = _check(access_token, r"[a-zA-Z0-9._~+/-]+=*", "access token")
        if len(self._token) > 8192:
            raise ValueError("Invalid access token")
        self._timeout = timeout

    def _request(
        self,
        path: str,
        valid: Callable[[_Record, int], bool],
        *,
        post: bool = False,
        body: bytes | None = None,
        key: str | None = None,
        statuses: tuple[int, ...] = (200,),
        nullable: bool = False,
    ) -> _Record | None:
        headers = {"Authorization": "Bearer " + self._token, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        # One connection per call. No redirect, retry or ambient cookie handling.
        transport = (
            http.client.HTTPSConnection if self._origin.scheme == "https" else http.client.HTTPConnection
        )
        conn = transport(self._origin.netloc, timeout=self._timeout)
        status = 0
        try:
            conn.request("POST" if post else "GET", "/api/v1/accounts" + path, body, headers)
            response = conn.getresponse()
            status = response.status
            retry = response.getheader("Retry-After") or ""
            retry_seconds = int(retry) if re.fullmatch(r"[0-9]{1,9}", retry) else 0
            payload = _response(response)
        except (http.client.HTTPException, OSError, ValueError, RecursionError, OverflowError):
            raise ApiError("INVALID_RESPONSE" if status else "TRANSPORT_ERROR", status, post) from None
        finally:
            conn.close()
        if status not in statuses:
            error = payload.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if not isinstance(code, str) or code not in _ERROR_CODES:
                raise ApiError("HTTP_ERROR", status, post, retry_seconds)
            # The platform rechecks authority after consulting the native Team service.
            uncertain = post and (
                status < 400 or status == 408 or status >= 500 or (body is None and status in (401, 404, 409))
            )
            raise ApiError(code, status, uncertain, retry_seconds)
        data = payload.get("data")
        if "error" in payload:
            raise ApiError("INVALID_RESPONSE", status, post)
        if nullable and "data" in payload and data is None:
            return None
        if not isinstance(data, dict) or not valid(data, status):
            raise ApiError("INVALID_RESPONSE", status, post)
        return data

    def list_accounts(self, *, limit: int | None = None, after: str | None = None) -> _Record:
        return cast(
            _Record,
            self._request(
                _query(limit, after),
                lambda d, _: isinstance(d.get("accounts"), list)
                and all(
                    _strings(x, "id", "name", "kind") and re.fullmatch(_IDENTIFIER, x["id"])
                    for x in d["accounts"]
                ),
            ),
        )

    def list_instances(
        self, account_id: str, *, limit: int | None = None, after: str | None = None
    ) -> _Record:
        path = _account(account_id) + "/instances" + _query(limit, after)
        return cast(
            _Record,
            self._request(
                path,
                lambda d, _: isinstance(d.get("instances"), list)
                and all(_instance(x, account_id) for x in d["instances"]),
            ),
        )

    def get_instance(self, account_id: str, instance_id: str) -> _Record:
        path = _instance_path(account_id, instance_id)
        return cast(
            _Record,
            self._request(
                path, lambda d, _: _instance(d, account_id) and instance_id in (d.get("id"), d.get("iui"))
            ),
        )

    def create_instance(self, account_id: str, request: InstanceRequest, idempotency_key: str) -> _Record:
        def accepted(data: _Record, _: int) -> bool:
            return (
                _instance(data.get("instance"), account_id)
                and _operation(data.get("operation"))
                and data["operation"]["instance_id"] == data["instance"]["id"]
            )

        return cast(
            _Record,
            self._request(
                _account(account_id) + "/instances",
                accepted,
                post=True,
                body=_creation(request),
                key=_check(idempotency_key, _IDENTIFIER, "idempotency key"),
                statuses=(202,),
            ),
        )

    def get_instance_retirement(self, account_id: str, instance_id: str) -> Retirement:
        """Read hosted Personal deletion protection, deadlines and current authority."""
        return cast(
            Retirement,
            self._request(
                _instance_path(account_id, instance_id) + "/retirement",
                lambda d, _: _retirement(d, instance_id),
            ),
        )

    def change_instance_retirement(
        self, account_id: str, instance_id: str, request: RetirementRequest, idempotency_key: str
    ) -> Retirement:
        """Change protection or retirement. Confirm unprotect and schedule with the exact instance ID."""
        return cast(
            Retirement,
            self._request(
                _instance_path(account_id, instance_id) + "/retirement",
                lambda d, _: _retirement(d, instance_id),
                post=True,
                body=_retirement_change(request, instance_id),
                key=_check(idempotency_key, _IDENTIFIER, "idempotency key"),
            ),
        )

    def get_operation(self, account_id: str, operation_id: str) -> _Record:
        path = _account(account_id) + "/operations/" + _check(operation_id, _IDENTIFIER, "operation ID")
        return cast(_Record, self._request(path, lambda d, _: _operation(d) and d.get("id") == operation_id))

    def list_usage_events(
        self,
        account_id: str,
        *,
        limit: int | None = None,
        after: str | None = None,
        product: str | None = None,
        instance_id: str | None = None,
        meter: str | None = None,
        source: str | None = None,
        event_id: str | None = None,
        from_: str | None = None,
        to: str | None = None,
    ) -> _Record:
        query = _query(
            limit,
            after,
            r"use_[a-f0-9]{32}",
            product=product,
            instance_id=instance_id,
            meter=meter,
            source=source,
            event_id=event_id,
            from_=from_,
            to=to,
        )
        return cast(
            _Record,
            self._request(
                _account(account_id) + "/usage" + query,
                lambda d, _: isinstance(d.get("events"), list)
                and all(
                    _strings(e, "instance_id", "quantity")
                    and e.get("account_id") == account_id
                    and re.fullmatch(_INSTANCE, e["instance_id"])
                    for e in d["events"]
                ),
            ),
        )

    def get_billing_ledger(
        self, account_id: str, *, limit: int | None = None, after: str | None = None
    ) -> _Record:
        path = _account(account_id) + "/billing/ledger" + _query(limit, after, r"ble_[a-f0-9]{32}")
        return cast(
            _Record,
            self._request(
                path,
                lambda d, _: d.get("account_id") == account_id
                and isinstance(d.get("entries"), list)
                and d.get("book") == "test"
                and d.get("currency") == "USD"
                and _strings(d, "balance", "reserved", "available")
                and all(_strings(e, "amount") for e in d["entries"]),
            ),
        )

    def start_team_organization_binding(
        self,
        account_id: str,
        instance_id: str,
        idempotency_key: str,
    ) -> _Record:
        path = _instance_path(account_id, instance_id) + "/organization-bindings"
        return cast(
            _Record,
            self._request(
                path,
                lambda d, _: d.get("cloud_account_id") == account_id
                and d.get("allocation_id") == instance_id
                and _strings(d, "id", "cloud_origin", "deployment_origin", "expires_at")
                and _valid_origin(d["cloud_origin"])
                and _valid_origin(d["deployment_origin"])
                and bool(re.fullmatch(_ATTEMPT, d["id"]))
                and d.get("console_url") == d["cloud_origin"] + "/scoplen/instances/" + instance_id,
                post=True,
                key=_check(idempotency_key, _IDENTIFIER, "idempotency key"),
                statuses=(201,),
            ),
        )

    def complete_team_organization_binding(
        self,
        account_id: str,
        instance_id: str,
        attempt_id: str,
    ) -> _Record:
        path = (
            _instance_path(account_id, instance_id)
            + "/organization-bindings/"
            + _check(attempt_id, _ATTEMPT, "attempt ID")
        )

        def complete(data: _Record, status: int) -> bool:
            if status == 202:
                return data == {"status": "pending"}
            return _binding(data, account_id, instance_id) and data.get("attempt_id") == attempt_id

        return cast(_Record, self._request(path + "/complete", complete, post=True, statuses=(200, 202)))

    def get_team_organization_binding(self, account_id: str, instance_id: str) -> _Record | None:
        return self._request(
            _instance_path(account_id, instance_id) + "/organization-binding",
            lambda d, _: _binding(d, account_id, instance_id),
            nullable=True,
        )
