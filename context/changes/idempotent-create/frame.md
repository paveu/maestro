# Frame Brief: Retried instance create returns 409

> Framing step before /core-plan. This document captures what is *actually*
> at issue, separated from what was initially assumed.

## Reported Observation

Retry POST /instances po timeoucie dostaje 409, chociaż instancja powstała z pierwszego żądania.

## Initial Framing (preserved)

- **User's stated cause or approach**: the server cannot tell a retry from a genuine name conflict.
- **User's proposed direction**: add an `Idempotency-Key` request header.
- **Pre-dispatch narrowing**: the panel treats the 409 as a failure; only the same client (the panel) retries its own request; the first attempt ends with no response at all on the panel side (client-side timeout), not with a 5xx.

## Dimension Map

1. **Create contract** - any existing `(tenant, name)` is a 409, with no check whether the existing instance is what this request asked for.
2. **Request identity** - the server lacks a way to recognise "the same request" without a client token.  <- initial framing
3. **First-attempt signalling** - the API itself turns a slow/partial create into a failure the caller must retry.
4. **Client handling** - the panel could follow a 409 with a GET and decide itself.

## Hypothesis Investigation

| Hypothesis | Evidence | Verdict |
| --- | --- | --- |
| 1. Create is not retry-safe | `create_instance` does a bare create (`app/instances.py:218-232`); the API-server 409 passes through unchanged (`app/errors.py:70`, `map_operator_status`); tests lock it in (`tests/test_instances.py:239-246`, `tests/test_instances_api.py:235-253`). Contrast: `ensure_namespace` already treats its own 409 as success (`app/k8s.py:96-100`). | STRONG |
| 2. Missing request identity (Idempotency-Key) | The instance name is chosen by the caller and becomes `metadata.name` (`app/instances.py:153`), so `(tenant_id, name)` already identifies the request's target. A separate key is only needed to tell two *different* callers apart, and the user confirmed only one caller retries. A key would also need storage, while the project deliberately has none (PRD: CRs are the source of truth). | WEAK |
| 3. API manufactures the failure | (a) Each k8s call has its own 10 s timeout (`app/config.py:29`), create makes two sequential calls with no overall cap, so the request can outlast a client timeout (partial; caller timeout unknown). (b) A k8s read timeout raises a urllib3 error, not `ApiException` (verified: the client only wraps `SSLError`), so it reaches the catch-all and returns 500 even though the CR may exist (`app/errors.py:124-137`). The user reports no response rather than a 5xx, so (b) is real but not this observation. | PARTIAL |
| 4. Client should resolve it | Possible (GET exists), but pushes the API's guarantee onto the caller; the PRD positions the API as the stable boundary. | WEAK |

## Narrowing Signals

- Only the same client retries: removes the need to distinguish callers, which is the main reason for an `Idempotency-Key`.
- First attempt ends in silence on the client side: the retry is a normal consequence of a slow create; the defect is how the retry is answered.
- Independent search (no hypothesis given) landed on dimensions 1 and 3 without suggesting a missing key.

## Cross-System Convention

`Idempotency-Key` (Stripe-style) exists for creates where the *server* assigns the id, so a retry cannot be matched to the first attempt. When the client chooses the id, the convention is create-or-return-existing (Kubernetes `apply`, PUT-to-known-URL): the natural key already makes the operation idempotent. This project is in the second case.

## Reframed (or Confirmed) Problem Statement

> **The actual problem to plan around is**: a create retried for an instance that already exists exactly as requested is answered as a conflict instead of a success.

The `(tenant_id, name)` pair is already a natural idempotency key, so the fix is to define what "the same request" means against the live CR (spec and tenant match) and answer it as success, keeping 409 for a genuinely different request on a taken name. An `Idempotency-Key` header is not required for the single trusted caller. The adjacent finding (k8s timeout reported as a generic 500, unbounded create latency) makes the retry more likely and is worth handling, but is a separate concern.

## Confidence

**HIGH** - strong code evidence, matches convention, decisive narrowing answers (single caller; silence, not 5xx). Not reproduced against a live cluster (none on this machine).

## What Changes for /core-plan

Plan retry-safe create semantics on the existing natural key (match on the live CR, success on match, 409 on mismatch, no new storage), not an `Idempotency-Key` header. Decide in planning whether to include mapping k8s timeouts to a clear upstream error (504/502) instead of 500.

## References

- Source files: `app/instances.py:153`, `app/instances.py:218-232`, `app/k8s.py:96-111`, `app/errors.py:70`, `app/errors.py:124-137`, `app/config.py:29`
- Tests locking current 409: `tests/test_instances.py:239-246`, `tests/test_instances_api.py:235-253`
- Related research: none
