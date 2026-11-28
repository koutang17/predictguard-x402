"""Run three local Agent scenarios through the complete HTTP 402 flow."""

import base64
import json
import os
import urllib.error
import urllib.request


BASE_URL = os.getenv("PREDICTGUARD_URL", "http://127.0.0.1:8402")
RESOURCE = "/v1/audit-edge"
SCENARIOS = [
    (
        "Positive-edge single-leg trade",
        {
            "market": "BTC-15m",
            "side": "UP",
            "p_win": 0.561,
            "ask_price": 0.516,
            "fee_rate_taker": 0.02,
            "bankroll": 100.0,
        },
    ),
    (
        "Apparent edge erased by the 2% taker fee",
        {
            "market": "ETH-15m",
            "side": "DOWN",
            "p_win": 0.520,
            "ask_price": 0.516,
            "fee_rate_taker": 0.02,
            "bankroll": 100.0,
        },
    ),
    (
        "High-risk two-leg split order",
        {
            "market": "POLYMARKET",
            "side": "YES",
            "p_win": 0.561,
            "ask_price": 0.516,
            "fee_rate_taker": 0.02,
            "bankroll": 100.0,
            "split_enabled": True,
        },
    ),
]


def request_audit(payload, payment=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if payment:
        headers["X-PAYMENT"] = payment
    request = urllib.request.Request(
        BASE_URL.rstrip("/") + RESOURCE,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read())


def make_payment(challenge, scenario_number):
    if os.getenv("X402_MODE", "demo") == "goat_testnet":
        credential = os.getenv("X402_PAYMENT", "").strip()
        if not credential:
            raise RuntimeError(
                "Set X402_PAYMENT to a real testnet payment credential in "
                "goat_testnet mode"
            )
        return credential

    requirement = challenge["accepts"][0]
    credential = {
        "x402Version": 1,
        "scheme": "exact",
        "network": requirement["network"],
        "asset": requirement["asset"],
        "amount": requirement["maxAmountRequired"],
        "payTo": requirement["payTo"],
        "txHash": f"demo-tx-scenario-{scenario_number}",
    }
    return base64.b64encode(
        json.dumps(credential, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")


def print_step(label, value):
    print(f"\n{label}")
    print(json.dumps(value, indent=2, sort_keys=True))


def main():
    print(f"PredictGuard Agent demo targeting {BASE_URL}")
    for number, (name, payload) in enumerate(SCENARIOS, start=1):
        print("\n" + "=" * 72)
        print(f"SCENARIO {number}: {name}")
        print_step("Agent order payload", payload)

        status, _, challenge = request_audit(payload)
        print_step(f"1) Initial request -> HTTP {status}", challenge)
        if status != 402:
            raise RuntimeError(f"Expected HTTP 402 challenge, received {status}")

        payment = make_payment(challenge, number)
        print(
            "2) Parsed x402 challenge and created a verifiable "
            f"{os.getenv('X402_MODE', 'demo')} payment credential"
        )

        status, headers, result = request_audit(payload, payment)
        print_step(f"3) Retry with X-PAYMENT -> HTTP {status}", result)
        if status != 200:
            raise RuntimeError(f"Expected HTTP 200 audit, received {status}")
        print(
            "Payment response header present: "
            + str("X-PAYMENT-RESPONSE" in headers or "X-Payment-Response" in headers)
        )
        print(f"FINAL RISK VERDICT: {result['audit']['decision']}")

    print("\nAll three x402 Agent scenarios completed successfully.")


if __name__ == "__main__":
    main()
