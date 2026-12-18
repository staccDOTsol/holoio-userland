# HoloIO graph compute buy/sell (Userland)

Baked into HoloIO Userland (`agent/userland_agent.py`) so an online ISO can advance to the HoloIO graph at boot:

## Buy graph compute
- On boot, when a default IPv4 route exists (`network=online`), `UserlandAgent.graph_advance()` calls:
  - `GET https://rpc.holosol.xyz/holoio/v1/compute/good?duration=hour&capability=gpu&task=inference&model=HoloIO%20Qwen3.5-0.8B%20abliterated%20v3`
  - `POST https://rpc.holosol.xyz/holoio/v1/compute/rent` with `{duration:"hour", capability:["gpu"], task:"inference", min_vram_gb:8, model:"HoloIO Qwen3.5-0.8B abliterated v3", prompt:...}`
- Records discovery + x402 rent challenge (`accepts`, `passthru`, `prepaid_alternative`) in `/var/lib/holoio/graph.json` and emits `HOLOIO_USERLAND_GRAPH`.
- Optional `X402_PAYMENT_SIGNATURE` / `PAYMENT_SIGNATURE` env is forwarded on rent when supplied. A Solana wallet is baked (/etc/holoio/wallet.json, materialized at /var/lib/holoio/wallet.json root-600; public test keypair committed in repo — rotate before funding).

## Sell own local inference
- Non-oneshot boots start a baked OpenAI-compatible inference seller on `0.0.0.0:8080` (`HOLOIO_SELL_PORT` override):
  - `GET /health`, `GET /v1/models`
  - `POST /v1/chat/completions`
- Payment: returns HTTP 402 with an x402-v2 style offer to pay SOL to the agent's Ed25519 public key (base58 Solana address; wallet address in banner and /var/lib/holoio/wallet.pubkey, key /var/lib/holoio/wallet.json). `X-Holio-Payment` / `PAYMENT-SIGNATURE` / `X-Payment` header carries the Solana transaction signature.
- Verification: Solana JSON-RPC `getTransaction`; requires successful tx, recipient (agent address) in account keys, and post-minus-pre balance delta >= `HOLOIO_SELL_PRICE_LAMPORTS` (default 100000 lamports). Replay-protected via in-memory seen set + `/var/lib/holoio/seller_payments.jsonl`.
- On verified payment, runs the baked HoloIO abliterated model via llama.cpp under the model lock and returns an OpenAI-compatible completion with a signed `hr1` receipt (`kind:"userland.sell"`, payment signature bound into receipt).

## Evidence
`results/graph_buy_sell_uat.json` (all checks true):
- live discovery ok (`holoio/compute-good/4`, offers > 0)
- live rent returns 402 x402 challenge with accepts
- seller `/health` 200, payTo equals agent Solana address
- unauthenticated inference POST returns 402 payment_required
- invalid payment signature rejected

Honest limits: live paid seller inference was not executed on-chain in this test; endpoint reachability from outside NAT requires port mapping/tunnel; spend requires a funded Solana wallet transaction signature.
