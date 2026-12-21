import enum
from contextvars import ContextVar
from datetime import datetime
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, BeforeValidator, Field, ValidationError, model_validator

from macrostrat.match_utils import (
    DEFAULT_LOCATION_TOLERANCE_KM,
    MATCH_STRAT_NAMES_INFO,
    MatchResult,
    create_ignore_list,
    get_all_matched_units,
    get_columns_for_location,
    standardize_names,
    standardize_names_from_id,
)
from macrostrat.match_utils.strat_names import get_ignore_list

from ..database import DatabaseDep


class Interval(BaseModel):
    id: int
    interval_name: str
    age_bottom: float
    age_top: float


# Context variable to hold interval list
_intervals: ContextVar[list[Interval] | None] = ContextVar("intervals", default=None)


def setup_intervals(db):
    """Load intervals from the database and store them in the context variable."""
    # Get intervals from database
    val = _intervals.get()
    if val is not None:
        return  # Already initialized

    res = db.run_query(
        "SELECT id, interval_name, age_bottom, age_top FROM macrostrat.intervals"
    )
    interval_list = [Interval.model_validate(obj, from_attributes=True) for obj in res]
    _intervals.set(interval_list)


def setup_matcher(db):
    """Setup function to initialize matcher resources."""
    try:
        ignore = get_ignore_list()
        return
    except ValueError:
        lith_names = (
            db.run_query("SELECT lith name FROM macrostrat.liths").scalars().all()
        )
        create_ignore_list(lith_names)

    setup_intervals(db)


router = APIRouter(tags=["match"])


def _fold_case(value):
    """Lower-case incoming strings so enumerated parameters accept any casing."""
    return value.casefold() if isinstance(value, str) else value


def _split_ids(value):
    """Accept an ID list as an int, a comma-separated string, or a list of either.

    Repeated query parameters (?strat_name_id=1&strat_name_id=2) arrive as a list,
    and comma-separated ones (?strat_name_id=1,2) as a single string.
    """
    if value is None:
        return None
    ids = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, str):
            ids.extend(part.strip() for part in item.split(",") if part.strip())
        else:
            ids.append(item)
    return ids or None


IDList = Annotated[list[int] | None, BeforeValidator(_split_ids)]


class UnknownIntervalError(ValueError):
    """Raised when an interval name or ID is not present in macrostrat.intervals.

    Surfaced as a 422 rather than the 500 that resolving None used to produce, so a
    typo in a bulk request reports the bad name instead of crashing.
    """


class AbsoluteAgeConstraint(BaseModel):
    b_age: float = Field(None, description="Early/lower age constraint in Ma")
    t_age: float = Field(None, description="Late/upper age constraint in Ma")


class MatchQueryFields(BaseModel):
    """All fields of a single match query, with no cross-field validation.

    Used directly as the element type of the batch POST body, where every field
    is optional because omitted fields inherit shared defaults from the query
    string. The validated form is MatchQuery, which adds the location and
    strat_name/strat_name_id checks once defaults have been merged in.
    """

    strat_name: str | None = Field(
        None,
        description="Text containing a stratigraphic name to match.",
        examples=[
            "Navajo Sandstone",
            "Halgaito Member",
            "Coconino",
            "Dakota Formation",
            "Matchless Amphibolite",
            "broke neck pluton; Escapement Bay Fm",
            "Morrison Fm",
            "Kayenta Formation; Davis Branch Mbr; Wingate Sandstone",
        ],
    )
    concept_name: str | None = Field(
        None,
        description="Text containing a concept name to match.",
        examples=[
            "Navajo",
            "Dakota",
            "Morrison",
            "Kayenta",
        ],
    )
    strat_name_id: IDList = Field(
        None,
        description="One or more Macrostrat stratigraphic name IDs to match "
        "directly, comma-separated or repeated.",
    )
    concept_id: IDList = Field(
        None,
        description="One or more Macrostrat concept IDs to match directly, "
        "comma-separated or repeated.",
    )
    identifier: str | int | None = Field(
        None, description="An optional identifier to associate with this query."
    )
    lat: float | None = None
    lng: float | None = None
    col_id: int | None = Field(
        None, description="Search within a specific Macrostrat column"
    )
    project_id: int | None = Field(
        None, description="Search within a specific Macrostrat project"
    )
    b_interval: int | str | None = Field(
        None, description="Early/lower interval name or ID"
    )
    t_interval: int | str | None = Field(
        None, description="Late/upper interval name or ID"
    )
    interval: int | str | None = Field(
        None, description="Interval name or ID to constrain matches"
    )
    b_age: float | None = Field(None, description="Early/lower age constraint in Ma")
    t_age: float | None = Field(None, description="Late/upper age constraint in Ma")
    age_tolerance: float = Field(
        0.0,
        ge=0,
        description=(
            "Allowable gap, in millions of years, between the query age window and a "
            "unit's age range. A unit falling short of overlapping the window by no "
            "more than this amount is still matched, and reported with "
            "age_basis='adjacent interval'. Widens whichever age bounds are given "
            "(via interval, b_age/b_interval or t_age/t_interval), and is ignored if "
            "there are none. Does not affect `priority`."
        ),
    )
    location_tolerance: float = Field(
        DEFAULT_LOCATION_TOLERANCE_KM,
        ge=0,
        description=(
            "How far, in kilometers, an adjacent column may be from the column "
            "containing the query location and still contribute matches. Matches from "
            "outside that column are reported with location_basis='adjacent column', "
            "as before. Note that columns tessellate, so neighbours share edges and "
            "lie at distance 0: a tolerance of 0 still admits every edge-sharing "
            "column. Only a larger value reaches columns that do not touch."
        ),
    )
    priority: Annotated[
        Literal["strat_name", "location"], BeforeValidator(_fold_case)
    ] = Field(
        "location",
        description=(
            "Controls how match results are prioritized when multiple possible matches are found. "
            "If priority='location', matches from the containing column are ranked before matches "
            "from adjacent columns, even if an adjacent-column match has a stronger stratigraphic "
            "name match. This is the default behavior. "
            "If priority='strat_name', results are ranked first by how closely the user's input "
            "stratigraphic name matches the stratigraphic name in the database, with exact name "
            "matches prioritized before broader concept, rank-down, rank-up, or synonym matches."
        ),
    )

    def get_age_range(self) -> AbsoluteAgeConstraint:
        """Get the best age constraint from the provided age or interval names/IDs."""

        # Start with unconstrained ages
        b_age = float("inf")
        t_age = -float("inf")

        def resolve(value, field):
            """Look up an interval, failing loudly if Macrostrat has no such name."""
            intv = get_interval(value)
            if intv is None:
                raise UnknownIntervalError(
                    f"{field}='{value}' does not exist in Macrostrat. See "
                    "/api/v2/defs/intervals for the list of valid interval names and IDs."
                )
            return intv

        # Apply interval-based age constraints in order of specificity, complaining if conflicting
        if self.interval is not None:
            intv = resolve(self.interval, "interval")
            b_age = intv.age_bottom
            t_age = intv.age_top

        if self.b_interval is not None:
            intv = resolve(self.b_interval, "b_interval")
            b_age = min(b_age, intv.age_bottom)
        if self.t_interval is not None:
            intv = resolve(self.t_interval, "t_interval")
            t_age = max(t_age, intv.age_top)
        if self.b_age is not None:
            b_age = min(b_age, self.b_age)
        if self.t_age is not None:
            t_age = max(t_age, self.t_age)
        return AbsoluteAgeConstraint(b_age=b_age, t_age=t_age)


class MatchQuery(MatchQueryFields):
    """A single, fully-validated match query.

    Adds the cross-field rules that only make sense once all values are present
    (after any shared defaults have been merged in).
    """

    @model_validator(mode="after")
    def validate_position_info(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Lat and lng must both be provided.")
        if self.col_id is None and (self.lat is None or self.lng is None):
            raise ValueError("Either col_id or lat/lng must be provided.")
        return self

    @model_validator(mode="after")
    def validate_match_input(self):
        """Ensure that exactly one of strat_name or strat_name_id is provided."""
        if (
            self.strat_name is None
            and self.strat_name_id is None
            and self.concept_id is None
            and self.concept_name is None
        ):
            raise ValueError(
                "Either strat_name/concept_name or strat_name_id/concept_id must be provided."
            )
        if self.strat_name is not None and self.strat_name_id is not None:
            raise ValueError(
                "Only one of strat_name or strat_name_id can be provided, not both."
            )
        return self


class MatchMessageType(enum.Enum):
    Info = "info"
    Warning = "warning"
    Error = "error"

    def __hash__(self):
        return hash(self.value)


class MatchMessage(BaseModel):
    message: str
    details: Optional[str] = None
    type: MatchMessageType = MatchMessageType.Info

    def __eq__(self, other):
        if not isinstance(other, MatchMessage):
            return NotImplemented

        return (
            self.type == other.type
            and self.message == other.message
            and self.details == other.details
        )

    def __hash__(self):
        return hash((self.type, self.message, self.details))


class MatchData(BaseModel):
    id: str | int | None = Field(
        None,
        description="The identifier supplied with the input query, echoed back so "
        "batch results can be correlated to their input.",
    )
    unit_matches: list[MatchResult]
    messages: list[MatchMessage]


class MatchAPIResponse(BaseModel):
    version: str
    date_accessed: str
    results: list[MatchData]
    name_bases: set[str] = Field(
        ..., description="The match basis values present in the result set."
    )
    messages: set[MatchMessage] | None = None


# Enumerated string parameters are matched case-insensitively: pydantic compares
# Literal members exactly, so the value is folded before validation.
NameBasis = Annotated[
    Literal["exact", "concept", "rank-down", "rank-up", "synonym"],
    BeforeValidator(_fold_case),
]
LocationBasis = Literal["containing column", "adjacent column"]


class MatchOptions(BaseModel):
    name_basis: Optional[NameBasis] = Field(
        None,
        description="If provided, filter results to only those whose name_basis "
        "equals this value. One of: exact, concept, rank-down, rank-up, synonym. "
        "Applied as a final step after matching and prioritization.",
    )
    all: bool = Field(
        False,
        description="Return all matches. If false, only return the best priority match.",
    )


class MatchSingleQueryParams(MatchQuery, MatchOptions):
    pass


class MatchDefaults(MatchQueryFields, MatchOptions):
    """Shared defaults for a batch POST, supplied as query parameters.

    Any field omitted from a body item inherits the value provided here, and a
    field set on a body item overrides it. This keeps a single request shape (a
    list of MatchQuery objects) while letting callers factor out whatever is
    common — a location, a strat_name, an age range, a result depth — into the
    query string.
    """


class MatchBatchItem(MatchQueryFields):
    """One item of a batch POST body.

    Carries its own optional `all`, which follows the same inheritance rule as
    every other field: omitted, it falls back to the `?all=` query parameter; set,
    it overrides that for this item alone. Without this field a body-level
    "all": 1 was silently dropped.
    """

    all: bool = Field(
        False,
        description="Return all matches for this item, ordered by priority. "
        "Overrides the `?all=` query parameter for this item. If neither is set, "
        "only the highest-priority match is returned. Accepts true/false or 1/0.",
    )


class MatchPriorityOrder(BaseModel):
    """
    A single priority-ordering rule used to rank match results.
    Each rule combines two pieces of information:
    - name_basis: how the user's input stratigraphic name matched the database record
      such as exact, concept, rank-down, rank-up, or synonym.
    - location_basis: how the matched unit relates to the input location or column,
      such as containing column or adjacent column.
    The API supports different priority schemes. With priority='location', spatial
    relationship is favored first, so containing-column matches are ranked before
    adjacent-column matches. With priority='strat_name', the strength of the
    stratigraphic name match is favored first.
    """

    name_basis: NameBasis = Field(
        ...,
        description=(
            "How the user's input stratigraphic name matched the database record. "
            "For example, 'exact' means the input name directly matched the database "
        ),
    )
    location_basis: LocationBasis = Field(
        ...,
        description=(
            "Spatial relationship between the matched unit and the column location. "
            "'containing column' means the match comes from the column containing the user's input "
            "'adjacent column' means the match comes from a neighboring column. "
        ),
    )

    def priority_matches(self, result: MatchResult) -> bool:
        return (
            result.name_basis == self.name_basis
            and result.location_basis == self.location_basis
        )


PRIORITY_ORDER = [
    MatchPriorityOrder(name_basis="exact", location_basis="containing column"),
    MatchPriorityOrder(name_basis="exact", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="concept", location_basis="containing column"),
    MatchPriorityOrder(name_basis="rank-down", location_basis="containing column"),
    MatchPriorityOrder(name_basis="concept", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="rank-down", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="rank-up", location_basis="containing column"),
    MatchPriorityOrder(name_basis="rank-up", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="synonym", location_basis="containing column"),
    MatchPriorityOrder(name_basis="synonym", location_basis="adjacent column"),
]

PRIORITY_ORDER_LOCATION = [
    MatchPriorityOrder(name_basis="exact", location_basis="containing column"),
    MatchPriorityOrder(name_basis="concept", location_basis="containing column"),
    MatchPriorityOrder(name_basis="rank-down", location_basis="containing column"),
    MatchPriorityOrder(name_basis="rank-up", location_basis="containing column"),
    MatchPriorityOrder(name_basis="synonym", location_basis="containing column"),
    MatchPriorityOrder(name_basis="exact", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="concept", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="rank-down", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="rank-up", location_basis="adjacent column"),
    MatchPriorityOrder(name_basis="synonym", location_basis="adjacent column"),
]


def assign_priorities(
    results: list[MatchResult], priority: str = "location"
) -> list[MatchResult]:
    """Assign consecutive priorities based on name_basis/location_basis combinations present."""

    order = PRIORITY_ORDER_LOCATION if priority == "location" else PRIORITY_ORDER
    present: list[MatchPriorityOrder] = []

    for priority_rule in order:
        if any(priority_rule.priority_matches(r) for r in results):
            if priority_rule not in present:
                present.append(priority_rule)

    updated = []
    for result in results:
        result_priority = float(len(present))
        for idx, priority_rule in enumerate(present):
            if priority_rule.priority_matches(result):
                result_priority = float(idx)
                break
        updated.append(result.model_copy(update={"priority": result_priority}))

    return sorted(updated, key=lambda r: r.priority)


def get_interval(interval: int | str) -> Optional[Interval]:
    """Retrieve interval information by ID or name.

    Name matching is case-insensitive, but an exact match always wins. A few
    interval names differ only by case — 'M10n' and 'M10N' are distinct
    magnetochrons — so folding case unconditionally would make those ambiguous.
    Trying the exact spelling first keeps them addressable while still accepting
    'kasimovian' for 'Kasimovian'.
    """
    interval_list = _intervals.get()
    if interval_list is None:
        raise ValueError("Interval list not initialized.")

    if isinstance(interval, int):
        for intv in interval_list:
            if intv.id == interval:
                return intv
        return None

    for intv in interval_list:
        if intv.interval_name == interval:
            return intv

    lowered = interval.casefold()
    for intv in interval_list:
        if intv.interval_name.casefold() == lowered:
            return intv
    return None


@router.get("/")
def match_info():
    """Return self-documenting info for the match API."""
    return MATCH_STRAT_NAMES_INFO


# --- Lithology matching -------------------------------------------------------
# The importer's LithsProcessor (now in macrostrat.column_utils), exposed so the
# lith text parse that `ingest_columns_from_file` runs can be previewed.

# Built once and reused: the processor loads the lith + attribute vocabularies at
# construction and is read-only afterwards, so one instance serves every request.
_lith_processor = None
_lith_colors = None


def _get_lith_processor(db):
    global _lith_processor
    if _lith_processor is None:
        from macrostrat.column_utils.lithologies import LithsProcessor

        _lith_processor = LithsProcessor(db)
    return _lith_processor


def _get_lith_colors(db) -> dict:
    """`{lith_id: color}` for rendering matches with the lexicon's color scheme.

    `liths.lith_color` is the hex the lexicon colors lithologies by. Loaded once
    and reused, like the processor itself. (Attribute colors aren't a column —
    the web page reads those from the v2 `/defs/lithology_attributes` defs, the
    same source the lith-atts lexicon page uses.)
    """
    global _lith_colors
    if _lith_colors is None:
        rows = db.run_query("SELECT id, lith_color FROM macrostrat.liths").fetchall()
        _lith_colors = {row.id: row.lith_color for row in rows}
    return _lith_colors


def _serialize_lith(lith) -> dict:
    attributes = sorted(
        ({"id": att.id, "name": att.name} for att in (lith.attributes or [])),
        key=lambda a: a["name"],
    )
    return {
        "id": lith.id,
        "name": lith.name,
        "attributes": attributes,
        "dom": lith.dom.value if lith.dom is not None else None,
        "prop": lith.prop,
    }


@router.get("/liths")
def match_liths(text: str, database: DatabaseDep):
    """Match free lithology text with the column-ingestion matcher.

    Returns the lithologies the importer would recognise in `text` — the same
    parse `ingest_columns_from_file` runs on a unit's lithology column — with any
    attributes, abundance (`dom`/`sub`) and proportion it read, plus notices (an
    unreadable proportion, a word matched to no lithology).
    """
    from macrostrat.column_utils import notices

    db = database.sync
    try:
        processor = _get_lith_processor(db)
        with notices.collect_notices() as collected:
            liths = processor.process_text(text)
        colors = _get_lith_colors(db)
        serialized = [_serialize_lith(lith) for lith in liths]
        for item in serialized:
            item["color"] = colors.get(item["id"])
        serialized.sort(key=lambda item: (item["dom"] or "", item["name"]))
        return {"text": text, "liths": serialized, "notices": collected.to_list()}
    finally:
        db.session.remove()


@router.get("/strat-names")
def match_units(
    query: Annotated[MatchSingleQueryParams, Query()],
    database: DatabaseDep,
) -> MatchAPIResponse:
    """
    Match stratigraphic name text to the Macrostrat lexicon and columns.
    """
    # Reconstruct separated mixins
    params = MatchQuery(**query.model_dump())
    opts = MatchOptions(**query.model_dump())

    db = database.sync
    try:
        setup_matcher(db)

        results = []
        match_data = build_match_data(db, params)
        if match_data is not None:
            results.append(match_data)
            print("Match data results", results)
        return generate_response(results, opts)
    finally:
        # Release this thread's scoped session so its connection returns to the
        # pool. Without this, queries run via db.run_query leave an open
        # transaction (run_query never advances the underlying generator to its
        # commit), leaking a connection per worker thread until the pool is
        # exhausted.
        db.session.remove()


@router.post("/strat-names")
def match_units_multi(
    body: list[MatchBatchItem],
    defaults: Annotated[MatchDefaults, Query()],
    database: DatabaseDep,
) -> MatchAPIResponse:
    """
    Match a batch of stratigraphic name queries in a single request.

    The body is a JSON array of query objects. Any field can be set per item, or
    shared across all items via a query parameter: query parameters act as
    **defaults**, so an item that omits a field inherits the query-parameter
    value, and a field set on an item overrides it. This supports many names at
    one location, one name across many locations, and bulk matching by
    strat_name_id — all with one request and one response shape.

    :return: MatchAPIResponse
    """
    # name_basis filters the whole response; `all` is per-item, defaulting to ?all=.
    opts = MatchOptions(name_basis=defaults.name_basis)
    # Per-item defaults: only the query params the caller actually set.
    default_fields = defaults.model_dump(
        exclude_unset=True, exclude={"all", "name_basis"}
    )

    if len(body) > 100:
        raise HTTPException(
            status_code=422, detail="Maximum of 100 queries allowed per request."
        )

    # Merge defaults under each item (item wins) and validate the result.
    queries: list[tuple[MatchQuery, bool]] = []
    for index, item in enumerate(body):
        item_fields = item.model_dump(exclude_unset=True)
        # `all` shapes the response rather than the query, so it travels alongside
        # the MatchQuery. Unset on the item means inherit the query-string value.
        return_all = bool(item_fields.pop("all", defaults.all))
        merged = {**default_fields, **item_fields}
        try:
            queries.append((MatchQuery(**merged), return_all))
        except ValidationError as err:
            # include_context=False drops pydantic's `ctx`, which holds the raw
            # exception object. Without this the detail is not JSON serializable and
            # FastAPI turns the 422 into a 500 while encoding the response.
            raise HTTPException(
                status_code=422,
                detail=[
                    {**e, "index": index} for e in err.errors(include_context=False)
                ],
            )

    db = database.sync
    try:
        setup_matcher(db)

        all_results: list[MatchData] = []
        # Built in lockstep with all_results so the two stay index-aligned.
        all_flags: list[bool] = []
        for params, return_all in queries:
            match_data = build_match_data(db, params)
            if match_data is None:
                continue
            all_results.append(match_data)
            all_flags.append(return_all)

        return generate_response(all_results, opts, all_flags=all_flags)
    finally:
        db.session.remove()


def generate_response(
    results: list[MatchData],
    opts: MatchOptions,
    messages: list[MatchMessage] = None,
    all_flags: list[bool] | None = None,
) -> MatchAPIResponse:
    """Apply response-shaping options and wrap results in a MatchAPIResponse.

    `opts.all` applies request-wide, which is what the GET endpoint wants. The batch
    endpoint passes `all_flags` instead — one flag per result, same order — because
    there `all` is set per body item.
    """
    # Filter by name_basis after matching/prioritization, keeping only matches
    # whose name_basis equals the requested value.
    if opts.name_basis is not None:
        results = [
            MatchData(
                id=result.id,
                unit_matches=[
                    m for m in result.unit_matches if m.name_basis == opts.name_basis
                ],
                messages=result.messages,
            )
            for result in results
        ]

    # Unless all matches were asked for, keep only the best (lowest-priority) ones.
    # With no name_basis filter the best priority is 0.0, preserving prior behavior.
    reduced: list[MatchData] = []
    for index, result in enumerate(results):
        return_all = all_flags[index] if all_flags is not None else opts.all
        if return_all or not result.unit_matches:
            reduced.append(result)
            continue
        best = min(m.priority for m in result.unit_matches)
        reduced.append(
            MatchData(
                id=result.id,
                unit_matches=[m for m in result.unit_matches if m.priority == best],
                messages=result.messages,
            )
        )
    results = reduced

    # Finally, collapse repeats of the same matched unit. A unit can be reached by
    # several stratigraphic names (e.g. both 'Lawrence' and 'Lawrence Shale' resolve
    # to unit 3891), which produced rows differing only in strat_name_id. Matches
    # arrive sorted by ascending priority, so the first appearance of a
    # (unit_id, col_id) pair is its best one and later repeats add nothing.
    # Footprint-index matches carry no unit_id and are always kept.
    deduped: list[MatchData] = []
    for result in results:
        seen: set[tuple[int, int]] = set()
        kept: list[MatchResult] = []
        for match in result.unit_matches:
            if match.unit_id is not None:
                key = (match.unit_id, match.col_id)
                if key in seen:
                    continue
                seen.add(key)
            kept.append(match)
        deduped.append(
            MatchData(id=result.id, unit_matches=kept, messages=result.messages)
        )
    results = deduped

    _messages: set[MatchMessage] = set()

    for result in results:
        if result.messages is None:
            continue
        for msg in result.messages:
            _messages.add(msg)

    if len(results) == 0:
        _messages.add(MatchMessage(message="No matches found"))

    if messages is not None:
        for msg in messages:
            _messages.add(msg)

    name_basis_values = {
        match.name_basis for result in results for match in result.unit_matches
    }

    return MatchAPIResponse(
        version="0.0.1",
        date_accessed=datetime.now().isoformat(),
        results=results,
        messages=messages,
        name_bases=name_basis_values,
    )


def _all_params_match(vals: dict, params: MatchQuery) -> bool:
    """Check whether all user-supplied params match the row values."""
    if (
        params.strat_name_id is not None
        and vals.get("strat_name_id") not in params.strat_name_id
    ):
        return False
    if (
        params.concept_id is not None
        and vals.get("concept_id") not in params.concept_id
    ):
        return False
    if params.b_age is not None and (
        vals.get("b_age") is None or vals["b_age"] < params.b_age
    ):
        return False
    if params.t_age is not None and (
        vals.get("t_age") is None or vals["t_age"] > params.t_age
    ):
        return False
    return True


def compute_name_basis(
    vals: dict, is_exact_name_match: bool, params: MatchQuery
) -> str:
    """Compute the name_basis value for a result row."""
    sql_basis = vals.get("basis", "")

    if sql_basis == "concept":
        return "concept"
    if sql_basis == "synonym":
        return "synonym"

    depth = vals.get("depth") or 0
    if depth == 0 and is_exact_name_match and _all_params_match(vals, params):
        return "exact"
    if depth > 0:
        return "rank-down"
    if depth < 0:
        return "rank-up"

    return "concept"


def build_match_data(db, params):
    """Build MatchData for a single MatchQuery."""

    try:
        age_constraint = params.get_age_range()
    except UnknownIntervalError as err:
        raise HTTPException(status_code=422, detail=str(err))
    print("age_constraint", age_constraint)
    res = params.model_dump()
    # Add resolved numeric age constraints to context if provided
    if age_constraint.t_age >= 0:
        res["t_age"] = age_constraint.t_age
    if age_constraint.b_age < 4600:
        res["b_age"] = age_constraint.b_age
    print("params dumped into a model dict", res)

    # TODO: errors should be thrown, not returned
    if params.strat_name is not None and params.concept_name is not None:
        # Return an error result
        return MatchData(
            id=params.identifier,
            unit_matches=[],
            messages=[
                MatchMessage(
                    message="Please input either a valid strat_name OR concept_name. Both are not accepted. ",
                    type=MatchMessageType.Error,
                )
            ],
        )

    # Validate age constraint
    if age_constraint.b_age < age_constraint.t_age:
        # Return an error result
        return MatchData(
            id=params.identifier,
            unit_matches=[],
            messages=[
                MatchMessage(
                    message="Inconsistent age constraints: b_age < t_age",
                    type=MatchMessageType.Error,
                )
            ],
        )

    col_id = params.col_id
    if col_id is None:
        cols = get_columns_for_location(db, (params.lng, params.lat))
        print("validate cols against pydantic model", cols)
        col_ids = [col.col_id for col in cols]
    else:
        col_ids = [col_id]

    if params.strat_name is not None:
        names = standardize_names(params.strat_name)
        include_concept = False
    elif params.concept_name is not None:
        names = standardize_names(params.concept_name)
        include_concept = True
    else:
        try:
            names, include_concept = standardize_names_from_id(
                db, params.strat_name_id, params.concept_id
            )
        except ValueError as err:
            raise HTTPException(status_code=422, detail=str(err))

    results: list[MatchResult] = []
    messages: list[MatchMessage] = []
    print("here are the found col_ids", col_ids)
    for col_id in col_ids:
        with db.engine.connect() as conn:
            rows = get_all_matched_units(
                conn,
                col_id,
                names,
                t_age=age_constraint.t_age,
                b_age=age_constraint.b_age,
                age_tolerance=params.age_tolerance,
                location_tolerance=params.location_tolerance,
            )
        raw_name = (params.strat_name or params.concept_name or "").strip().lower()
        for row in rows:
            vals = dict(row)
            db_name = (vals.get("strat_name") or "").strip().lower()
            is_exact = vals.pop("is_exact_name_match", False)
            is_exact = False if raw_name != db_name else is_exact
            from pandas import isna

            for key, val in vals.items():
                if isna(val):
                    vals[key] = None
            if not include_concept and vals["basis"] == "concept":
                continue
            if vals["basis"] == "synonym":
                continue
            vals["name_basis"] = compute_name_basis(vals, is_exact, params)
            vals.pop("basis", None)
            results.append(MatchResult(**vals))

        print("results!", results)
    # TODO match based on lexicon footprints only if columns are not found.
    # organize in order to priorize
    if len(col_ids) > 1:
        messages.append(
            MatchMessage(
                message="Multiple columns",
                details="Results aggregated from multiple columns. Consider specifying a single col_id or project_id for more precise results.",
                type=MatchMessageType.Warning,
            )
        )
    results = assign_priorities(results, params.priority)
    return MatchData(id=params.identifier, unit_matches=results, messages=messages)
