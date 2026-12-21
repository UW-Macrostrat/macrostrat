---
api-v2: minor
---

- `/columns?response=long` returns columns without units, with an empty unit summary (`t_units: 0`), unless a unit filter is given (#441)
- `/defs/plates?plate_id=` no longer fails with a syntax error (#455)
- An unknown value for an enum filter (`econ_type`, `environ_type`, `att_type`, `measurement_class`, `lith_class`, `col_type`, …) returns an empty result rather than a database error (#456, #457)
- `/defs/measurements` and other `/defs` routes no longer crash the process after a database error (#457)
- `/measurements` returns `lat`, `lng` and `unit_rel_pos` as numbers, not strings, in every format, so GeoJSON coordinates are valid (#458). Postgres `numeric` columns arrive as strings from node-pg, and are now cast to `float` in SQL as elsewhere in the API
- An invalid parameter value (e.g. `int_id=Permian`, `col_id=abc`) returns HTTP 400 naming the value that was sent; error messages are strings rather than serialized database errors (#459)
- An unknown `interval_name` or `strat_name` on `/columns` and `/units` returns an empty result rather than HTTP 500 (#459)
- `/units` with no recognised parameter returns HTTP 400 rather than 500
- `/columns` and `/units` warn about unknown parameters in `success.warnings` and an `X-Macrostrat-Warning` header (#460)
- `/columns` filters on `lith_group`, which it previously ignored, and documents `col_group_id`, `status`, `shape` and `sample`
- Every geographic response rounds coordinates to 5 decimal places (about 1 m) through one helper, in TopoJSON as well as GeoJSON. Routes previously used 3, 4, 5, 6 or no rounding: `/columns` and `/units` gain a decimal, `/mobile/point_details` column polygons gain two, and `places`, `defs/drilling_sites`, `defs/columns` and `geologic_units/map/points` lose one
- A feature without a location (e.g. a measurement with no lat/lng) has a `null` geometry rather than an invalid point
- `geologic_units/map/legend` geographic formats no longer fail on a missing import
