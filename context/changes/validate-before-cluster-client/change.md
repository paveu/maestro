---
change_id: validate-before-cluster-client
title: Return 422 for an invalid body even when the cluster client cannot be built
status: implementing
created: 2026-12-03
updated: 2026-12-03
archived_at: null
---

## Notes

Found in the idempotent-create implementation review (F5a). Without a kubeconfig, the get_client dependency fails before FastAPI reports body validation errors, so an invalid POST /instances body returns 500 instead of 422. test_validation_error_is_reshaped_without_leaking_internals fails on machines without a cluster (also on the base commit).
