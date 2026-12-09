---
api-v3: minor
---

- `APP_PROFILE` names the profiles a process answers (`api`, `tiles`, `raster`); other profiles' paths get 421, and only the active profiles' resources start. Unset answers all
- `/health` checks the asyncpg pool, which every profile opens
