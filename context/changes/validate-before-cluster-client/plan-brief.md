# Validate Before Building the Cluster Client - Plan Brief

> Full plan: `context/changes/validate-before-cluster-client/plan.md`

## What & Why

Without a Kubernetes configuration, an invalid request body returns `500` instead of `422`, and a valid request returns a generic `500` that looks like a bug. CI (no cluster) fails one test because of it.

## Starting Point

The route dependency builds `MariaDBClient()`, whose constructor loads the cluster configuration before FastAPI reports validation errors; the failure falls into the catch-all `500` handler.

## Desired End State

Invalid input is always `422`. A missing or broken cluster configuration is a structured `503 cluster_unavailable`. Auth still answers first with `401`. The suite is green without a cluster.

## Key Decisions Made

| Decision | Choice | Why (1 sentence) |
| --- | --- | --- |
| Ordering fix | Lazy `MariaDBClient` (config and API handles on first use) | Fixes every route at once with no route or test-override changes. |
| Missing config on a valid request | `503 cluster_unavailable`, cause logged only | An unavailable dependency, not a bug; nothing leaks. |
| Proof | Tests force the config failure on any machine | Deterministic in CI and on machines that do have a cluster. |

## Scope

**In scope:** lazy client, `ConfigException` handler and code, tests, README line.

**Out of scope:** timeouts and connection errors (`map-kube-client-timeouts`), client caching.

## Phases at a Glance

| Phase | What it delivers | Key risk |
| --- | --- | --- |
| 1. Lazy client + 503 mapping | 422/503/401 behaviour, tests, docs | API handles built before config load would use a stale configuration |

**Prerequisites:** none. **Estimated effort:** under one session.

## Success Criteria (Summary)

- `make test` green without a cluster.
- Invalid body: 422; valid request without config: 503 `cluster_unavailable`; no token: 401.
