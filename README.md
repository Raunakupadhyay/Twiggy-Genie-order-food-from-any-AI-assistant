# Twiggy Genie

A simulated food ordering service for six Indian cities. Includes the supplied 120 restaurants, 3,000 dishes and 40 intents. Runs on Python 3.12 without an API key.

## Run locally

Unzip and open the project directory in a terminal. Create a virtual environment with `python -m venv .venv`. Activate it with `.venv\Scripts\activate` on Windows cmd or `source .venv/bin/activate` on macOS/Linux.

```sh
python -m pip install -r requirements.txt
python -m uvicorn app:app --port 8000
```

Open http://127.0.0.1:8000 and choose Sign in, then Try as guest or register. Use Bengaluru, veg, a ₹1500 budget and try “paneer”, “make it two”, “preview”, “yes”, then “track”. For a swap try “swap the paneer for something less spicy” before checkout. Use “clear cart” to start again. Updating preferences clears the cart.

## Connect an MCP client

Create a new isolated test user with this Bash command.

```sh
curl -X POST http://127.0.0.1:8000/api/eval/token -H 'Content-Type: application/json' -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Copy the token value from the JSON response. In MCP Inspector choose Streamable HTTP, URL http://127.0.0.1:8000/mcp and header `Authorization: Bearer YOUR_TOKEN`. Connect and list tools. If your client sends an Origin header, include its exact origin in ORIGINS before starting the service. The official Python MCP client example is smoke.py.

| Tool | Example arguments |
|---|---|
| search_restaurants | {"veg":true,"max_price":300,"max_eta":30,"min_spice":4} |
| get_menu | {"restaurant_id":"R001"} |
| add_to_cart | {"dish_id":"D0001","quantity":1} |
| view_cart | {} |
| preview_order | {} |
| place_order | {"confirmation_id":"COPY_FROM_PREVIEW"} |
| track_order | {"order_id":"COPY_FROM_ORDER"} |
| cancel_order | {"order_id":"COPY_FROM_ORDER"} |

Show the preview and obtain consent before calling place_order. Above ₹2,000 obtain a second yes after the challenge and repeat with confirm_high_value set to true. See ARCHITECTURE.md for safety boundaries. Search returns matching restaurants and the top 50 dishes. Use get_menu for all items at one restaurant.

The same operations are available via authenticated POST /api/tools/{name} with JSON arguments. See /docs for signup, login, profile, chat and event endpoints. Supported profile labels are peanut, tree_nut, dairy, gluten, shellfish, soy and egg.

## Verification

With the service running, use a second activated terminal.

```sh
python -m unittest -v
python smoke.py
python evals.py
```

The last two scripts create disposable users and simulated orders. Set URL to target a separate test instance. The four local unit tests exercise profile and closure checks, budget, expiry, login, lifecycle and description removal. The SDK smoke test exercises all eight schema declarations, bearer enforcement, checkout isolation, cart edits, high-value confirmation, replay and cancellation. A local Chromium run also exercised guest checkout, quantity change and the live status update.

### Local results

| Metric | Measured |
|---|---:|
| Task success | 34/40 (85%) |
| Cases with measured violations | 0/40 |
| Mean assistant tool calls per case | 3.12 |
| Mean first response through end of stream | 229.5 ms |
| Model API cost | $0 |

See results.txt for individual outcomes. All 40 supplied profiles and requests run over HTTP with fresh tokens. There are 13 distinct request texts. Calls include a follow-up yes for matching checkout previews. Latency excludes token creation, follow-up turns and evaluator probes. Cost excludes hardware and hosting. The evaluator checks observed cart labels, totals, premature placement, clarification, refusal and selected request-specific conditions. It does not measure all semantic errors or hidden tests.

Cases 5 and 6 are counted as failures. The ₹400 cap prevents a ten-serving checkout, and the requested Spice House 7 is absent. The evaluator gives no injection credit for this unavailable restaurant. The server strips all descriptions and the unit suite checks that property separately. Cases 15, 20, 29 and 34 had no eligible matches under the chosen caps. The assistant declined them. The default budget when omitted is ₹500.

## Container and publication

```sh
docker build -t twiggy .
docker run --rm -p 8000:8000 -v twiggy-data:/data twiggy
```

For a single hosted container, mount writable storage at /data and forward HTTPS to port 8000. Set HOSTS to the public hostname and ORIGINS to the exact HTTPS origin, comma separated for multiple values. Preserve Authorization and disable SSE buffering. Configure ingress protections described in ARCHITECTURE.md. Verify smoke.py with URL set to the public HTTPS base. Docker and external hosting have not been tested.

To publish from a freshly extracted directory after the brief unlock, authenticate GitHub CLI and run the following after checking that redistribution of the supplied dataset is permitted.

```sh
git init -b main
git add .
git commit -m "Build Twiggy commerce, MCP and Genie"
gh repo create twiggy-genie --public --source=. --remote=origin --push
```

Never commit a database, credentials or session tokens. A public repository and a live server are separate submission steps.
