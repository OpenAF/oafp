#!/usr/bin/env python3
"""Compare oafp entrypoints without retaining their output in the benchmark process.

Run after building, e.g. python3 src/tests/benchmark.py --baseline /tmp/baseline.js.
RSS is sampled with ps; use --latency-only for startup measurements without sampling.
Use --archive with two standalone builds to reproduce load("...::js/oafp.js").
Use --jar with a rebuilt openaf.jar to exercise the bundled processor directly.
Use --precompile to compare a cold loadCompiled() with subsequent fresh processes.
Use --no-libs to exclude OAFP_LIBS and OAF_FLAGS (including OAFP.libs).
Fixtures and diagnostics live in an automatically removed temporary directory.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import statistics
import subprocess
import tempfile
import threading
import sys
import time
import zipfile


def measure(command, stdin, rows, sample_rss, slow, env, cwd=None):
    with tempfile.TemporaryFile() as errors:
        start = time.monotonic()
        with open(stdin, "rb") if stdin else open(os.devnull, "rb") as input_file:
            proc = subprocess.Popen(command, stdin=input_file, stdout=subprocess.PIPE, stderr=errors,
                                    env=env, cwd=cwd, start_new_session=True)
            state = {"first": None, "sha256": hashlib.sha256(), "bytes": 0}

            def consume():
                chunk = proc.stdout.read(1)
                if chunk:
                    state["first"] = time.monotonic() - start
                while chunk:
                    state["sha256"].update(chunk)
                    state["bytes"] += len(chunk)
                    if slow:
                        time.sleep(slow)
                    chunk = proc.stdout.read(65536)
                proc.stdout.close()

            reader = threading.Thread(target=consume)
            reader.start()
            peak = 0
            try:
                while proc.poll() is None:
                    if sample_rss:
                        try:
                            result = subprocess.run(["ps", "-axo", "pgid=,rss="], capture_output=True, text=True)
                            # Launchers often fork Java: measure the entire owned process group.
                            rss = sum(int(fields[1]) for line in result.stdout.splitlines()
                                      if len(fields := line.split()) == 2 and int(fields[0]) == proc.pid)
                            peak = max(peak, rss)
                        except OSError:
                            sample_rss = False
                            print("RSS sampling unavailable in this environment", file=sys.stderr)
                    if time.monotonic() - start > 180:
                        os.killpg(proc.pid, signal.SIGKILL)
                        reader.join()
                        raise TimeoutError("Benchmark exceeded 180 seconds")
                    time.sleep(0.01 if not sample_rss else 0.05)
            except BaseException:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                reader.join()
                raise
            reader.join()
            elapsed = time.monotonic() - start
        errors.seek(0)
        diagnostic = errors.read().decode(errors="replace")
    # Some OpenAF launchers return zero for uncaught script exceptions.
    if proc.returncode or "Error" in diagnostic or "Exception" in diagnostic:
        raise RuntimeError(f"Benchmark failed ({proc.returncode}): {diagnostic[:2000]}")
    return {"seconds": elapsed, "first_output_seconds": state["first"], "peak_rss_kib": peak or None,
            "rows_per_second": rows / elapsed if rows else None, "output_bytes": state["bytes"],
            "sha256": state["sha256"].hexdigest()}


def precompiled_command(oaf, script, directory, env):
    # Never populate or invalidate a developer's real .openaf_precompiled directory.
    directory.mkdir()
    local = directory / "oafp.js"
    shutil.copyfile(script, local)
    command = [oaf, "-c", 'if (!loadCompiled(' + json.dumps(str(local)) + ')) throw Error("loadCompiled failed")']
    probe = command + ["-e", "data={} in=json out=json"]
    cold = measure(probe, None, 0, False, 0, env)
    cache = directory / ".openaf_precompiled" / "oafp_js.jar"
    if not cache.is_file():
        raise RuntimeError("Expected a JAR-based OpenAF precompile cache")
    stamp = cache.stat().st_mtime_ns
    warm = measure(probe, None, 0, False, 0, env)
    if cache.stat().st_mtime_ns != stamp or cold["sha256"] != warm["sha256"] or not cold["output_bytes"]:
        raise RuntimeError("Repeated loadCompiled rebuilt the JAR or changed the output")
    print(json.dumps({"entrypoint": directory.name, "cold_compile": cold, "cached_load": warm,
                      "cache_bytes": cache.stat().st_size}), flush=True)
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oaf", default=shutil.which("oaf"))
    parser.add_argument("--script", type=Path, default=Path(__file__).resolve().parents[1] / "oafp.js")
    parser.add_argument("--baseline", type=Path, help="Previous script, or previous openaf.jar with --jar")
    parser.add_argument("--rows", type=int, nargs="+", default=[10000, 100000])
    parser.add_argument("--fields", type=int, default=0, help="Additional nested keys per record for CPU-heavy sorting tests")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--case", help="Only run cases whose names contain this text")
    parser.add_argument("--latency-only", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--jar", type=Path, help="Run the processor bundled in this OpenAF JAR using java")
    mode.add_argument("--archive", action="store_true", help="Load each standalone script from a temporary archive")
    mode.add_argument("--precompile", action="store_true", help="Verify and benchmark OpenAF's local JAR cache")
    parser.add_argument("--no-libs", action="store_true", help="Remove OAFP_LIBS and OAF_FLAGS in benchmark processes")
    parser.add_argument("--slow-consumer-ms", type=float, default=0)
    args = parser.parse_args()
    if not args.jar and not args.oaf:
        parser.error("Provide --oaf or --jar")
    if args.repeat < 1 or args.fields < 0 or any(n < 1 for n in args.rows):
        parser.error("Row counts and repeat count must be positive and fields nonnegative")
    scripts = [("current", args.jar or args.script)]
    if args.baseline:
        scripts.insert(0, ("baseline", args.baseline))
    env = os.environ.copy()
    if args.no_libs:
        env.pop("OAFP_LIBS", None)
        env.pop("OAF_FLAGS", None)
    report = []
    with tempfile.TemporaryDirectory(prefix="oafp-benchmark-") as directory:
        root = Path(directory)
        commands = {}
        for label, script in scripts:
            if args.jar:
                commands[label] = ["java", "--enable-native-access=ALL-UNNAMED", "-jar", str(script.resolve()),
                                   "-c", 'load(getOpenAFJar()+"::js/oafp.js")']
            elif args.precompile:
                commands[label] = precompiled_command(args.oaf, script, root / label, env)
            elif args.archive:
                archive = root / (label + ".zip")
                with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                    bundle.write(script, "js/oafp.js")
                commands[label] = [args.oaf, "-c", "load(" + json.dumps(str(archive) + "::js/oafp.js") + ")"]
            else:
                commands[label] = [args.oaf, "-f", str(script.resolve())]
        tiny = root / "tiny.json"
        tiny.write_text('{"a":1}\n')
        cases = [("tiny-json", "data={} in=json out=json", None, 0),
                 ("tiny-raw", "data=hello in=raw out=raw", None, 0),
                 ("tiny-stdin", "out=json", tiny, 0),
                 ("tiny-default", "", tiny, 0),
                 ("help", "help=usage out=raw", None, 0)]
        if not args.latency_only:
            for count in args.rows:
                ndjson, array, csv, lines = [root / f"{count}.{ext}" for ext in ("ndjson", "json", "csv", "txt")]
                with ndjson.open("w") as nf, array.open("w") as af, csv.open("w") as cf, lines.open("w") as lf:
                    af.write("[")
                    cf.write("id,text\n")
                    for i in range(count):
                        value = {"id": i, "text": "x" * 128}
                        if args.fields:
                            value["values"] = {f"key{k}": i + k for k in reversed(range(args.fields))}
                        record = json.dumps(value, separators=(",", ":"))
                        nf.write(record + "\n")
                        af.write(("," if i else "") + record)
                        cf.write(f"{i}," + "x" * 128 + "\n")
                        lf.write("x" * 128 + "\n")
                    af.write("]")
                for mode in ("false", "auto", "true"):
                    cases.append((f"ndjson-{count}-{mode}", f"file={ndjson} in=ndjson out=json parallel={mode}", None, count))
                    cases.append((f"json-stream-{count}-{mode}", f"file={array} in=json stream=true out=json parallel={mode}", None, count))
                    cases.append((f"sortkeys-{count}-{mode}", f"file={array} in=json sortmapkeys=true out=json parallel={mode}", None, count))
                cases.extend([(f"stdin-{count}", "in=ndjson out=json parallel=false", ndjson, count),
                              (f"json-document-{count}", f"file={array} in=json out=json", None, count),
                              (f"csv-{count}", f"file={csv} in=csv out=json", None, count),
                              (f"lines-{count}", f"file={lines} in=lines out=json", None, count)])
        for case, expression, stdin, count in cases:
            if args.case and args.case not in case:
                continue
            labels = [key for key in commands if key != "baseline" or not case.startswith("json-stream-")]
            samples = {key: [] for key in labels}
            for iteration in range(args.repeat):
                for label in (labels if iteration % 2 == 0 else reversed(labels)):
                    run = measure(commands[label] + ["-e", expression], stdin, count, bool(count),
                                  args.slow_consumer_ms / 1000, env, root if args.archive or args.jar else None)
                    if run["first_output_seconds"] is None:
                        raise RuntimeError(f"No output from {label} on {case}")
                    samples[label].append(run)
            for label, runs in samples.items():
                result = {"case": case, "entrypoint": label, "runs": runs}
                for metric in ("seconds", "first_output_seconds"):
                    values = sorted(r[metric] for r in runs)
                    median = statistics.median(values)
                    result["median_" + metric] = median
                    result["p95_" + metric] = values[math.ceil(0.95 * len(values)) - 1]
                    if label == "current" and "baseline" in samples:
                        before = statistics.median(r[metric] for r in samples["baseline"])
                        result[metric + "_reduction_pct"] = round(100 * (1 - median / before), 2)
                if label == "current" and "baseline" in samples:
                    result["output_matches"] = len({r["sha256"] for group in samples.values() for r in group}) == 1
                report.append(result)
                print(json.dumps(result), flush=True)
    return report


if __name__ == "__main__":
    main()
