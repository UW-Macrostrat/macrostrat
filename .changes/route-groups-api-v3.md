---
api-v3: minor
---

- `API_V3_ROUTES` names the route groups a process answers (`api`, `tiles`, `raster`); other groups' paths get 421, and only the selected groups' resources start. Unset answers all
- `/health` checks the asyncpg pool, which every group opens
