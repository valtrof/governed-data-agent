from datetime import date

import duckdb
import pytest

from governed import seed
from governed.catalog import load_catalog
from governed.compiler import ClientScope, InternalScope
from governed.warehouse import Warehouse


@pytest.fixture(scope="session")
def catalog():
    return load_catalog()


@pytest.fixture(scope="session")
def seeded_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("seeded") / "warehouse.duckdb"
    seed.build(path)
    return path


@pytest.fixture(scope="session")
def tiny_path(tmp_path_factory):
    """A warehouse small enough to work out every answer by eye. Snapshot: 2026-06-30."""
    path = tmp_path_factory.mktemp("tiny") / "tiny.duckdb"
    d = date
    with duckdb.connect(str(path)) as con:
        seed.create_schema(con, d(2026, 6, 30))
        seed.insert(con, "clients", [("A", "Acme", "West"), ("B", "Bolt", "East")])
        seed.insert(con, "courses", [("K1", "Food Handler", "Food", 365), ("K2", "Forklift", "Safety", 180)])
        seed.insert(con, "learners", [("a1", "A"), ("a2", "A"), ("b1", "B")])
        seed.insert(con, "enrollments", [
            ("e1", "a1", "A", "K1", "completed", d(2026, 1, 10), d(2026, 2, 10), d(2026, 1, 31)),
            ("e2", "a1", "A", "K2", "completed", d(2026, 2, 1), d(2026, 3, 1), d(2026, 2, 20)),
            ("e3", "a2", "A", "K1", "in_progress", d(2026, 2, 5), d(2026, 3, 5), None),  # overdue
            ("e4", "a2", "A", "K2", "not_started", d(2026, 2, 6), d(2026, 3, 6), None),  # overdue, same learner
            ("e5", "a2", "A", "K1", "cancelled", d(2026, 1, 1), d(2026, 2, 1), None),  # never counts
            ("e6", "b1", "B", "K1", "not_started", d(2026, 5, 31), d(2026, 6, 30), None),  # due today: not overdue
        ])
        seed.insert(con, "certifications", [
            ("t1", "a1", "A", "K1", d(2026, 1, 31), d(2026, 6, 29)),  # expired yesterday
            ("t2", "a1", "A", "K2", d(2026, 2, 20), d(2026, 6, 30)),  # expires today
            ("t3", "b1", "B", "K1", d(2026, 3, 1), d(2026, 7, 30)),  # day 30
            ("t4", "b1", "B", "K2", d(2026, 3, 1), d(2026, 7, 31)),  # day 31
        ])
        seed.insert(con, "orders", [
            ("o1", "u1", "search", "paid", True, "100.00", d(2026, 1, 5)),
            ("o2", "u1", "search", "paid", False, "50.00", d(2026, 1, 20)),
            ("o3", "u2", "search", "refunded", True, "999.00", d(2026, 1, 21)),
            ("o4", "u3", "organic", "paid", True, "70.00", d(2026, 2, 2)),
        ])
        seed.insert(con, "marketing_spend", [
            ("s1", "search", "30.00", d(2026, 1, 1)),
            ("s2", "search", "20.00", d(2026, 1, 8)),
            ("s3", "social", "40.00", d(2026, 2, 1)),
        ])
    return path


@pytest.fixture
def internal(tiny_path, catalog):
    with Warehouse(tiny_path, catalog, InternalScope()) as warehouse:
        yield warehouse


@pytest.fixture
def acme(tiny_path, catalog):
    with Warehouse(tiny_path, catalog, ClientScope("A")) as warehouse:
        yield warehouse
