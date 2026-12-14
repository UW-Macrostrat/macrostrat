"""
Generate mapnik XML for each map scale.
The stylesheets are regenerated every time the server is restarted.
"""

from json import dumps
from pathlib import Path
from subprocess import CalledProcessError, check_output
from textwrap import dedent

from mapnik import Datasource

__here__ = Path(__file__).parent


def make_datasource(db_url, **kwargs):
    pg_credentials = get_credentials(db_url)
    return Datasource(
        type="postgis",
        # Don't allow connections to remain idle
        persist_connection=False,
        estimate_extent=True,
        # Connection pool size parameters (these should be globally shared)
        initial_size=1,
        max_size=10,
        **pg_credentials,
        **kwargs,
    )


def make_line_datasource(db_url, line_query: str):
    return make_datasource(
        db_url,
        table=f"({line_query}) subset",
        key_field="line_id",
        geometry_field="geom",
        extent_cache="auto",
        extent="-180,-90,180,90",
        srid="4326",
    )


def make_polygon_datasource(db_url, polygon_query: str):
    pg_credentials = get_credentials(db_url)
    return Datasource(
        type="postgis",
        table=f"({polygon_query}) subset",
        key_field="map_id",
        geometry_field="geom",
        extent_cache="auto",
        extent="-180,-90,180,90",
        srid="4326",
        **pg_credentials,
    )


def make_carto_stylesheet(scale, db_url):
    cartoCSS = (__here__ / "style.mss").read_text()

    webmercator_srs = "+proj=merc +a=6378137 +b=6378137 +lat_ts=0.0 +lon_0=0.0 +x_0=0.0 +y_0=0.0 +k=1.0 +units=m +nadgrids=@null +wktext +no_defs +over"

    return {
        "bounds": [-89, -179, 89, 179],
        "center": [0, 0, 1],
        "format": "png8",
        "interactivity": False,
        "minzoom": 0,
        "maxzoom": 16,
        "srs": webmercator_srs,
        "Stylesheet": [{"id": "burwell", "data": cartoCSS}],
        "Layer": [
            {
                "geometry": "polygon",
                # "Datasource": {
                #     # Placeholder
                #     "type": "postgis",
                #     "table": f"PLACEHOLDER",
                #     "key_field": "map_id",
                #     "geometry_field": "geom",
                #     "extent_cache": "auto",
                #     "extent": "-179,-89,179,89",
                #     **pg_credentials,
                #     "srid": "4326",
                # },
                "id": f"units_{scale}",
                "class": "units",
                "srs-name": "WGS84",
                "srs": "+proj=longlat +ellps=WGS84 +datum=WGS84 +no_defs",
                "advanced": {},
                "name": f"units_{scale}",
                "minZoom": "0",
                "maxZoom": "16",
            },
            {
                "geometry": "linestring",
                # "Datasource": {
                #     # Placeholder
                #     "type": "postgis",
                # },
                "id": f"lines_{scale}",
                "class": "lines",
                "srs-name": "WGS84",
                "srs": "+proj=longlat +ellps=WGS84 +datum=WGS84 +no_defs",
                "advanced": {},
                "name": f"lines_{scale}",
                "minZoom": "0",
                "maxZoom": "16",
            },
        ],
        "scale": 2,
        "metatile": 1,
        "name": "burwell",
        "description": "burwell",
        "attribution": "Data providers, UW-Macrostrat",
    }


def make_mapnik_xml(scale, db_url=None):
    """Make a mapnik xml file for a given scale"""
    carto = make_carto_stylesheet(scale, db_url)
    # Call out to carto to convert the cartoCSS to mapnik xml
    fn = f"/tmp/carto_{scale}.mml"
    with open(fn, "w") as f:
        f.write(dumps(carto))

    try:
        return check_output(["carto", f.name]).decode("utf-8")
    except CalledProcessError as exc:
        print("Status : FAIL", exc.returncode, exc.output)
        raise exc


def get_credentials(db_url=None):
    if db_url is None:
        # Return template credentials
        return {
            "host": "DATABASE_HOST",
            "port": "DATABASE_PORT",
            "user": "DATABASE_USER",
            "password": "DATABASE_PASSWORD",
            "dbname": "DATABASE_NAME",
        }

    host = db_url.host
    # We can set the application ID in the host field for now,
    # revisit how this is set with Mapnik 4.0
    # https://get-map.org/mapnik-lost-manual/book/_core_data_sources.html
    host = host + " application_name=image-tileserver"

    return {
        "host": host,
        "port": db_url.port,
        "user": db_url.username,
        "password": db_url.password,
        "dbname": db_url.database,
    }


def create_polygon_query(scale: str, min_zoom: int, from_compilation: bool) -> str:
    if from_compilation:
        return compilation_polygon_query(min_zoom)
    return legacy_polygon_query(scale)


def create_line_query(scale: str, min_zoom: int, from_compilation: bool) -> str:
    if from_compilation:
        return compilation_line_query(min_zoom)
    return legacy_line_query(scale)


# The legacy `carto.*` build, as legacy-tileserver 2.3.4 drew it.
def legacy_polygon_query(scale: str) -> str:
    return dedent(
        f"""
    SELECT
        z.map_id,
        nullif(l.color, '') AS color,
        z.geom FROM carto.polygons z
    LEFT JOIN maps.map_legend
      ON z.map_id = map_legend.map_id
    LEFT JOIN maps.legend AS l
      ON l.legend_id = map_legend.legend_id
    LEFT JOIN maps.sources
      ON l.source_id = sources.source_id
    WHERE sources.status_code = 'active'
      AND l.color IS NOT NULL
      AND l.color != ''
      AND z.scale = '{scale}'
    """
    )


# Kept in step with `tile_layers.carto_image_lines`, which filters the same types.
DRAWN_LINE_TYPES = (
    "fault",
    "normal fault",
    "thrust fault",
    "strike-slip fault",
    "reverse fault",
    "growth fault",
    "fault zone",
    "zone",
    "fold",
    "anticline",
    "syncline",
    "monocline",
    "dike",
    "sill",
    "vein",
    "flow",
    "moraine",
    "esker",
    "lineament",
    "marker bed",
    "bed",
    "crater",
    "impact structure",
)


def legacy_line_query(scale: str) -> str:
    drawn = ", ".join(f"'{t}'" for t in DRAWN_LINE_TYPES)
    return dedent(
        f"""
        SELECT
          x.geom AS geom,
          x.line_id,
          ml.direction_legacy AS direction,
          ml.type_legacy AS type
        FROM carto.lines x
        JOIN maps.sources s
          ON s.source_id = x.source_id
         AND s.status_code = 'active'
        LEFT JOIN maps.lines ml
          ON ml.line_id = x.line_id
          AND ml.scale = x.scale
        WHERE x.scale = '{scale}'
          AND x.geom && !bbox!
          AND ml.type_legacy IN ({drawn})
        """
    )


# Mapnik fills `!bbox!` (the render box, in the layer's SRID) and
# `!pixel_width!` (map units per pixel) per render, and adds no bbox filter of
# its own when the subquery carries the token. The band's first zoom stands for
# the band: the functions resolve carto's member for it on each call.
def compilation_polygon_query(min_zoom: int) -> str:
    return dedent(
        f"""
        SELECT map_id, color, geom
        FROM tile_layers.carto_image_units(!bbox!, {int(min_zoom)}, !pixel_width!)
        """
    )


def compilation_line_query(min_zoom: int) -> str:
    return dedent(
        f"""
        SELECT line_id, direction, type, geom
        FROM tile_layers.carto_image_lines(!bbox!, {int(min_zoom)}, !pixel_width!)
        """
    )
