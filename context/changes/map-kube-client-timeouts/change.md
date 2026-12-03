---
change_id: map-kube-client-timeouts
title: Map Kubernetes client timeouts to a clear upstream error instead of a generic 500
status: new
created: 2026-12-03
updated: 2026-12-03
archived_at: null
---

## Notes

Found in the idempotent-create frame and implementation review (F5b). The Kubernetes Python client wraps only SSLError into ApiException; read timeouts and connection errors are urllib3 exceptions and reach the catch-all handler as 500 internal_error (app/errors.py), even when the cluster may have applied the change. Also consider an overall deadline across the two sequential calls on create.
