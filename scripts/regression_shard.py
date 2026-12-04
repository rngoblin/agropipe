"""Split the full pytest collection and verify coverage across CI jobs."""

import argparse
import hashlib
import json
from pathlib import Path


def fingerprint(nodeids):
    return hashlib.sha256(json.dumps(sorted(nodeids), ensure_ascii=True).encode()).hexdigest()


def pytest_addoption(parser):
    parser.addoption("--regression-shard", help="Zero-based index/count for the full regression")


def pytest_configure(config):
    option = config.getoption("--regression-shard")
    if option is None:
        return
    import pytest

    try:
        index, count = map(int, option.split("/"))
        if not 0 <= index < count:
            raise ValueError()
    except ValueError:
        raise pytest.UsageError("expected --regression-shard INDEX/COUNT") from None
    config.pluginmanager.register(RegressionShard(index, count))


class RegressionShard:
    def __init__(self, index, count):
        self.index = index
        self.count = count
        self.report = None
        self.executed = set()

    def pytest_collection_modifyitems(self, config, items):
        ids = sorted(item.nodeid for item in items)
        selected = set(ids[self.index::self.count])
        self.report = {
            "index": self.index,
            "count": self.count,
            "collected": len(ids),
            "collection_digest": fingerprint(ids),
            "selected": sorted(selected),
        }
        skipped = [item for item in items if item.nodeid not in selected]
        items[:] = [item for item in items if item.nodeid in selected]
        config.hook.pytest_deselected(items=skipped)

    def pytest_runtest_logreport(self, report):
        if report.when == "teardown":
            self.executed.add(report.nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        if self.report is None:
            return
        self.report.update(executed=sorted(self.executed), exitstatus=int(exitstatus))
        directory = session.config.rootpath / "build" / "test-results"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "regression-selection.json").write_text(
            json.dumps(self.report, sort_keys=True) + "\n", encoding="utf-8"
        )


def verify(directory, count):
    reports = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in directory.rglob("regression-selection.json")
    ]
    if count < 1 or len(reports) != count or {report["index"] for report in reports} != set(range(count)):
        raise ValueError("missing or duplicate regression shard")
    known = reports[0]
    covered = set()
    for report in reports:
        chosen = set(report["selected"])
        if (
            report["count"] != count
            or report["collected"] != known["collected"]
            or report["collection_digest"] != known["collection_digest"]
            or len(chosen) != len(report["selected"])
            or covered.intersection(chosen)
            or chosen != set(report["executed"])
        ):
            raise ValueError("regression shard has inconsistent or incomplete execution")
        covered.update(chosen)
    if not covered or len(covered) != known["collected"] or fingerprint(covered) != known["collection_digest"]:
        raise ValueError("regression shards did not cover the full collection")
    return len(covered), all(report["exitstatus"] == 0 for report in reports)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("count", type=int)
    args = parser.parse_args()
    try:
        total, passed = verify(args.reports, args.count)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(f"Coverage verified for {total} tests across {args.count} shards.")
    raise SystemExit(0 if passed else 1)
