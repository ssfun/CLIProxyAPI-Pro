"""Check generated history cursors against a fresh, isolated Core process."""
import argparse
import base64
import json
from pathlib import Path
import sqlite3
import tempfile
from urllib.parse import urlencode

from run import CoreProcess, PRO_PREFIX, digest, free_port, request, require


def check_history(core, receipt):
    def call(path, body=None, expected=200, **params):
        target = PRO_PREFIX + "/usage/" + path + "?" + urlencode(params)
        status, raw = request(core.port, target, "GET" if body is None else "POST", body)
        require(status == expected, f"{path} {params}: HTTP {status}, {raw[:200]!r}")
        return json.loads(raw)

    def encode(fields):
        return base64.urlsafe_b64encode(json.dumps(fields).encode()).decode().rstrip("=")

    def ids(page):
        return sorted(d["id"] for api in page["apis"].values()
                      for model in api["models"].values() for d in model["details"])

    # Explicit legacy import accepts pre-epoch events. Include ties on both sides of zero.
    times = [0, -1, 1, 0, -1, -2]  # Legacy JSON numbers here are seconds.
    records = [dict(request_id=f"r{i}", event_hash=f"h{i}", timestamp=ts,
                    model="ÉCOLE", provider="demo", auth_index="example")
               for i, ts in enumerate(times)]
    body = "".join(json.dumps(record) + "\n" for record in records)
    require(call("import", body, allow_legacy=1)["added"] == len(times), "import failed")
    require(call("import", body, allow_legacy=1)["added"] == 0, "duplicate events persisted")
    order = sorted(range(1, len(times) + 1), key=lambda i: (times[i-1], i), reverse=True)
    for limit in (1, 2, 3, 5, 50):
        params = dict(direction="before", provider="demo")
        for offset in range(0, len(times), limit):
            page = call("events", limit=limit, **params)
            require(ids(page) == sorted(order[offset:offset+limit]), f"page mismatch: {limit}/{offset}")
            require(page["matched_total"] == len(times), "wrong snapshot count")
            cursor = page.get("next_cursor", "")
            require(bool(cursor) == (offset+limit < len(times)), "wrong cursor termination")
            params = dict(cursor=cursor)
            receipt["pages"] += 1

    for text in ("DEMO", "ÉCOLE", "école", "e\u0301cole", "absent"):
        page = call("events", direction="before", search=text)
        require(len(ids(page)) == (0 if text == "absent" else len(times)), f"search: {text}")
    receipt["searches"] = 5

    for zone in [dict(timezone_offset_minutes=-60), dict(timezone="Etc/GMT+1")]:
        filters = dict(from_ms=1, to_ms=2000, **zone)
        history = call("account", auth_index="example", **filters)["detail"]["history"]
        require([row["bucketStartMs"] for row in history] == [-82800000], "wrong account day")
        for interval, start in [("hour", 0), ("day", -82800000)]:
            items = call("aggregates", interval=interval, **filters)["items"]
            require([row["bucketStartMs"] for row in items] == [start], f"wrong {interval} bucket")
    receipt["bucketChecks"] = 6

    # Include a gap in the ID sequence, a late insert and a range excluding
    # only the newest timestamp. The summary is safe only for the entire dataset.
    prior = call("events", direction="before", limit=1)
    late = json.dumps(dict(records[0], timestamp=0, event_hash="late", request_id="late")) + "\n"
    require(call("import", late, allow_legacy=1)["added"] == 1, "late insert failed")
    previous = call("events", cursor=prior["page_cursor"], limit=50)
    require(previous["matched_total"] == 6 and ids(previous) == sorted(order), "snapshot drift")
    cases = [
        ({}, 7), ({"to_ms": 1000}, 7), ({"to_ms": 999}, 6), ({"from_ms": 1}, 1),
        ({"from_ms": 1000, "to_ms": 1000}, 1), ({"from_ms": 1001}, 0),
        ({"model": "other"}, 0), ({"to_ms": 1000, "status": "failed"}, 0),
    ]
    for filters, expected in cases:
        page = call("events", direction="before", limit=50, **filters)
        require(page.get("matched_total", 0) == len(ids(page)) == expected, f"count: {filters}")
    receipt["countChecks"] = len(cases)

    # A stale persisted summary can have the right latest ID and a wrong total.
    # Edit only this test's offline database. An ordinary restart must preserve cursors.
    old = call("events", direction="before", limit=1)
    core.stop()
    db = sqlite3.connect(core.root / "usage.sqlite")
    try:
        with db:
            require(db.execute("delete from usage_events where id = 1").rowcount == 1,
                    "could not simulate an outdated summary")
    finally:
        db.close()
    core.start()
    repaired = call("events", direction="before", limit=1)
    require(repaired["matched_total"] == 6 and repaired["snapshot_max_id"] == old["snapshot_max_id"],
            "stale total after restart with an unchanged latest ID")
    require(repaired["generation"] > old["generation"], "repair reused the old generation")
    call("events", expected=409, cursor=old["next_cursor"])
    core.stop()
    core.start()
    require(call("events", cursor=repaired["page_cursor"])["matched_total"] == 6,
            "clean restart invalidated a valid snapshot")
    receipt["repairedGeneration"] = repaired["generation"]

    first = call("events", direction="before", limit=1)
    cursor = first["next_cursor"]
    legacy = json.loads(base64.urlsafe_b64decode(cursor + "==="))
    legacy.pop("generation", None)
    require(ids(call("events", cursor=encode(legacy), limit=1)) == [first["snapshot_max_id"]],
            "legacy cursor did not return the late event")
    missing = dict(legacy)
    del missing["before_timestamp_ms"]
    call("events", expected=400, cursor=encode(missing))
    call("events", expected=400, cursor=encode(dict(legacy, before_timestamp_ms=None)))
    reset = call("reset", '{"confirm":true}')
    for stale in (first["page_cursor"], cursor):
        conflict = call("events", expected=409, cursor=stale)
        require(conflict["error"] == "usage_cursor_expired", "missing reload signal")
    for params in (dict(cursor=encode(legacy)), dict(direction="before")):
        page = call("events", **params)
        require(page["generation"] == reset["generation"] and not ids(page)
                and not page.get("matched_total"), "stale total after reset")
    receipt["resetGeneration"] = reset["generation"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    receipt = {"binarySha256": digest(binary), "pages": 0, "passed": False}
    try:
        with tempfile.TemporaryDirectory() as directory:
            core = CoreProcess(binary, Path(directory), free_port())
            try:
                core.start()
                check_history(core, receipt)
            finally:
                core.stop()
        receipt["passed"] = True
    except Exception as error:
        receipt["error"] = str(error)
        raise
    finally:
        args.output.write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt))


if __name__ == "__main__":
    main()
