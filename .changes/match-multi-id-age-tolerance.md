---
api-v3: minor
---

- `/dev/match/strat-names`: `strat_name_id` and `concept_id` accept multiple values, comma-separated or repeated (and as a list in the batch body); an unknown ID is a 422 naming it instead of a 500
- `/dev/match/strat-names`: `age_tolerance` is always accepted, widening whichever age bounds are given and ignored when there are none, rather than a 422 without a full age window
