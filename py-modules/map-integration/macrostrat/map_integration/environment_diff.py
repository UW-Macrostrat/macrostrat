"""Match map sources between two Macrostrat databases.

Slugs and source ids drift between environments, so maps are paired by slug first
and then by footprint overlap and metadata similarity.
"""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import Enum

import numpy as np
import shapely
from scipy.optimize import linear_sum_assignment

from macrostrat.database import Database

# Not ST_SimplifyPreserveTopology: it keeps every sliver and ran 12+ min on dev.
MAPS_SQL = """
SELECT
  s.source_id,
  s.slug,
  s.name,
  s.ref_title,
  s.authors,
  s.ref_year,
  s.scale,
  s.url,
  s.isbn_doi,
  s.status_code,
  s.is_finalized,
  s.features,
  ip.state::text AS state,
  ST_AsBinary(
    COALESCE(
      -- Small maps would lose most of their parts at a fixed tolerance.
      ST_Simplify(g.geom, LEAST(
        CAST(:tolerance AS float),
        GREATEST(ST_XMax(g.geom) - ST_XMin(g.geom), ST_YMax(g.geom) - ST_YMin(g.geom)) / 100
      )),
      ST_ConvexHull(g.geom)
    )
  ) AS footprint
FROM maps.sources s
LEFT JOIN maps_metadata.ingest_process ip USING (source_id)
CROSS JOIN LATERAL (
  SELECT ST_Force2D(
    CASE
      WHEN s.rgeom IS NOT NULL THEN ST_SetSRID(s.rgeom, 4326)
      WHEN ST_SRID(s.web_geom) <> 0 THEN ST_Transform(s.web_geom, 4326)
    END
  ) AS geom
) g
"""

COMPARED_FIELDS = (
    "name",
    "ref_title",
    "authors",
    "ref_year",
    "scale",
    "url",
    "isbn_doi",
    "status_code",
    "is_finalized",
    "features",
)

MAX_VERTICES = 500
NO_FOOTPRINT_DISCOUNT = 0.8
IDENTIFYING = ("footprint", "name", "ref_title")

WEIGHTS = {
    "footprint": 0.4,
    "name": 0.2,
    "ref_title": 0.15,
    "features": 0.1,
    "authors": 0.05,
    "ref_year": 0.05,
    "scale": 0.05,
}


@dataclass
class MapRecord:
    source_id: int
    slug: str
    name: str | None = None
    ref_title: str | None = None
    authors: str | None = None
    ref_year: str | None = None
    scale: str | None = None
    url: str | None = None
    isbn_doi: str | None = None
    status_code: str | None = None
    is_finalized: bool | None = None
    features: int | None = None
    state: str | None = None
    footprint: shapely.Geometry | None = None


class MatchKind(str, Enum):
    same = "same"
    changed = "changed"
    conflict = "conflict"
    renamed = "renamed"
    possible = "possible"
    only_a = "only_a"
    only_b = "only_b"


@dataclass
class Match:
    kind: MatchKind
    a: MapRecord | None
    b: MapRecord | None
    score: float | None = None
    components: dict[str, float] = field(default_factory=dict)
    differences: list[str] = field(default_factory=list)


def load_maps(db: Database, tolerance: float = 0.01) -> list[MapRecord]:
    rows = db.run_query(MAPS_SQL, dict(tolerance=tolerance)).mappings().all()
    maps = []
    for row in rows:
        row = dict(row)
        row["footprint"] = _footprint(row["footprint"])
        maps.append(MapRecord(**row))
    return maps


def _footprint(wkb) -> shapely.Geometry | None:
    if wkb is None:
        return None
    geom = shapely.make_valid(shapely.from_wkb(bytes(wkb)))
    if geom.is_empty or geom.area == 0:
        return None
    if shapely.get_num_coordinates(geom) > MAX_VERTICES:
        # Global compilations overlap everything; keep their intersections cheap.
        parts = shapely.get_parts(shapely.get_parts(geom))
        parts = parts[shapely.get_type_id(parts) == 3]
        areas = shapely.area(parts)
        geom = shapely.multipolygons(parts[areas >= areas.sum() / 1000])
        x0, y0, x1, y1 = geom.bounds
        geom = shapely.make_valid(geom.simplify(max(x1 - x0, y1 - y0) / 300))
    shapely.prepare(geom)
    return geom


def _normalize(value) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()


def text_similarity(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    a, b = _normalize(a), _normalize(b)
    if not a or not b:
        return None
    ta, tb = set(a.split()), set(b.split())
    jaccard = len(ta & tb) / len(ta | tb)
    return max(SequenceMatcher(None, a, b).ratio(), jaccard)


def footprint_iou(a: shapely.Geometry | None, b: shapely.Geometry | None):
    if a is None or b is None:
        return None
    inter = a.intersection(b).area
    union = a.area + b.area - inter
    return inter / union if union > 0 else None


def footprint_containment(a: shapely.Geometry | None, b: shapely.Geometry | None):
    """Overlap as a share of the smaller footprint, forgiving outlines of unequal detail."""
    if a is None or b is None:
        return None
    smaller = min(a.area, b.area)
    return a.intersection(b).area / smaller if smaller > 0 else None


def compare(a: MapRecord, b: MapRecord) -> dict[str, float]:
    """Per-signal similarity in [0, 1]; signals missing on either side are left out."""
    components = {}
    iou = footprint_iou(a.footprint, b.footprint)
    if iou is not None:
        components["footprint"] = iou
    for key in ("name", "ref_title", "authors"):
        sim = text_similarity(getattr(a, key), getattr(b, key))
        if sim is not None:
            components[key] = sim
    for key in ("ref_year", "scale"):
        va, vb = getattr(a, key), getattr(b, key)
        if va and vb:
            components[key] = float(_normalize(va) == _normalize(vb))
    if a.features and b.features:
        components["features"] = min(a.features, b.features) / max(
            a.features, b.features
        )
    return components


def score(components: dict[str, float], discount: bool = True) -> float:
    total = sum(WEIGHTS[k] for k in components)
    if total == 0:
        return 0.0
    value = sum(WEIGHTS[k] * v for k, v in components.items()) / total
    # Missing footprint evidence lowers confidence, so footprint pairs win ties.
    if discount and "footprint" not in components:
        value *= NO_FOOTPRINT_DISCOUNT
    return value


def differences(a: MapRecord, b: MapRecord, components: dict[str, float]):
    fields = [
        key
        for key in COMPARED_FIELDS
        if _comparable(getattr(a, key)) != _comparable(getattr(b, key))
    ]
    if components.get("footprint", 1) < 0.95:
        fields.append("footprint")
    return fields


def _comparable(value):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return _normalize(value)
    return value


def diff_maps(
    a_maps: list[MapRecord],
    b_maps: list[MapRecord],
    *,
    renamed_threshold: float = 0.7,
    possible_threshold: float = 0.45,
    conflict_iou: float = 0.25,
) -> list[Match]:
    """Pair maps by slug, then pair the rest one-to-one by best similarity."""
    by_slug_b = {m.slug: m for m in b_maps}
    matches = []
    unmatched_a = []
    for a in a_maps:
        b = by_slug_b.pop(a.slug, None)
        if b is None:
            unmatched_a.append(a)
            continue
        components = compare(a, b)
        s = score(components, discount=False)
        diffs = differences(a, b, components)
        kind = MatchKind.same
        if diffs:
            kind = MatchKind.changed
        # A conflict needs evidence against the pair, not merely missing signals.
        contained = footprint_containment(a.footprint, b.footprint)
        if components and (
            s < possible_threshold
            or (contained is not None and contained < conflict_iou)
        ):
            kind = MatchKind.conflict
        matches.append(Match(kind, a, b, s, components, diffs))

    unmatched_b = list(by_slug_b.values())
    paired_a, paired_b = set(), set()
    for i, j, s, components in _assign(unmatched_a, unmatched_b, possible_threshold):
        a, b = unmatched_a[i], unmatched_b[j]
        # Without overlapping footprints, metadata alone can only suggest a match.
        kind = MatchKind.possible
        overlap = components.get("footprint", 0)
        if (overlap >= 0.5 and s >= renamed_threshold) or (overlap >= 0.8 and s >= 0.6):
            kind = MatchKind.renamed
        diffs = differences(a, b, components)
        matches.append(Match(kind, a, b, s, components, diffs))
        paired_a.add(i)
        paired_b.add(j)

    for i, a in enumerate(unmatched_a):
        if i not in paired_a:
            matches.append(Match(MatchKind.only_a, a, None))
    for j, b in enumerate(unmatched_b):
        if j not in paired_b:
            matches.append(Match(MatchKind.only_b, None, b))

    order = list(MatchKind)
    matches.sort(key=lambda m: (order.index(m.kind), (m.a or m.b).slug))
    return matches


def _candidates(a_maps: list[MapRecord], b_maps: list[MapRecord]):
    """Pairs worth scoring: overlapping footprints, or any pair lacking one.

    Two footprints that do not touch are taken as proof of different maps.
    """
    a_geoms = np.array([m.footprint for m in a_maps], dtype=object)
    b_geoms = np.array([m.footprint for m in b_maps], dtype=object)
    pairs = set()
    if len(a_maps) and len(b_maps):
        tree = shapely.STRtree(b_geoms)
        ia, ib = tree.query(a_geoms, predicate="intersects")
        pairs.update(zip(ia.tolist(), ib.tolist()))
    no_a = [i for i, m in enumerate(a_maps) if m.footprint is None]
    no_b = [j for j, m in enumerate(b_maps) if m.footprint is None]
    pairs.update((i, j) for i in no_a for j in range(len(b_maps)))
    pairs.update((i, j) for i in range(len(a_maps)) for j in no_b)
    return pairs


def _assign(a_maps, b_maps, threshold):
    scored = {}
    for i, j in _candidates(a_maps, b_maps):
        components = compare(a_maps[i], b_maps[j])
        if not any(k in components for k in IDENTIFYING):
            continue
        # Shared scale and year say little without a footprint; the name must agree.
        if "footprint" not in components:
            if max(components.get("name", 0), components.get("ref_title", 0)) < 0.6:
                continue
        s = score(components)
        if s >= threshold:
            scored[(i, j)] = (s, components)
    if not scored:
        return []
    cost = np.ones((len(a_maps), len(b_maps)))
    for (i, j), (s, _) in scored.items():
        cost[i, j] = 1 - s
    rows, cols = linear_sum_assignment(cost)
    result = []
    for i, j in zip(rows.tolist(), cols.tolist()):
        if (i, j) in scored:
            s, components = scored[(i, j)]
            result.append((i, j, s, components))
    return result


def match_to_dict(match: Match) -> dict:
    row = {"kind": match.kind.value}
    for side, record in (("a", match.a), ("b", match.b)):
        row[f"source_id_{side}"] = record.source_id if record else None
        row[f"slug_{side}"] = record.slug if record else None
        row[f"name_{side}"] = record.name if record else None
        row[f"state_{side}"] = record.state if record else None
    row["score"] = None if match.score is None else round(match.score, 3)
    for key in WEIGHTS:
        value = match.components.get(key)
        row[f"sim_{key}"] = None if value is None else round(value, 3)
    row["differences"] = ",".join(match.differences)
    return row
