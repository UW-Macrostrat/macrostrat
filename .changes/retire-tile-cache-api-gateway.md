---
api-gateway: minor
---

- Removed `tiles.vcl` and `GATEWAY_VCL`: every environment caches tiles in the gateway's own Varnish
- `MACROSTRAT_TILESERVER_LEGACY_HOST` no longer defaults to `MACROSTRAT_TILESERVER_HOST`
