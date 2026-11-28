"""Offline tests for risk math, x402 verification, HTTP flow, and MCP."""

import base64
import http.client
import json
import os
import threading
import unittest
from unittest import mock

import server
from mcp_tool import handle_message
from risk_engine import ADVERSE_SELECTION_WARNING, audit_prediction_edge


VALID_ORDER = {
    "market": "BTC-15m",
    "side": "UP",
    "p_win": 0.561,
    "ask_price": 0.516,
    "fee_rate_taker": 0.02,
    "bankroll": 100.0,
}


def payment_token(**overrides):
    payload = {
        "x402Version": 1,
        "scheme": "exact",
        "network": "goat-testnet",
        "asset": "USDC",
        "amount": "5000",
        "txHash": "offline-test-payment",
    }
    payload.update(overrides)
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


class RiskEngineTests(unittest.TestCase):
    def test_positive_edge_passes_and_caps_stake(self):
        result = audit_prediction_edge(VALID_ORDER)
        self.assertEqual(result["decision"], "PASS")
        self.assertAlmostEqual(result["c_eff"], 0.52632)
        self.assertAlmostEqual(result["edge"], 0.03468)
        self.assertGreater(result["f_stake"], 0.02)
        self.assertEqual(result["recommended_stake"], 2.0)
        self.assertEqual(result["reject_reasons"], [])

    def test_taker_fee_rejects_apparent_positive_edge(self):
        order = dict(VALID_ORDER, p_win=0.520)
        result = audit_prediction_edge(order)
        self.assertEqual(result["decision"], "REJECT")
        self.assertAlmostEqual(result["c_eff"], 0.52632)
        self.assertAlmostEqual(result["edge"], -0.00632)
        self.assertEqual(result["f_stake"], 0.0)
        self.assertEqual(result["recommended_stake"], 0.0)
        self.assertIn("c_eff=0.52632000", result["reject_reasons"][0])

    def test_split_order_is_rejected_with_adverse_selection_warning(self):
        result = audit_prediction_edge(dict(VALID_ORDER, split_enabled=True))
        self.assertEqual(result["decision"], "REJECT")
        self.assertEqual(result["warnings"], [ADVERSE_SELECTION_WARNING])
        self.assertTrue(any("adverse-selection" in r for r in result["reject_reasons"]))

    def test_fee_adjusted_cost_at_or_above_one_blocks_kelly(self):
        result = audit_prediction_edge(dict(VALID_ORDER, p_win=1.0, ask_price=0.99))
        self.assertEqual(result["decision"], "REJECT")
        self.assertGreaterEqual(result["c_eff"], 1.0)
        self.assertEqual(result["f_stake"], 0.0)

    def test_invalid_probability_is_rejected_at_boundary(self):
        with self.assertRaisesRegex(ValueError, "p_win"):
            audit_prediction_edge(dict(VALID_ORDER, p_win=1.01))


class HttpX402Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(
            os.environ,
            {
                "X402_MODE": "demo",
                "GOAT_PAY_TO_ADDRESS": server.ZERO_ADDRESS,
                "GOAT_X402_FACILITATOR_URL": "",
            },
        )
        cls.env.start()
        cls.httpd = server.create_server("127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls.env.stop()

    def request(self, method, path, payload=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps(payload) if payload is not None else None
        request_headers = dict(headers or {})
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        response_body = json.loads(response.read().decode("utf-8"))
        result = response.status, dict(response.getheaders()), response_body
        connection.close()
        return result

    def test_health_reports_mode_price_and_endpoints(self):
        status, _, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["x402_mode"], "demo")
        self.assertEqual(body["pricing"]["amount"], "0.005")
        self.assertIn("audit", body["endpoints"])

    def test_missing_payment_returns_standard_402_challenge(self):
        status, headers, body = self.request("POST", server.RESOURCE, VALID_ORDER)
        self.assertEqual(status, 402)
        self.assertEqual(headers["X-PAYMENT-REQUIRED"], "true")
        self.assertEqual(body["x402Version"], 1)
        requirement = body["accepts"][0]
        self.assertEqual(requirement["network"], "goat-testnet")
        self.assertEqual(requirement["maxAmountRequired"], "5000")
        self.assertEqual(requirement["payTo"], server.ZERO_ADDRESS)

    def test_invalid_payment_returns_402(self):
        status, _, body = self.request(
            "POST", server.RESOURCE, VALID_ORDER, {"X-PAYMENT": "not-base64!"}
        )
        self.assertEqual(status, 402)
        self.assertIn("Base64", body["paymentError"])

    def test_underpayment_is_rejected(self):
        status, _, body = self.request(
            "POST",
            server.RESOURCE,
            VALID_ORDER,
            {"X-PAYMENT": payment_token(amount="4999")},
        )
        self.assertEqual(status, 402)
        self.assertIn("at least 5000", body["paymentError"])

    def test_valid_payment_unlocks_audit_and_receipt(self):
        status, headers, body = self.request(
            "POST", server.RESOURCE, VALID_ORDER, {"X-PAYMENT": payment_token()}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["audit"]["decision"], "PASS")
        self.assertEqual(body["payment"]["mode"], "demo")
        self.assertTrue(body["payment"]["verified"])
        encoded_receipt = headers["X-PAYMENT-RESPONSE"]
        receipt = json.loads(base64.b64decode(encoded_receipt).decode("utf-8"))
        self.assertEqual(receipt["txHash"], "offline-test-payment")

    def test_payment_signature_alias_is_supported(self):
        status, _, body = self.request(
            "POST",
            server.RESOURCE,
            VALID_ORDER,
            {"Payment-Signature": payment_token(txHash="alias-payment")},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["payment"]["txHash"], "alias-payment")

    def test_fee_negative_edge_is_rejected_after_payment(self):
        order = dict(VALID_ORDER, p_win=0.520)
        status, _, body = self.request(
            "POST", server.RESOURCE, order, {"X-PAYMENT": payment_token()}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["audit"]["decision"], "REJECT")
        self.assertLess(body["audit"]["edge"], 0)

    def test_goat_mode_without_facilitator_has_actionable_error(self):
        with mock.patch.dict(
            os.environ,
            {"X402_MODE": "goat_testnet", "GOAT_X402_FACILITATOR_URL": ""},
        ):
            status, _, body = self.request(
                "POST", server.RESOURCE, VALID_ORDER, {"X-PAYMENT": payment_token()}
            )
        self.assertEqual(status, 402)
        self.assertIn("GOAT_X402_FACILITATOR_URL", body["paymentError"])


class McpAdapterTests(unittest.TestCase):
    def test_tools_list_exposes_schema(self):
        response = handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tool = response["result"]["tools"][0]
        self.assertEqual(tool["name"], "audit_prediction_edge")
        self.assertIn("p_win", tool["inputSchema"]["properties"])

    def test_tools_call_returns_structured_audit(self):
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "audit_prediction_edge", "arguments": VALID_ORDER},
            }
        )
        self.assertEqual(response["result"]["structuredContent"]["decision"], "PASS")
        self.assertFalse(response["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
