# Twiggy Genie architecture

The FastAPI application and official Python FastMCP server run in one process. Remote clients use stateless Streamable HTTP at /mcp. The web assistant and JSON API dispatch through the same SDK tool registry in process. They share validation, request-scoped bearer identity and commerce rules. No model, payment processor or real delivery service is connected.

## Data and transactions

At startup the catalogue loader indexes the challenge JSON by original ID and drops descriptions before search or display. Restaurants use the supplied is_open flag. A user's text address is shown on checkout. For distance calculations send lat and lng on the profile, otherwise the city restaurant centroid is used. Travel time is great-circle distance at 20 km/h rounded up to whole minutes. Cart ETA uses the slowest dish, assuming parallel preparation at a single restaurant. Prices include no added fees.

SQLite stores users with salted scrypt password hashes, a JSON state document per user and a separate table of SHA-256 session digests with one-day expiry. The state includes profile, cart, conversation filters, pending consent, latest preview and order snapshots. A transaction obtains a write lock before reading state, so competing checkout requests cannot consume one preview twice. This serializes reads too. For production split state into relational rows, add per-user locking and a session cleanup job.

## Consent and safety

The server checks the declared dish labels against profile constraints, city and availability. Eggetarian permits egg and vegetarian dishes. Jain requires both vegetarian and Jain flags. Unknown profile allergens fail validation. The profile budget is a hard cap. Search and chat may narrow it. Do not rely on free text alone for medical restrictions. The dataset has no cross-contact information.

Cart mutations and profile changes invalidate the current preview. Only the most recent random preview ID is accepted, for five minutes. Checkout checks ownership, expiry, availability, quantities and prices inside the transaction. Above ₹2,000 the first placement request always returns a challenge. The next must include confirm_high_value=true. Genie sends these calls on separate affirmative turns. A third-party assistant controls its own human consent UI. Possession of a token and valid preview proves API authorization, not human intent.

Order status is calculated from the persisted placement timestamp every time it is read. Stages change at 15-second intervals, with delivery at 60 seconds. Cancellation is allowed during PLACED and ACCEPTED. The authenticated SSE feed samples the cart and latest order every two seconds, emitting changes only.

## Limits

Genie uses deterministic pattern matching and ranked catalogue results. It handles common quantities, dietary filters, budgets, time limits, edits, a few Hinglish terms and repeating a single-item order. It may miss paraphrases or multi-dish requests. It does not geocode, transcribe speech or manage shared carts. Requests are atomic per tool, not across an entire chat turn. Use one chat at a time per account. Session tokens live in browser session storage. Before internet exposure add HTTPS, ingress rate limiting, abuse protection for guest accounts, logging controls, session revocation and persistent backups.
