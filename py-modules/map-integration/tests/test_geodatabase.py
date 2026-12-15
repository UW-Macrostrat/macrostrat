from pathlib import Path

from pytest import fixture, mark, raises

from macrostrat.map_integration.commands.geodatabase import (
    apply_domains_to_fields,
    get_compressed_layers,
    get_layer_info,
    get_vector_info,
)
from macrostrat.map_integration.commands.ingest import (
    check_readable_layers,
    create_dataframe_for_layer,
)
from macrostrat.map_integration.errors import IngestError
from macrostrat.map_integration.pipeline import ingestion_context

fixtures_dir = Path(__file__).parent / "fixtures"


@fixture
def gdb_fn():
    fn = fixtures_dir / "M173_Temuco-NuevaImperial.gdb.tar.gz"
    with ingestion_context(fn) as tmp_dir:
        yield tmp_dir / "M173_Temuco-NuevaImperial.gdb"


@mark.requires_gdal
def test_get_geodatabase_domains(gdb_fn):
    res = get_vector_info(gdb_fn)

    lyr_name = "GB_UNIDAD_GEO_P"

    df = create_dataframe_for_layer(gdb_fn, lyr_name)

    assert df is not None
    assert len(df) > 150
    assert "geometry" in df.columns
    assert "EPOCA_ESTRAT_MAX" in df.columns
    assert "EPOCA_ESTRAT_MIN" in df.columns

    assert "domains" in res

    domains = res["domains"]

    lyr = None
    for l in res["layers"]:
        if l["name"] == lyr_name:
            lyr = l
            break

    assert lyr is not None

    fields = lyr["fields"]

    for field in fields:
        assert field["name"] in df.columns

        if field["name"] == "EPOCA_ESTRAT_MAX":
            assert field["alias"] == "Epoca (maxima)"
            domain_name = field.get("domainName", None)
            assert domain_name is not None
            assert domain_name == "LV_ATT_EPOCA"
            domain = domains[domain_name]
            assert domain["type"] == "coded"
            assert domain["codedValues"] is not None


@mark.requires_gdal
def test_apply_domains(gdb_fn):
    layer = "GB_UNIDAD_GEO_P"
    df = create_dataframe_for_layer(gdb_fn, layer)
    info = get_layer_info(gdb_fn, layer)

    field = info["fields"]["EPOCA_ESTRAT_MAX"]
    assert field["domainName"] == "LV_ATT_EPOCA"
    assert len(field["codedValues"]) > 0

    df = apply_domains_to_fields(df, info)

    assert "Epoca (maxima)" in df.columns
    assert "Epoca (minima)" in df.columns
    assert "Tipo de Unidad" in df.columns

    assert "Eoceno" in df["Epoca (maxima)"].unique()


@mark.requires_gdal
def test_compressed_layers_stop_ingest(gdb_fn):
    assert get_compressed_layers(gdb_fn) == []
    check_readable_layers(gdb_fn)

    # Table 14 (0xe) is the Sondajes feature class
    (gdb_fn / "a0000000e.gdbtable").rename(gdb_fn / "a0000000e.gdbtable.cdf")

    assert get_compressed_layers(gdb_fn) == ["Sondajes"]
    with raises(IngestError, match="Sondajes"):
        check_readable_layers(gdb_fn)
