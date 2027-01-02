---
api-v3: minor
---

- Map tiles' `lines` are `oriented` where one-sided symbols such as thrust teeth belong on the right of the direction the line was digitized in. It is false where the map is inconsistent, and left out where its direction is unknown and from tiles built from `carto`
