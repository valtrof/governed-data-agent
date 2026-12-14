"""Builds a synthetic training-company warehouse. All names and numbers are invented.

    python -m governed.seed [path.duckdb]

The same seed always produces the same rows, so eval answers stay stable.
"""

import random
import sys
from datetime import date, timedelta
from pathlib import Path

import duckdb

AS_OF = date(2026, 11, 30)
FIRST_DAY = date(2025, 12, 1)
DEFAULT_PATH = Path("warehouse.duckdb")

SCHEMA = """
CREATE TABLE snapshot (as_of DATE NOT NULL);
CREATE TABLE clients (
    client_id VARCHAR PRIMARY KEY, client_name VARCHAR NOT NULL, region VARCHAR NOT NULL);
CREATE TABLE courses (
    course_id VARCHAR PRIMARY KEY, course_name VARCHAR NOT NULL, category VARCHAR NOT NULL,
    valid_days INTEGER NOT NULL);
CREATE TABLE learners (
    learner_id VARCHAR PRIMARY KEY, client_id VARCHAR NOT NULL);
CREATE TABLE enrollments (
    enrollment_id VARCHAR PRIMARY KEY, learner_id VARCHAR NOT NULL, client_id VARCHAR NOT NULL,
    course_id VARCHAR NOT NULL, status VARCHAR NOT NULL,
    enrolled_at DATE NOT NULL, due_at DATE NOT NULL, completed_at DATE);
CREATE TABLE certifications (
    certification_id VARCHAR PRIMARY KEY, learner_id VARCHAR NOT NULL, client_id VARCHAR NOT NULL,
    course_id VARCHAR NOT NULL, issued_at DATE NOT NULL, expires_at DATE NOT NULL);
CREATE TABLE orders (
    order_id VARCHAR PRIMARY KEY, customer_id VARCHAR NOT NULL, channel VARCHAR NOT NULL,
    status VARCHAR NOT NULL, is_first_order BOOLEAN NOT NULL, amount DECIMAL(12, 2) NOT NULL,
    ordered_at DATE NOT NULL);
CREATE TABLE marketing_spend (
    spend_id VARCHAR PRIMARY KEY, channel VARCHAR NOT NULL, amount DECIMAL(12, 2) NOT NULL,
    spent_at DATE NOT NULL);
"""

CLIENTS = [  # id, name, region, learners, how reliably they finish training
    ("C001", "Harborview Foods", "West", 120, 0.85),
    ("C002", "Summit Builders", "Midwest", 90, 0.60),
    ("C003", "Lakeside Care Homes", "South", 150, 0.75),
    ("C004", "Redwood Logistics", "West", 70, 0.50),
    ("C005", "Northgate Hotels", "Northeast", 100, 0.70),
]
COURSES = [  # id, name, category, certificate validity in days
    ("K01", "Food Handler", "Food Safety", 365),
    ("K02", "Food Manager", "Food Safety", 730),
    ("K03", "Construction Safety", "Workplace Safety", 365),
    ("K04", "Forklift Operator", "Workplace Safety", 180),
    ("K05", "Harassment Prevention", "Compliance", 365),
]
CHANNELS = {  # monthly spend, orders per month
    "search": (9000, 60),
    "social": (6000, 30),
    "affiliate": (2500, 18),
    "organic": (0, 40),
}


def create_schema(con: duckdb.DuckDBPyConnection, as_of: date = AS_OF) -> None:
    con.execute(SCHEMA)
    con.execute("INSERT INTO snapshot VALUES (?)", [as_of])


def insert(con: duckdb.DuckDBPyConnection, table: str, rows: list[tuple]) -> None:
    con.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)


def _training(rng: random.Random) -> tuple[list, list, list]:
    learners, enrollments, certifications = [], [], []
    history = (AS_OF - FIRST_DAY).days
    for client_id, _, _, headcount, reliability in CLIENTS:
        for _ in range(headcount):
            learner_id = f"L{len(learners) + 1:04d}"
            learners.append((learner_id, client_id))
            for course_id, _, _, valid_days in rng.sample(COURSES, rng.randint(1, 3)):
                enrolled = FIRST_DAY + timedelta(days=rng.randint(0, history))
                finished = enrolled + timedelta(days=rng.randint(1, 45))
                completed_at = None
                if rng.random() < 0.06:
                    status = "cancelled"
                elif rng.random() < reliability and finished <= AS_OF:
                    status, completed_at = "completed", finished
                    certifications.append((
                        f"T{len(certifications) + 1:05d}", learner_id, client_id, course_id,
                        finished, finished + timedelta(days=valid_days),
                    ))
                else:
                    status = rng.choice(["not_started", "in_progress"])
                enrollments.append((
                    f"E{len(enrollments) + 1:05d}", learner_id, client_id, course_id, status,
                    enrolled, enrolled + timedelta(days=30), completed_at,
                ))
    return learners, enrollments, certifications


def _commerce(rng: random.Random) -> tuple[list, list]:
    orders, spend, customers = [], [], []
    for offset in range(12):
        years, month = divmod(FIRST_DAY.month - 1 + offset, 12)
        first = date(FIRST_DAY.year + years, month + 1, 1)
        returning = list(customers)  # only earlier months, so a first order always comes first
        for channel, (budget, volume) in CHANNELS.items():
            if budget:
                for week in range(4):
                    spend.append((
                        f"S{len(spend) + 1:04d}", channel,
                        f"{budget / 4 * rng.uniform(0.8, 1.2):.2f}", first + timedelta(days=7 * week),
                    ))
            for _ in range(round(volume * rng.uniform(0.8, 1.2))):
                is_first = not returning or rng.random() < 0.65
                if is_first:
                    customer = f"U{len(customers) + 1:05d}"
                    customers.append(customer)
                else:
                    customer = rng.choice(returning)
                orders.append((
                    f"O{len(orders) + 1:05d}", customer, channel,
                    "refunded" if rng.random() < 0.05 else "paid", is_first,
                    f"{rng.uniform(40, 900):.2f}", first + timedelta(days=rng.randint(0, 27)),
                ))
    return orders, spend


def build(path: str | Path, seed: int = 7) -> None:
    """Create the warehouse, replacing any existing file at `path`."""
    path = Path(path)
    if path.suffix != ".duckdb":
        raise ValueError(f"{path} must end in .duckdb, because any existing file is replaced")
    path.unlink(missing_ok=True)
    rng = random.Random(seed)
    learners, enrollments, certifications = _training(rng)
    orders, spend = _commerce(rng)
    with duckdb.connect(str(path)) as con:
        create_schema(con)
        con.begin()
        insert(con, "clients", [c[:3] for c in CLIENTS])
        insert(con, "courses", COURSES)
        insert(con, "learners", learners)
        insert(con, "enrollments", enrollments)
        insert(con, "certifications", certifications)
        insert(con, "orders", orders)
        insert(con, "marketing_spend", spend)
        con.commit()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH
    build(target)
    print(f"Built {target} (snapshot date {AS_OF})")
