# PredictGuard x402

A zero-runtime-dependency Python demo that gates prediction-market risk audits with GOAT Network-style HTTP 402 micropayments. It combines fee-aware Kelly sizing, minimum net-edge enforcement, and a two-leg adverse-selection guard in an HTTP API, an autonomous demo Agent, and a minimal MCP Tool.

> **Demo only.** This repository never places trades and does not connect to any live-trading process. Demo payments are local, verifiable simulations—not blockchain payments or financial advice.

## Why it matters

An order can appear profitable before fees while having negative expected value after taker costs. PredictGuard rejects that order before an Agent can act on it. It also blocks two-leg split execution when asymmetric fills expose the strategy to adverse selection.

## Architecture

```text
Trading Agent / MCP Host
          |
          | 1. POST /v1/audit-edge
          v
PredictGuard HTTP API ---- no X-PAYMENT ----> HTTP 402 + payment challenge
          |
          | 2. Sign/pay, then retry with X-PAYMENT
          v
Demo verifier OR GOAT testnet Facilitator
          |
          | 3. Verified payment
          v
Fee-aware edge + Kelly + adverse-selection risk engine
          |
          | 4. HTTP 200 + X-PAYMENT-RESPONSE
          v
PASS / REJECT audit, stake cap, reasons, and warnings
```

The paid HTTP route and the direct MCP Tool use the same pure `risk_engine.py` implementation. The MCP adapter performs local risk audits; it does not bypass blockchain settlement because it does not represent the paid HTTP service.

## Payment flow

1. The Agent sends an audit request without payment.
2. The server returns `402 Payment Required`, `X-PAYMENT-REQUIRED: true`, and an x402 v1 challenge for **0.005 USDC per call** (`5000` atomic USDC units).
3. In demo mode, the Agent creates a Base64 JSON credential with `txHash`, `network`, and `amount`. In testnet mode, a real credential is supplied through `X402_PAYMENT`.
4. The Agent retries with `X-PAYMENT` (or `Payment-Signature`).
5. The server verifies the credential locally or through the configured Facilitator, executes the audit, and returns HTTP 200 with a Base64 JSON `X-PAYMENT-RESPONSE` receipt.

## Quick start

Requires Python 3.11 or newer. No packages need to be installed.

Terminal 1:

```bash
python server.py
```

Terminal 2:

```bash
python demo_agent_client.py
```

The client runs three complete `request -> 402 -> credential -> retry -> 200` scenarios:

| Scenario | Expected verdict | Reason |
|---|---|---|
| `p=0.561`, `ask=0.516`, taker fee 2% | `PASS` | Positive net edge; Kelly stake capped at 2% of bankroll |
| `p=0.520`, `ask=0.516`, taker fee 2% | `REJECT` | Apparent 0.004 edge becomes -0.00632 after fees |
| Positive edge with `split_enabled=true` | `REJECT` | Two-leg adverse-selection guard |

Health check:

```bash
curl http://127.0.0.1:8402/health
```

## Risk mathematics

The effective all-in entry cost is

```math
c_{\mathrm{eff}}=p_{\mathrm{ask}}(1+r_{\mathrm{taker}}), \tag{1}
```

and the net probability edge is

```math
e=p_{\mathrm{win}}-c_{\mathrm{eff}}. \tag{2}
```

When \(c_{\mathrm{eff}}<1\) and \(e\geq e_{\min}\), the scaled Kelly bankroll fraction is

```math
f=\max\!\left(0,\frac{p_{\mathrm{win}}-c_{\mathrm{eff}}}{(1+r_{\mathrm{taker}})(1-c_{\mathrm{eff}})}\right)k; \tag{3}
```

otherwise \(f=0\). The recommended stake is

```math
s=\operatorname{round}\!\left(\min(Bf,Bs_{\max}),2\right). \tag{4}
```

Here \(p_{\mathrm{ask}}\) is the best ask price, \(r_{\mathrm{taker}}\) is the externally charged taker fee rate, \(p_{\mathrm{win}}\) is the estimated win probability, \(e_{\min}\) is the minimum net edge, \(k\) is the Kelly scaling factor, \(B\) is available bankroll, and \(s_{\max}\) is the maximum stake fraction. Prices and probabilities are dimensionless values in \([0,1]\); stake uses the same currency unit as bankroll.

A verdict is `PASS` only when the net edge passes the threshold, effective cost is below 1, and split execution is disabled. Split orders produce this explicit warning:

```text
ADVERSE_SELECTION_RISK: Two-leg split orders suffer asymmetric fill bias (+9.3% single-leg vs -14.7% split-leg in 42-window study).
```

The study figures above are preserved from the supplied risk specification; this standalone demo does not independently reproduce that study.

## MCP Tool

Print the schema or invoke the local tool directly:

```bash
python mcp_tool.py --schema
python mcp_tool.py --call '{"market":"BTC-15m","side":"UP","p_win":0.561,"ask_price":0.516}'
```

With no arguments, `mcp_tool.py` speaks newline-delimited JSON-RPC 2.0 over stdio and supports `initialize`, `tools/list`, `tools/call`, and `ping`. MCP hosts can launch `python mcp_tool.py` as a stdio server and call the `audit_prediction_edge` tool.

## Configuration

Copy values from `.env.example` into your process environment. The file is a template; the zero-dependency server deliberately does not load `.env` files automatically.

| Variable | Default | Purpose |
|---|---|---|
| `X402_MODE` | `demo` | `demo` for offline verification or `goat_testnet` for Facilitator verification |
| `GOAT_PAY_TO_ADDRESS` | Zero address | Testnet recipient; never commit a real address or credential |
| `GOAT_X402_FACILITATOR_URL` | Empty | Official Facilitator base URL or full `/verify` endpoint |
| `HOST` / `PORT` | `127.0.0.1` / `8402` | Local API binding |
| `PREDICTGUARD_URL` | `http://127.0.0.1:8402` | Demo Agent target |
| `X402_PAYMENT` | Empty | Real Base64 testnet credential used by the Agent only in testnet mode |

For GOAT testnet mode, set the official Facilitator URL, recipient, and a real testnet payment credential in the environment. The server posts an x402 verification request containing `x402Version`, `paymentPayload`, and `paymentRequirements` to the Facilitator's `/verify` endpoint and accepts a JSON response with `isValid: true` (or `valid: true`). Missing Facilitator configuration returns an actionable 402 error. Never commit the credential.

## Tests and CI

```bash
python -m unittest -v tests_x402
```

The offline suite covers the 402 challenge, invalid and insufficient payments, successful paid audits, the alternate payment header, fee-driven rejection, split-order rejection, receipt validation, missing Facilitator configuration, and MCP discovery/invocation. GitHub Actions runs the same suite on Python 3.11, 3.12, and 3.13.

## Relationship to the live strategy

This is a clean, standalone extraction of the supplied fee-aware edge and execution-risk formulas. It has no imports, paths, processes, credentials, or runtime dependency associated with a live-trading repository. It is designed for grant review, offline testing, and safe integration experiments—not autonomous order execution.

## Security

- Runtime code uses only the Python standard library.
- No private keys, real wallet addresses, API keys, email addresses, or machine-specific paths are included.
- `.env` and local environments are ignored by Git.
- The demo verifier is intentionally not a settlement system; use `goat_testnet` with the official Facilitator for real testnet verification.

## License

MIT — Copyright 2026 Nico / koutang17.
