# Comparing maps across environments

Maps are ingested in several environments, and the same map rarely has the same
`source_id` in two of them; its slug can differ too. `macrostrat maps sources diff`
lists the maps that one environment has and another lacks. It pairs maps by slug
first, then by footprint overlap and metadata, so a renamed map is reported as
renamed rather than missing from both sides. It only reads from both environments.

```sh
# The active environment against development
macrostrat maps sources diff development

# Any pair, choosing the first with --env as for every command
macrostrat --env staging maps sources diff production

# Every pairing and its scores, for review or scripting
macrostrat maps sources diff development --output diff.csv
```

The first environment is the active one, selected with `--env` or `macrostrat env`
(see [Environment configuration and write safety](Environment%20configuration%20and%20write%20safety.md)).
Each environment is read with its reader login and passes its own read gate.

## What the report means

| Category | Meaning |
| --- | --- |
| Same slug, same map | Present in both, with matching metadata and footprint |
| Same slug, metadata or footprint differs | Present in both; `--output` lists the fields that differ |
| Same slug, different map | The slug is shared but the footprints barely overlap or the metadata disagrees. Check these first |
| Renamed | Different slugs, matched by overlapping footprints and similar metadata |
| Possible match | A weaker pairing, usually between maps without footprints. Confirm by hand |
| Only in one environment | No counterpart found |

Each map is paired at most once. Two maps whose footprints do not touch are never
paired, whatever their metadata says.

## How maps are matched

A pair is scored from these signals, weighted in this order: footprint overlap
(intersection over union), name, reference title, feature count, authors, year
and scale. A signal missing on either side is left out rather than counted against the
pair. A pair with no footprints to compare scores lower and needs a similar name or
title, so a shared scale and year alone never pair two maps.

Footprints come from `maps.sources.rgeom`, or `web_geom` when `rgeom` is empty.
They are simplified in the database before transfer (`--tolerance`, in degrees,
reduced for small maps), so a comparison of two full environments takes seconds
and transfers a few megabytes. A map with neither name nor footprint cannot be
matched and is always listed as present on one side only.

## Options

| Option | Default | Effect |
| --- | --- | --- |
| `--output`, `-o` | none | Write every pairing to a `.csv` or `.json` file, with each signal's score |
| `--limit` | 50 | Rows shown per table; `0` prints only the counts |
| `--tolerance` | 0.01 | Largest footprint simplification, in degrees |

To copy missing maps from one environment to another, export them as
[map packages](Map%20packages.md).
