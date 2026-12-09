"""Read-only ProxyAPI key-budget inspection; never invokes inference or writes keys."""

from decimal import Decimal, InvalidOperation
import json
import os
import time
import httpx
from .maintenance import provider_budget_review
from .provider import _quiet_http_diagnostics

ENDPOINT = "https://api.proxyapi.ru/proxyapi/balance"


def micro(value, *, provider_balance=False):
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError("invalid_amount")
    amount = Decimal(value) * 1000000
    if not amount.is_finite() or amount < 0:
        raise ValueError("invalid_amount")
    integral = amount.to_integral_value()
    # Only debit and remaining balance can have a sub-microruble float tail.
    tolerance = Decimal("0.05") if provider_balance else Decimal(0)
    if abs(amount - integral) > tolerance:
        raise ValueError("invalid_amount")
    return int(integral)


@_quiet_http_diagnostics()
def inspect(key, *, transport=None, timeout=15):
    if not key or len(key) > 512 or any(ord(c) < 32 for c in key):
        return {"decision": "NO_GO", "reason": "credential_missing_or_invalid"}
    try:
        with httpx.Client(
            transport=transport or httpx.HTTPTransport(retries=0),
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            with client.stream(
                "GET", ENDPOINT, headers={"Authorization": "Bearer " + key}
            ) as response:
                if response.status_code != 200:
                    return {
                        "decision": "NO_GO",
                        "reason": "balance_access_failed",
                        "http_status": response.status_code,
                    }
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 16384:
                        raise ValueError("response_size")
        value = json.loads(body, parse_float=Decimal)
        remaining = micro(value["balance"], provider_balance=True)
        result = {
            "source": "authenticated_balance",
            "provider": "proxyapi",
            "currency": "RUB",
            "checked_at": int(time.time()),
            "remaining_micro": remaining,
            "new_reserve_micro": 33695400,
            "aggregate_micro": 105556600,
            "inference_calls": 0,
        }
        if not isinstance(value.get("budget"), dict):
            return dict(
                result,
                decision="NO_GO",
                reason="key_budget_not_returned",
                account_balance_micro=remaining,
            )
        result.update(
            limit_micro=micro(value["budget"]["limit"]),
            used_micro=micro(value["budget"]["used"], provider_balance=True),
        )
        result.update(
            provider_budget_review(
                result, new_reserve_micro=33695400, aggregate_micro=105556600
            )
        )
        return result
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        InvalidOperation,
        AttributeError,
    ):
        return {"decision": "NO_GO", "reason": "balance_read_failed"}


def main():
    try:
        result = inspect(os.environ.get("AGROSCAN_V7_QWEN_API_KEY", ""))
    except Exception:
        result = {"decision": "NO_GO", "reason": "balance_read_failed"}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
