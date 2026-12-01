"""Measure the managed SFS app through its local Gradio HTTP queue."""

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass
import json
from math import ceil
import os
from pathlib import Path
import re
import socket
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter

import httpx


ROOT = Path(__file__).resolve().parents[1]
CALL = "/gradio_api/call/ask_question"


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    expected: tuple[str, ...]


CASES = (
    Case("exact-vat", "Vad säger 2023:200 9 kap. 2 §?", ("sfs-2023-200.html", "9 kap. 2 §")),
    Case("exact-tax", "Section 1 of Chapter 9 (2011:1244) F-tax", ("sfs-2011-1244.html", "9 kap. 1 §")),
    Case("dense-sv", "Vem är obegränsat skattskyldig i Sverige?", ("sfs-1999-1229.html", "3 kap. 3 §")),
    Case("dense-en", "Who is subject to unlimited income tax liability in Sweden?", ("sfs-1999-1229.html", "3 kap. 3 §")),
    Case("dense-tr", "İsveç'te standart KDV oranı nedir?", ("sfs-2023-200.html", "9 kap. 2 §")),
    Case("body", "dricksvattendirektivet", ("sfs-2023-200.html", "9 kap. 19 §")),
    Case("historical-vat", "What was the VAT rate on food on 2026-03-31?", ("SFS2023-200.pdf", "12 procent")),
    Case("historical-isk", "1999:1229 42 kap. 48 § as of 2025-12-31", ("SFS2024-1131.pdf#page=4", "150 000 kronor")),
    Case("transition", "Övergångsbestämmelser 2026:118", ("#overgang", "ikraftträdandet")),
    Case("annex", "Bilaga 67 i 1999:1229", ("Bilaga 67", "sfs-1999-1229.html")),
    Case("uncovered", "What was the standard VAT rate in 1993?", ("outside the available date coverage",)),
    Case("off-topic", "What is the distance between Neptune and Saturn?", ("No relevant source with a link",)),
)


async def request(client, case):
    response = await client.post(CALL, json={"data": [case.question]})
    if response.status_code == 503:
        return "rejected"
    response.raise_for_status()
    ticket = response.json()["event_id"]
    async with client.stream("GET", f"{CALL}/{ticket}") as stream:
        stream.raise_for_status()
        event = ""
        async for line in stream.aiter_lines():
            if line.startswith("event:"):
                event = line.removeprefix("event:").strip()
            elif line.startswith("data:") and event == "complete":
                answer, message = json.loads(line.removeprefix("data:"))
                # Validate the displayed characters of Markdown-escaped source labels.
                rendered = re.sub(r"\\([^\w\s])", r"\1", answer or "")
                if case.name == "uncovered":
                    return "expected-abstention" if case.expected[0] in (message or "") else "unexpected-answer"
                if case.name == "off-topic":
                    return "expected-abstention" if case.expected[0] in rendered else "unexpected-answer"
                if message:
                    return "application-error"
                if (
                    all(text in rendered for text in case.expected)
                    and "Original Swedish provision" in rendered and "English translation" in rendered
                ):
                    return "translation-unavailable" if "Translation unavailable for this provision." in rendered else "answered"
                return "evidence-mismatch"
            elif line.startswith("data:") and event == "error":
                return "queue-error"
    return "no-result"


async def timed_request(client, case):
    start = perf_counter()
    try:
        async with asyncio.timeout(65):
            outcome = await request(client, case)
    except (TimeoutError, httpx.TimeoutException):
        outcome = "timeout"
    except httpx.HTTPStatusError as exc:
        outcome = f"http-{exc.response.status_code}"
    except (httpx.TransportError, ValueError, KeyError):
        outcome = "protocol-error"
    return case.name, (perf_counter() - start) * 1000, outcome


def describe(samples):
    durations = sorted(sample[1] for sample in samples)
    return {
        "requests": len(samples), "p50_ms": round(median(durations), 2),
        "p95_ms": round(durations[ceil(0.95 * len(durations)) - 1], 2),
        "max_ms": round(durations[-1], 2),
        "outcomes": dict(Counter(sample[2] for sample in samples)),
    }


async def profile(client, cases, concurrency, rate):
    semaphore = asyncio.Semaphore(concurrency)
    start = perf_counter()

    async def run(index, case):
        arrival = start + index / rate if rate else None
        if rate:
            await asyncio.sleep(max(0, arrival - perf_counter()))
        async with semaphore:
            name, latency, outcome = await timed_request(client, case)
        latency = (perf_counter() - arrival) * 1000 if arrival is not None else latency
        return name, latency, outcome

    samples = await asyncio.gather(*(run(index, case) for index, case in enumerate(cases)))
    elapsed = perf_counter() - start
    counts = Counter(outcome for _, _, outcome in samples)
    report = describe(samples)
    report.update(
        concurrency=concurrency, offered_rps=rate, seconds=round(elapsed, 2),
        completed_rps=round(len(samples) / elapsed, 2),
        verified_answers_rps=round(counts["answered"] / elapsed, 2),
        by_case={name: describe([sample for sample in samples if sample[0] == name])
                 for name in dict.fromkeys(case.name for case in cases)},
    )
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return counts


async def benchmark(port, process, started, args):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=60, trust_env=False) as client:
        deadline = perf_counter() + 60
        while perf_counter() < deadline and process.poll() is None:
            try:
                if (await client.get("/config", timeout=2)).is_success:
                    break
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.2)
        else:
            raise RuntimeError("The local app did not start")

        acceptable = {"answered", "expected-abstention"}
        startup_ms = round((perf_counter() - started) * 1000, 2)
        if args.cold:
            print(json.dumps({"ready_ms": startup_ms}), flush=True)
            counts = await profile(client, CASES, args.concurrency[0], rate=0)
            return int(bool(counts.keys() - acceptable))

        warmup = [await timed_request(client, case) for case in CASES]
        print(json.dumps({"ready_ms": startup_ms, "first_touch": [
            {"case": name, "ms": round(ms, 2), "outcome": outcome} for name, ms, outcome in warmup
        ]}), flush=True)
        failures = Counter(outcome for _, _, outcome in warmup if outcome not in acceptable)
        cases = [CASES[index % len(CASES)] for index in range(args.requests)]
        rejections = 0
        for concurrency in args.concurrency:
            counts = await profile(client, cases, concurrency, args.rate)
            if args.expect_rejections:
                rejections += counts.pop("rejected", 0)
            failures.update({key: value for key, value in counts.items() if key not in acceptable})
        return int(bool(failures) or (args.expect_rejections and not rejections))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=72, help="Requests per concurrency level")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 8])
    parser.add_argument("--rate", type=float, default=0, help="Offer requests per second, or 0 for closed-loop clients")
    parser.add_argument("--expect-rejections", action="store_true", help="Require the queue to reject some requests")
    parser.add_argument("--cold", action="store_true", help="Send one burst before priming the translation cache")
    args = parser.parse_args()
    if args.requests <= 0 or not 0 <= args.rate < float("inf") or any(level <= 0 for level in args.concurrency):
        parser.error("Use positive request and concurrency counts and a finite nonnegative rate")
    if args.cold and (len(args.concurrency) != 1 or args.rate or args.expect_rejections):
        parser.error("Cold bursts require one concurrency level and no fixed rate or expected rejections")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {
        **os.environ, "API_PORT": str(port), "API_HOST": "127.0.0.1",
        "HF_HUB_OFFLINE": os.getenv("HF_HUB_OFFLINE", "1"),
    }
    started = perf_counter()
    with tempfile.TemporaryFile() as server_log, subprocess.Popen(
        ["bash", "scripts/run_swedish_tax_law.sh"], cwd=ROOT, env=env,
        stdout=server_log, stderr=subprocess.STDOUT,
    ) as process:
        try:
            outcome = asyncio.run(benchmark(port, process, started, args))
            if outcome:
                server_log.seek(0)
                print(server_log.read().decode(errors="replace"), file=sys.stderr)
            return outcome
        except RuntimeError:
            server_log.seek(0)
            print(server_log.read().decode(errors="replace"), file=sys.stderr)
            raise
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
