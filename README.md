# airily.io for Python

A synchronous client for Python 3.11+ using only the standard library. The developer preview uses `/api/v1/accounts` on an API-enabled deployment with operator-provided access. For an on.airily.io invitation, see the separate [Console API](https://on.airily.io/developers) and [CLI](https://github.com/airilyio/cli).

## Install

```sh
python -m pip install https://github.com/airilyio/airilyio-py/releases/download/v0.1.0/airilyio-0.1.0-py3-none-any.whl
```

Use an HTTPS API origin supplied by your operator and a short-lived airily.io human access token. Keep credentials out of source control, logs and agent prompts. The SDK does not acquire credentials or use Console cookies.

```python
import os
from airilyio import Client

client = Client(
    origin=os.environ["AIRILYIO_API_ORIGIN"],
    access_token=os.environ["AIRILYIO_ACCESS_TOKEN"],
)
page = client.list_accounts(limit=10)
print(len(page["accounts"]))
```

Pass an explicitly selected account ID to `list_instances`, `get_instance`, `get_operation`, `list_usage_events` or `get_billing_ledger`. The ledger is for isolated test billing only. Methods return the response's `data` directly. Return the previous `next_cursor` as `after` with identical filters. The usage filter `from_` maps to `from`. Amounts and quantities are decimal strings.

Only call `create_instance(account_id, request, idempotency_key)` or `start_team_organization_binding(account_id, instance_id, idempotency_key)` after approval. Persist a lowercase key before submitting. Instance creation returns an operation receipt. Verify its status.

Use the current source for hosted Team binding. The v0.1.0 wheel expects the older link format. Give the returned `console_url` privately to the authorized owner to open the Team instance in the airily.io Console. `complete_team_organization_binding(account_id, instance_id, attempt_id)` can return `{"status": "pending"}`. Check `get_team_organization_binding` for the recorded association.

## Hosted Scoplen Personal retirement

These methods require a deployment with retirement enabled. The v0.1.0 wheel predates them. To use the current source, run `python -m pip install .` from a reviewed checkout in a fresh virtual environment.

Read the canonical `id` from the selected instance. Reading requires `cloud.instances:read` on the account. A change also requires `cloud.instances:destroy` on that instance.

```python
account_id = os.environ["AIRILYIO_ACCOUNT_ID"]
instance_id = os.environ["AIRILYIO_INSTANCE_ID"]
status = client.get_instance_retirement(account_id, instance_id)
print(status["state"], status.get("due_at"), status["deletion_protected"])
```

For example, to enable deletion protection after approval, persist a new idempotency key and the request before submitting.

```python
if status["can_manage"] and status["state"] == "active" and not status["deletion_protected"]:
    status = client.change_instance_retirement(
        account_id, instance_id,
        {"action": "protect", "revision": status["revision"]},
        os.environ["AIRILYIO_IDEMPOTENCY_KEY"],
    )
```

Both `unprotect` and `schedule` require an explicit `confirmation` matching the exact instance ID. Scheduling starts the grace period. To cancel a requested deletion before its deadline, check both `can_manage` and `can_cancel` and send `cancel` with the latest revision. Re-read on `RETIREMENT_CONFLICT` and review the new state before issuing another change.

## Error handling

Calls do not follow redirects or retry. Errors expose a safe `ApiError` with `code`, `status` (zero for transport failures), `uncertain` and `retry_after_seconds`. If a write is uncertain, reconcile before replaying the exact original request, key or attempt. Invalid local input raises `ValueError`. Responses are limited to 4 MiB. The default socket timeout is 20 seconds, adjustable with `timeout`. Plain HTTP requires the literal address 127.0.0.1 or [::1].

See the [current API contract](https://github.com/airilyio/airilyio-py/blob/main/openapi/openapi.yaml), [v0.1.0 contract](https://github.com/airilyio/airilyio-py/blob/v0.1.0/openapi/openapi.yaml) and [developer tools](https://github.com/airilyio/airilyio). Run `python -m unittest discover -s tests` in an environment with this package installed.
