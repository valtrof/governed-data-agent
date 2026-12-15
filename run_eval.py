#!/usr/bin/env python3
import argparse
import json

from governed.evaluation import evaluate


def main():
    parser = argparse.ArgumentParser(description="Run the governed agent CI evaluation")
    parser.add_argument("--test-set", default="eval/test_set.json")
    parser.add_argument("--db", default="warehouse.duckdb")
    parser.add_argument("--output", default="eval_report.json")
    args = parser.parse_args()

    with open(args.test_set, "r", encoding="utf-8") as f:
        test_set = json.load(f)
    report = evaluate(test_set, args.db)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    summary = report["summary"]
    print(f"Accuracy: {summary['correct']}/{summary['n']} ({summary['accuracy']:.1%})")
    print(f"Cost/query: ${summary['cost_per_query_usd']:.6f}")
    print(f"Regression gate: {'PASS' if summary['passed'] else 'FAIL'}")
    if not summary["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
