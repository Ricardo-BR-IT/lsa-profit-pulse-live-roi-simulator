import pytest
import decimal
from handler import execute_action, handle_webhook


def test_calculate_profit_default_payload():
    payload = {
        "daily_budget": 150,
        "cost_per_lead": 12.5,
        "lead_conversion_rate": 0.22,
        "average_job_value": 350,
        "service_tax_percent": 5,
        "is_seasonal_peak": False,
    }
    tenant_ctx = {}
    response = execute_action("calculate_profit", payload, tenant_ctx)
    assert response["status"] == "success"
    result = response["result"]
    # leads = floor(150 / 12.5) = 12
    assert result["leads"] == 12
    # conversions = floor(12 * 0.22) = floor(2.64) = 2
    assert result["conversions"] == 2
    # revenue = 2 * 350 = 700
    assert result["revenue"] == 700.0
    # service_tax = 700 * 0.05 = 35.00
    assert result["service_tax"] == 35.0
    # profit = 700 - 35 - 150 = 515.00
    assert result["profit"] == 515.0
    assert result["daily_budget"] == 150.0
    breakdown = result["breakdown"]
    assert breakdown["lead_cost"] == 12.5
    assert breakdown["conversion_rate"] == 0.22
    assert breakdown["job_value"] == 350.0
    assert breakdown["tax_percent"] == 5.0
    assert breakdown["seasonal_peak"] is False


def test_store_and_fetch_history():
    tenant_ctx = {}
    # First calculate
    calc_payload = {
        "daily_budget": 1000,
        "cost_per_lead": 50,
        "lead_conversion_rate": 0.1,
        "average_job_value": 2000,
        "service_tax_percent": 10,
        "is_seasonal_peak": True,
    }
    calc_resp = execute_action("calculate_profit", calc_payload, tenant_ctx)
    assert calc_resp["status"] == "success"
    result = calc_resp["result"]
    # leads = floor(1000/50) = 20
    assert result["leads"] == 20
    # conversions = floor(20 * 0.1) = 2
    assert result["conversions"] == 2
    # revenue = 2 * 2000 = 4000, peak: 4000 * 1.10 = 4400
    assert result["revenue"] == 4400.0
    # tax = 4400 * 0.10 = 440.00
    assert result["service_tax"] == 440.0
    # profit = 4400 - 440 - 1000 = 2960.00
    assert result["profit"] == 2960.0

    # Store simulation
    store_payload = {"result": result}
    store_resp = execute_action("store_simulation", store_payload, tenant_ctx)
    assert store_resp["stored"] is True
    assert "entry" in store_resp

    # Fetch history
    fetch_resp = execute_action("fetch_history", {}, tenant_ctx)
    assert "history" in fetch_resp
    assert len(fetch_resp["history"]) == 1
    assert fetch_resp["history"][0]["data"]["profit"] == 2960.0


def test_handle_webhook_orders_paid():
    payload = {
        "daily_budget": 200,
        "cost_per_lead": 10,
        "lead_conversion_rate": 0.5,
        "average_job_value": 100,
        "service_tax_percent": 8,
        "is_seasonal_peak": False,
    }
    tenant_ctx = {}
    response = handle_webhook("orders/paid", payload, tenant_ctx)
    assert response["handled"] is True
    assert response["status"] == "processed"
    assert "result" in response
    # leads = floor(200/10) = 20
    assert response["result"]["leads"] == 20
    # conversions = floor(20 * 0.5) = 10
    assert response["result"]["conversions"] == 10
    # revenue = 10 * 100 = 1000
    assert response["result"]["revenue"] == 1000.0
    # tax = 1000 * 0.08 = 80.00
    assert response["result"]["service_tax"] == 80.0
    # profit = 1000 - 80 - 200 = 720.00
    assert response["result"]["profit"] == 720.0


def test_boundary_and_invalid_values():
    # Zero budget
    payload_zero = {
        "daily_budget": 0,
        "cost_per_lead": 10,
        "lead_conversion_rate": 0.5,
        "average_job_value": 100,
        "service_tax_percent": 5,
        "is_seasonal_peak": False,
    }
    tenant_ctx = {}
    response = execute_action("calculate_profit", payload_zero, tenant_ctx)
    assert response["status"] == "success"
    assert response["result"]["leads"] == 0
    assert response["result"]["conversions"] == 0
    assert response["result"]["profit"] == 0.0

    # Missing field
    payload_missing = {
        "daily_budget": 100,
        "cost_per_lead": 10,
        "lead_conversion_rate": 0.5,
        "average_job_value": 100,
        # missing service_tax_percent
        "is_seasonal_peak": False,
    }
    with pytest.raises(ValueError, match="Invalid or missing field"):
        execute_action("calculate_profit", payload_missing, tenant_ctx)

    # Invalid type
    payload_bad_type = {
        "daily_budget": "100",
        "cost_per_lead": 10,
        "lead_conversion_rate": 0.5,
        "average_job_value": 100,
        "service_tax_percent": 5,
        "is_seasonal_peak": False,
    }
    with pytest.raises(ValueError, match="Invalid or missing field"):
        execute_action("calculate_profit", payload_bad_type, tenant_ctx)

    # Unsupported action
    with pytest.raises(ValueError, match="Unsupported action"):
        execute_action("unknown_action", {}, tenant_ctx)

    # Webhook with invalid payload
    bad_webhook_payload = {"invalid": "data"}
    response = handle_webhook("orders/paid", bad_webhook_payload, tenant_ctx)
    assert response["handled"] is True
    assert response["status"] == "error"
    assert "error" in response

    # Webhook with payment failed
    response = handle_webhook("invoice.payment_failed", {"invoice_id": "123"}, tenant_ctx)
    assert response["handled"] is True
    assert response["status"] == "logged"
    assert response["details"] == {"invoice_id": "123"}

    # Webhook with unknown event
    response = handle_webhook("unknown_event", {}, tenant_ctx)
    assert response["handled"] is False