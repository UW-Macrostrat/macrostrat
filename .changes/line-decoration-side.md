---
api-v3: minor
---

- Map tiles' `lines` have a `side` (`left` or `right`): where one-sided symbols such as thrust teeth go, relative to the direction the line was digitized in. It is left out where the map's direction is unknown or inconsistent. Replaces `oriented`. Needs `maps.sources.line_direction`
