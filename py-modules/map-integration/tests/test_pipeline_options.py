"""`maps process pipeline` passes the insert's options through."""

from macrostrat.map_integration import process


def test_pipeline_passes_allow_unattributed(monkeypatch):
    """`insert` took --allow-unattributed and `pipeline` did not, so a map with
    no lithology in its legend had to be run step by step."""
    seen = {}
    monkeypatch.setattr(
        process, "for_each_map", lambda maps, func, **kwargs: seen.update(kwargs)
    )
    process.pipeline(["some-map"], allow_unattributed=True)
    assert seen["allow_unattributed"] is True
    assert seen["delete_existing"] is False
