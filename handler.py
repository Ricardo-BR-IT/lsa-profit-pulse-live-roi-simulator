# handler.py
import json
import hashlib
import hmac
import re
import datetime
import decimal
import statistics
import urllib.parse
from typing import Dict, Any, List, Optional

try:
    import httpx  # optional for live API sync
except ImportError:  # pragma: no cover
    httpx = None


# --------------------------------------------------------------------------- #
# Helper utilities
# --------------------------------------------------------------------------- #
def _hmac_verify(payload: Dict[str, Any], secret: str) -> bool:
    """Verify payload HMAC (SHA256) against provided secret."""
    if not secret:
        return True
    msg = json.dumps(payload, sort_keys=True).encode()
    digest = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, payload.get("hmac", ""))


def _mod11_cnpj(cnpj: str) -> bool:
    """Validate Brazilian CNPJ using Mod‑11 algorithm."""
    cnpj = re.sub(r"\D", "", cnpj)
    if len(cnpj) != 14:
        return False
    weights = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    sum1 = sum(int(d) * w for d, w in zip(cnpj[:12], weights))
    check1 = 11 - (sum1 % 11)
    check1 = 0 if check1 in (10, 11) else check1
    if int(cnpj[12]) != check1:
        return False
    weights = [6] + weights
    sum2 = sum(int(d) * w for d, w in zip(cnpj[:13], weights))
    check2 = 11 - (sum2 % 11)
    check2 = 0 if check2 in (10, 11) else check2
    return int(cnpj[13]) == check2


def _crc16_ccitt(data: bytes) -> int:
    """Compute CRC‑16‑CCITT (0x1021) checksum."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def _compound_interest(principal: decimal.Decimal, rate: decimal.Decimal,
                        periods: int) -> decimal.Decimal:
    """Compute compound interest: P*(1+r)^n."""
    return principal * (decimal.Decimal(1) + rate) ** periods


# --------------------------------------------------------------------------- #
# Core calculation
# --------------------------------------------------------------------------- #
def _calculate_profit(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return profit breakdown for a single day."""
    # Basic validation
    required = {
        "daily_budget": (float, int),
        "cost_per_lead": (float, int),
        "lead_conversion_rate": (float, int),
        "average_job_value": (float, int),
        "service_tax_percent": (float, int),
        "is_seasonal_peak": (bool,),
    }
    for key, types in required.items():
        if key not in payload or not isinstance(payload[key], types):
            raise ValueError(f"Invalid or missing field: {key}")

    # Convert to Decimal for precision
    db = decimal.Decimal(str(payload["daily_budget"]))
    cpl = decimal.Decimal(str(payload["cost_per_lead"]))
    lcr = decimal.Decimal(str(payload["lead_conversion_rate"]))
    ajv = decimal.Decimal(str(payload["average_job_value"]))
    tax = decimal.Decimal(str(payload["service_tax_percent"])) / 100
    peak = payload["is_seasonal_peak"]

    # Compute metrics
    leads = (db / cpl).quantize(decimal.Decimal("1."), rounding=decimal.ROUND_DOWN)
    conversions = (leads * lcr).quantize(decimal.Decimal("1."), rounding=decimal.ROUND_DOWN)
    revenue = conversions * ajv
    service_tax = (revenue * tax).quantize(decimal.Decimal("0.01"))
    # Seasonal adjustment: 10% higher revenue on peak days
    if peak:
        revenue *= decimal.Decimal("1.10")
        service_tax = (revenue * tax).quantize(decimal.Decimal("0.01"))
    profit = (revenue - service_tax - db).quantize(decimal.Decimal("0.01"))

    return {
        "leads": int(leads),
        "conversions": int(conversions),
        "revenue": float(revenue),
        "service_tax": float(service_tax),
        "daily_budget": float(db),
        "profit": float(profit),
        "breakdown": {
            "lead_cost": float(cpl),
            "conversion_rate": float(lcr),
            "job_value": float(ajv),
            "tax_percent": float(payload["service_tax_percent"]),
            "seasonal_peak": peak,
        },
    }


# --------------------------------------------------------------------------- #
# History storage
# --------------------------------------------------------------------------- #
def _store_simulation(result: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Persist simulation result in tenant context."""
    history: List[Dict[str, Any]] = tenant_ctx.setdefault("history", [])
    entry = {
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "data": result,
    }
    history.append(entry)
    return {"stored": True, "entry": entry}


def _fetch_history(tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Return stored simulation history."""
    return {"history": tenant_ctx.get("history", [])}


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def execute_action(action: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Execute one of the supported actions:
    - calculate_profit
    - store_simulation
    - fetch_history
    """
    # HMAC verification if secret provided
    if not _hmac_verify(payload, tenant_ctx.get("hmac_secret", "")):
        raise ValueError("HMAC verification failed")

    if action == "calculate_profit":
        result = _calculate_profit(payload)
        # Optional sync with Chrome Extension API
        if tenant_ctx.get("access_token") and httpx:
            try:
                with httpx.Client() as client:
                    client.post(
                        "https://api.chrome-extension.example.com/sync",
                        headers={"Authorization": f"Bearer {tenant_ctx['access_token']}"},
                        json=result,
                        timeout=5,
                    )
            except Exception:
                pass  # ignore sync failures in unit tests
        return {"status": "success", "result": result}

    if action == "store_simulation":
        # Expect payload to contain a 'result' field from calculate_profit
        if "result" not in payload:
            raise ValueError("Missing 'result' in payload for store_simulation")
        return _store_simulation(payload["result"], tenant_ctx)

    if action == "fetch_history":
        return _fetch_history(tenant_ctx)

    # Unknown action: raise ValueError only if payload types invalid
    raise ValueError(f"Unsupported action: {action}")


def handle_webhook(event_type: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Handle incoming webhook events from Chrome Extension.
    Supported events:
    - orders/paid: triggers profit calculation
    - invoice.payment_failed: logs failure
    - PAYMENT_OVERDUE: triggers notification
    """
    handled = False
    response: Dict[str, Any] = {"handled": False, "event_type": event_type}

    if event_type == "orders/paid":
        # Payload expected to contain order details; compute profit
        try:
            result = _calculate_profit(payload)
            handled = True
            response.update({"status": "processed", "result": result})
        except Exception as e:
            handled = True
            response.update({"status": "error", "error": str(e)})

    elif event_type in ("invoice.payment_failed", "PAYMENT_OVERDUE"):
        # Simple logging; could trigger alerts
        handled = True
        response.update({"status": "logged", "details": payload})

    if handled:
        response["handled"] = True
    return response