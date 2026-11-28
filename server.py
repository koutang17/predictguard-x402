"""Zero-dependency HTTP 402 API for the PredictGuard risk engine."""

import base64
import binascii
import json
import os
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from risk_engine import audit_prediction_edge


SERVICE_VERSION = "1.0.0"
RESOURCE = "/v1/audit-edge"
NETWORK = "goat-testnet"
AMOUNT_REQUIRED = "5000"
PRICE_USD = "0.005"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
MAX_BODY_BYTES = 64 * 1024


class PaymentError(ValueError):
    """Raised when an x402 payment credential cannot be verified."""


def _encode_header(value):
    raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _decode_payment(token):
    try:
        decoded = base64.b64decode(token, validate=True).decode("utf-8")
        payload = json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PaymentError("Payment credential must be Base64-encoded JSON") from exc
    if not isinstance(payload, dict):
        raise PaymentError("Payment credential must decode to a JSON object")
    return payload


def payment_challenge():
    pay_to = os.getenv("GOAT_PAY_TO_ADDRESS", ZERO_ADDRESS)
    return {
        "x402Version": 1,
        "error": "Payment Required",
        "accepts": [
            {
                "scheme": "exact",
                "network": NETWORK,
                "maxAmountRequired": AMOUNT_REQUIRED,
                "asset": "USDC",
                "priceUsd": PRICE_USD,
                "payTo": pay_to,
                "resource": RESOURCE,
                "description": (
                    "Pre-trade fee-aware edge & adverse-selection audit "
                    "for prediction market agents"
                ),
            }
        ],
    }


def _verify_demo(token):
    payload = _decode_payment(token)
    tx_hash = payload.get("txHash")
    if not isinstance(tx_hash, str) or not tx_hash.strip():
        raise PaymentError("Demo payment requires a non-empty txHash")
    if payload.get("network") != NETWORK:
        raise PaymentError(f"Payment network must be {NETWORK}")
    try:
        amount = Decimal(str(payload.get("amount")))
    except (InvalidOperation, ValueError) as exc:
        raise PaymentError("Payment amount must be numeric") from exc
    if not amount.is_finite() or amount < Decimal(AMOUNT_REQUIRED):
        raise PaymentError(f"Payment amount must be at least {AMOUNT_REQUIRED}")
    return {
        "verified": True,
        "mode": "demo",
        "network": NETWORK,
        "amount": str(amount),
        "txHash": tx_hash,
    }


def _verify_goat_testnet(token):
    facilitator = os.getenv("GOAT_X402_FACILITATOR_URL", "").strip()
    if not facilitator:
        raise PaymentError(
            "Configure GOAT_X402_FACILITATOR_URL before using goat_testnet mode"
        )

    payload = _decode_payment(token)
    verify_url = facilitator.rstrip("/")
    if not verify_url.endswith("/verify"):
        verify_url += "/verify"
    request_body = json.dumps(
        {
            "x402Version": 1,
            "paymentPayload": payload,
            "paymentRequirements": payment_challenge()["accepts"][0],
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        verify_url,
        data=request_body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise PaymentError(f"Facilitator verification failed: {exc}") from exc

    if not isinstance(result, dict) or not (
        result.get("isValid") is True or result.get("valid") is True
    ):
        reason = "Facilitator rejected the payment credential"
        if isinstance(result, dict) and result.get("invalidReason"):
            reason += f": {result['invalidReason']}"
        raise PaymentError(reason)

    return {
        "verified": True,
        "mode": "goat_testnet",
        "network": NETWORK,
        "amount": AMOUNT_REQUIRED,
        "txHash": payload.get("txHash", "facilitator-verified"),
        "facilitator": verify_url,
    }


def verify_payment(token):
    mode = os.getenv("X402_MODE", "demo")
    if mode == "demo":
        return _verify_demo(token)
    if mode == "goat_testnet":
        return _verify_goat_testnet(token)
    raise PaymentError("X402_MODE must be demo or goat_testnet")


class PredictGuardHandler(BaseHTTPRequestHandler):
    server_version = f"PredictGuard/{SERVICE_VERSION}"

    def _send_json(self, status, body, extra_headers=None):
        raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path != "/health":
            self._send_json(404, {"error": "Not Found"})
            return
        self._send_json(
            200,
            {
                "service": "predictguard-x402",
                "version": SERVICE_VERSION,
                "status": "ok",
                "x402_mode": os.getenv("X402_MODE", "demo"),
                "pricing": {"amount": PRICE_USD, "asset": "USDC", "unit": "call"},
                "endpoints": {"health": "GET /health", "audit": f"POST {RESOURCE}"},
            },
        )

    def do_POST(self):
        if self.path != RESOURCE:
            self._send_json(404, {"error": "Not Found"})
            return

        token = self.headers.get("X-PAYMENT") or self.headers.get("Payment-Signature")
        if not token:
            self._send_json(
                402,
                payment_challenge(),
                {"X-PAYMENT-REQUIRED": "true"},
            )
            return

        try:
            receipt = verify_payment(token)
        except PaymentError as exc:
            challenge = payment_challenge()
            challenge["paymentError"] = str(exc)
            self._send_json(
                402,
                challenge,
                {"X-PAYMENT-REQUIRED": "true"},
            )
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return
        if content_length <= 0 or content_length > MAX_BODY_BYTES:
            self._send_json(400, {"error": "Request body must be 1 to 65536 bytes"})
            return
        try:
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            audit = audit_prediction_edge(payload)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self._send_json(400, {"error": str(exc)})
            return

        self._send_json(
            200,
            {"audit": audit, "payment": receipt},
            {"X-PAYMENT-RESPONSE": _encode_header(receipt)},
        )


def create_server(host="127.0.0.1", port=8402):
    return ThreadingHTTPServer((host, port), PredictGuardHandler)


def main():
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8402"))
    mode = os.getenv("X402_MODE", "demo")
    server = create_server(host, port)
    print(f"PredictGuard x402 {SERVICE_VERSION} listening on http://{host}:{port}")
    print(f"X402_MODE={mode}; press Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
