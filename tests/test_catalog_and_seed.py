import duckdb
import pytest
import yaml

from governed import seed
from governed.catalog import DEFAULT_PATH, load_catalog
from governed.errors import CatalogError


def _break(raw, metric, **changes):
    raw["metrics"][metric].update(changes)


@pytest.mark.parametrize("change", [
    lambda raw: _break(raw, "completion_rate", sqll="typo"),
    lambda raw: _break(raw, "completion_rate", source="nowhere"),
    lambda raw: _break(raw, "completion_rate", dimensions=["planet"]),
    lambda raw: _break(raw, "completion_rate", audience="everyone"),
    lambda raw: _break(raw, "overdue_learners", dimensions=["month"]),
    lambda raw: _break(raw, "new_customers", audience="client"),  # nothing to isolate clients on
    lambda raw: _break(raw, "return_on_ad_spend", audience="client"),
    lambda raw: _break(raw, "return_on_ad_spend", numerator="customer_acquisition_cost"),
    lambda raw: _break(raw, "return_on_ad_spend", dimensions=["course"]),
    lambda raw: raw["metrics"]["completion_rate"].pop("owner"),
    lambda raw: raw["metrics"].update({"Bad Name": raw["metrics"]["completion_rate"]}),
    lambda raw: raw["sources"]["orders"]["dimensions"].update({"month": "o.ordered_at"}),
])
def test_bad_catalog_is_rejected_at_load(tmp_path, change):
    raw = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))
    change(raw)
    path = tmp_path / "metrics.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(CatalogError):
        load_catalog(path)


def _contents(path):
    with duckdb.connect(str(path), read_only=True) as con:
        tables = [t for (t,) in con.execute("SELECT table_name FROM duckdb_tables() ORDER BY 1").fetchall()]
        return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables}


def test_same_seed_gives_same_data(seeded_path, tmp_path):
    seed.build(tmp_path / "again.duckdb")
    seed.build(tmp_path / "other.duckdb", seed=8)
    assert _contents(tmp_path / "again.duckdb") == _contents(seeded_path)
    assert _contents(tmp_path / "other.duckdb") != _contents(seeded_path)


def test_build_will_not_replace_an_unrelated_file(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("keep me")
    with pytest.raises(ValueError):
        seed.build(path)
    assert path.read_text() == "keep me"
