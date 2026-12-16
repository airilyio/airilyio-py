# airily.io for Python

A synchronous client for Python 3.11+ using only the standard library. The developer preview requires an API-enabled deployment and operator-provided access. There is no public hosted API endpoint.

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

Only call `create_instance(account_id, request, idempotency_key)` or `start_team_organization_binding(account_id, instance_id, idempotency_key)` after approval. Persist a lowercase key before submitting. Instance creation returns an operation receipt. Verify its status. Give the binding link privately to the authorized owner. `complete_team_organization_binding(account_id, instance_id, attempt_id)` can return `{"status": "pending"}`. Check `get_team_organization_binding` for the recorded association.

Calls do not follow redirects or retry. Errors expose a safe `ApiError` with `code`, `status` (zero for transport failures), `uncertain` and `retry_after_seconds`. If a write is uncertain, reconcile before replaying the exact original request, key or attempt. Invalid local input raises `ValueError`. Responses are limited to 4 MiB. The default socket timeout is 20 seconds, adjustable with `timeout`. Plain HTTP requires the literal address 127.0.0.1 or [::1].

See the [API contract for this SDK](https://github.com/airilyio/airilyio-py/blob/v0.1.0/openapi/openapi.yaml) and the [developer tools](https://github.com/airilyio/airilyio). Run `python -m unittest discover -s tests` in an environment with this package installed.
