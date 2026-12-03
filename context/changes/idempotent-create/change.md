---
change_id: idempotent-create
title: Make a retried instance create succeed instead of returning 409
status: impl_reviewed
created: 2026-12-03
updated: 2026-12-03
archived_at: null
---

## Notes

Retry POST /instances po timeoucie dostaje 409, chociaż instancja powstała z pierwszego żądania. Pomysł: dodać nagłówek Idempotency-Key.
