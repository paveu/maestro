# Validate Before Building the Cluster Client Implementation Plan

## Overview

An invalid request body must always produce a structured `422`, and a missing or broken cluster configuration must produce an honest, structured `503 cluster_unavailable` instead of a generic `500`. Today both collapse into `500` whenever the Kubernetes configuration cannot be loaded.

## Current State Analysis

- `get_client` (`app/routes/instances.py:43-50`) is a FastAPI dependency that returns `MariaDBClient()`.
- `MariaDBClient.__init__` (`app/k8s.py:70-79`) calls `load_cluster_config()` immediately and builds `CustomObjectsApi` / `CoreV1Api`.
- FastAPI resolves dependencies together with body validation, so a `ConfigException` from the constructor escapes before the validation error is reported. The catch-all `handle_unexpected_error` (`app/errors.py:168`) turns it into `500 internal_error`.
- Effect: `tests/test_errors.py::test_validation_error_is_reshaped_without_leaking_internals` fails on any machine without a kubeconfig (including CI), and a valid request without cluster config looks like a bug in the API.
- Client unit tests (`tests/test_instances.py:624-651`) stub `load_cluster_config` and the two API classes with `monkeypatch` before building the client; the stubs stay active for the whole test, so lazy construction keeps them working.

## Desired End State

- Invalid body or query on any instance route: `422 validation_error`, with or without cluster configuration.
- Valid request, configuration missing or broken: `503 cluster_unavailable`, generic message, real cause logged server-side only.
- Missing token: still `401` first, nothing touched.
- `make test` is green on a machine without a cluster, and the behaviour is proven by tests that force the configuration failure on any machine.

### Key Discoveries:

- `_STATUS_TO_CODE` (`app/errors.py:51-60`) is the single place that names error codes; 503 is not yet in it.
- `register_exception_handlers` (`app/errors.py:183-200`) wires one handler per exception family; a `ConfigException` handler fits that pattern.
- `/healthz` uses its own `cluster_reachable()` probe and is unaffected.

## What We're NOT Doing

- No mapping of connection errors or timeouts (urllib3) to 503/504: that is the separate `map-kube-client-timeouts` change.
- No caching or sharing of a client across requests.
- No change to how configuration is located (in-cluster first, then kubeconfig).

## Implementation Approach

Make `MariaDBClient` lazy: construction only records settings; the configuration is loaded and the API handles are created on first use, then reused for the rest of that client's life. Because the dependency can no longer fail, FastAPI reports validation errors first. A dedicated `ConfigException` handler maps the failure on first use to a structured 503.

## Critical Implementation Details

**State sequencing**: the Kubernetes API handles must be created *after* the configuration is loaded, because each handle captures the client configuration that is current when it is built. Create both handles inside the same lazy step, right after `load_cluster_config()`.

## Phase 1: Lazy client and cluster_unavailable mapping

### Overview

Defer configuration loading to first use, map configuration failures to 503, prove both with deterministic tests, document the code.

### Changes Required:

#### 1. Lazy client

**File**: `app/k8s.py`

**Intent**: Building a `MariaDBClient` must never touch the cluster configuration; the first call that needs the cluster loads it once.

**Contract**: `MariaDBClient()` does no I/O. A private accessor (used by every primitive) loads the configuration and creates `CustomObjectsApi` and `CoreV1Api` on first call and caches them on the instance. A failed load raises `ConfigException` and caches nothing, so a later call retries. Public method signatures unchanged.

#### 2. Error mapping

**File**: `app/errors.py`

**Intent**: A cluster configuration failure is reported as an unavailable dependency, not a bug, without leaking the loader's message.

**Contract**: `_STATUS_TO_CODE[503] = "cluster_unavailable"`; new `handle_cluster_config_error(request, exc: ConfigException)` logs the exception and returns `error_response(503, "cluster_unavailable", "The Kubernetes cluster is not configured or not reachable.")`; registered in `register_exception_handlers`. Module docstring updated (five handlers).

#### 3. Tests

**Files**: `tests/test_errors.py`, `tests/test_instances.py`

**Intent**: Prove the behaviour on any machine, cluster or not.

**Contract**: a fixture that forces the configuration loader to raise `ConfigException` (monkeypatch `app.k8s.load_cluster_config`) with no `get_client` override. Tests: invalid body -> 422 and the loader was never called; valid `GET /instances/acme/db1` -> 503 `cluster_unavailable` with no loader text in the body; no token -> 401 and loader never called. Unit test: constructing `MariaDBClient` does not call the loader; first primitive call does, once, and reuses the handles on the second call. One test exercising the real loader with `MARIADB_API_KUBECONFIG` pointing to a missing file (and no in-cluster env) to confirm it raises `ConfigException`.

#### 4. README

**File**: `README.md`

**Intent**: Document the new error code next to the existing guarantee.

**Contract**: "Errors mapped, never leaked" bullet mentions `503 cluster_unavailable` when the cluster is not configured or reachable.

### Success Criteria:

#### Automated Verification:

- All tests pass on a machine without a cluster: `make test` (no failures; live tests skip)
- Linting passes: `make lint`
- The forced-config-failure tests cover 422 (invalid body), 503 (valid request) and 401 (no token) without a `get_client` override

#### Manual Verification:

- With no kubeconfig: `uv run uvicorn app.main:app` then `curl` an invalid POST body -> 422, a valid GET -> 503 `cluster_unavailable`
- With a cluster: the normal create/get flow still works (`make start`, README curl flow)

**Implementation Note**: After completing this phase and all automated verification passes, pause here for manual confirmation from the human before proceeding.

---

## Testing Strategy

### Unit Tests:

- Lazy construction: no loader call on construction, one on first use, handles reused.
- Real loader with a missing kubeconfig raises `ConfigException`.

### Integration Tests:

- API with forced configuration failure: 422 / 503 / 401 paths.

### Manual Testing Steps:

1. Without a cluster: run the API locally, send an invalid body (422) and a valid read (503).
2. With a cluster: README core flow still works.

## Performance Considerations

None: configuration is still loaded once per request-scoped client, only later.

## Migration Notes

New error code `cluster_unavailable` (503) for callers; previously the same situation was `500 internal_error`.

## References

- Origin: `context/changes/idempotent-create/reviews/impl-review.md` (F5a)
- Related follow-up: `context/changes/map-kube-client-timeouts/`

## Progress

> Convention: `- [ ]` pending, `- [x]` done. Append ` — <commit sha>` when a step lands. Do not rename step titles. See `references/progress-format.md`.

### Phase 1: Lazy client and cluster_unavailable mapping

#### Automated

- [x] 1.1 All tests pass on a machine without a cluster: `make test` (no failures; live tests skip) — 4883925
- [x] 1.2 Linting passes: `make lint` — 4883925
- [x] 1.3 The forced-config-failure tests cover 422 (invalid body), 503 (valid request) and 401 (no token) without a `get_client` override — 4883925

#### Manual

- [x] 1.4 With no kubeconfig: `uv run uvicorn app.main:app` then `curl` an invalid POST body -> 422, a valid GET -> 503 `cluster_unavailable` — 4883925
- [ ] 1.5 With a cluster: the normal create/get flow still works (`make start`, README curl flow)
