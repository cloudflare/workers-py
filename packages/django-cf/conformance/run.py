#!/usr/bin/env python3
"""Score django-cf's D1 backend against Django's own test suite; see conformance/README.md."""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
# gis needs SpatiaLite; the other two are fixtures Django's own runner skips (SUBDIRS_TO_SKIP).
EXCLUDED_LABELS = {"gis_tests", "import_error_package", "test_runner_apps"}


def discover_labels(django_src):
    tests = Path(django_src) / "tests"
    return sorted(
        p.name
        for p in tests.iterdir()
        if (p / "__init__.py").exists() and p.name not in EXCLUDED_LABELS
    )


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def start_bridge(port):
    proc = subprocess.Popen(
        ["node", str(HERE / "bridge" / "serve.mjs"), str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    line = proc.stdout.readline()
    if "listening" not in line:
        kill_group(proc)
        raise RuntimeError(f"bridge failed to start: {line}{proc.stdout.read()}")
    return proc


def run_label(label, args, out_dir):
    result_file = out_dir / f"{label}.json"
    result_file.unlink(missing_ok=True)
    port = free_port()
    bridge = start_bridge(port)
    env = {
        **os.environ,
        "DJANGO_SRC": args.django,
        "D1_SETTINGS": args.settings,
        "D1_BRIDGE_PORT": str(port),
        "D1_RESULT_FILE": str(result_file),
    }
    started = time.monotonic()
    status = "done"
    with open(out_dir / f"{label}.log", "w") as log:
        tests = subprocess.Popen(
            [str(HERE / "runtests.sh"), label],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            tests.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            status = "timeout"
        finally:
            kill_group(tests)
            kill_group(bridge)
    outcome = {"passed": 0, "skipped": 0, "expected_failures": 0, "bad": {}}
    if result_file.exists():
        outcome = json.loads(result_file.read_text())
    elif status == "done":
        status = "crashed"
    outcome.update(
        label=label, status=status, seconds=round(time.monotonic() - started, 1)
    )
    print(
        f"{label:<40} {status:<8} passed={outcome['passed']:<5} bad={len(outcome['bad']):<5} "
        f"skipped={outcome['skipped']:<4} {outcome['seconds']}s",
        flush=True,
    )
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "labels",
        nargs="*",
        help="Django test labels (default: every top-level test package)",
    )
    parser.add_argument(
        "--django",
        default=os.environ.get("DJANGO_SRC"),
        help="path to a Django checkout",
    )
    parser.add_argument(
        "--name",
        default="run",
        help="results are written to conformance/results/<name>/",
    )
    parser.add_argument(
        "--settings", default="test_d1", help="settings module in conformance/settings/"
    )
    parser.add_argument("-j", "--jobs", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=900, help="seconds per label")
    args = parser.parse_args()
    if not args.django:
        parser.error("--django or DJANGO_SRC is required")

    labels = args.labels or discover_labels(args.django)
    out_dir = HERE / "results" / args.name
    out_dir.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        outcomes = list(pool.map(lambda label: run_label(label, args, out_dir), labels))

    summary = {
        "score": sum(o["passed"] for o in outcomes),
        "bad": sum(len(o["bad"]) for o in outcomes),
        "skipped": sum(o["skipped"] for o in outcomes),
        "incomplete": {
            o["label"]: o["status"] for o in outcomes if o["status"] != "done"
        },
        "labels": {
            o["label"]: {k: o[k] for k in ("passed", "skipped", "status", "seconds")}
            | {"bad": len(o["bad"])}
            for o in outcomes
        },
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    print(
        f"\nbad={summary['bad']} skipped={summary['skipped']} incomplete={summary['incomplete']}"
    )
    print(f"SCORE: {summary['score']}")


if __name__ == "__main__":
    sys.exit(main())
