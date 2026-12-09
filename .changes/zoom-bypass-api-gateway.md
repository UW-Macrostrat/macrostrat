---
api-gateway: patch
---

- Fix: tiles at zoom 20–24 were cached; every zoom above 14 now bypasses the cache, judged by the zoom segment alone
