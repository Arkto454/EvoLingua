"""Compare released translation prompts and measure local exact-cache token savings."""

import argparse
import csv
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
BASELINE = "5665a7fec790c13fce2d08b59c751f97114b9ccc"
BASE_URL = "https://api.deepseek.com"
TARGET = "简体中文"
REQUEST_OPTIONS = {"stream": False, "max_tokens": 4096, "extra_body": {"thinking": {"type": "disabled"}}}
VARIANTS = ("legacy", "current", "current_context")
CATEGORIES = ("ordinary", "technical", "selection", "structure")
TOKEN_FIELDS = (
    "prompt_tokens", "completion_tokens", "total_tokens",
    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
)
SCORE_FIELDS = ("pair_id", "left_score", "right_score", "left_error", "right_error", "notes")

# Support direct execution as python tests/benchmark_translation.py.
sys.path.insert(0, str(ROOT))


def read_samples(path):
    samples = {}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{path.name}:{number}: {error.msg}") from None
        if not isinstance(case, dict):
            raise ValueError(f"{path.name}:{number}: expected a JSON object")
        name = case.get("id")
        text = case.get("text")
        context = case.get("context", "")
        url = case.get("url")
        checks = case.get("checks")
        category = case.get("category")
        valid = (
            isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name)
            and name not in samples and category in CATEGORIES
            and isinstance(text, str) and text.strip() and len(text) <= 5000
            and isinstance(context, str) and len(context) <= 5000
            and isinstance(url, str) and urlsplit(url).scheme in ("https", "http") and urlsplit(url).hostname
            and isinstance(checks, list) and checks and all(isinstance(check, str) and check.strip() for check in checks)
        )
        if not valid:
            raise ValueError(f"{path.name}:{number}: invalid sample (see the README schema)")
        samples[name] = {
            "id": name, "category": category, "url": url, "text": text.strip(),
            "context": context.strip(), "checks": checks,
        }
    if not samples:
        raise ValueError("The sample file is empty.")
    return samples


def legacy_prompt():
    old_core = subprocess.run(
        ["git", "show", f"{BASELINE}:core.js"],
        cwd=ROOT, capture_output=True, check=True,
    ).stdout
    module_runner = """
        const bytes = [];
        for await (const chunk of process.stdin) bytes.push(chunk);
        const url = 'data:text/javascript;base64,' + Buffer.concat(bytes).toString('base64');
        const baseline = await import(url);
        process.stdout.write(baseline.prompt({target:process.argv[1]}));
    """
    return subprocess.run(
        ["node", "--input-type=module", "-e", module_runner, TARGET],
        cwd=ROOT, input=old_core, capture_output=True, check=True,
    ).stdout.decode("utf-8")


def message_variants(samples):
    from backend.translator import build_messages

    old = legacy_prompt()
    messages = {}
    for index, sample in enumerate(samples.values()):
        name, text = sample["id"], sample["text"]
        cases = {
            "legacy": [{"role": "system", "content": old}, {"role": "user", "content": text}],
            "current": build_messages(text, TARGET),
        }
        order = ("legacy", "current") if index % 2 == 0 else ("current", "legacy")
        if sample["context"]:
            cases["current_context"] = build_messages(
                text, TARGET, context=sample["context"], selection=sample["category"] == "selection",
            )
            order = (*order, "current_context") if index % 2 == 0 else ("current_context", *order)
        for variant in order:
            messages[f"{name}/{variant}"] = cases[variant]
    return messages


def write_json(path, payload):
    # The caller holds the run lock. Replace the previous complete checkpoint.
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


@contextmanager
def output_lock(path):
    path.mkdir(parents=True, exist_ok=True)
    lock = path / ".benchmark.lock"
    try:
        with lock.open("x", encoding="utf-8") as file:
            file.write(f"{os.getpid()}\n")
    except FileExistsError:
        raise ValueError(f"{path} is locked. Clear the lock only after the benchmark process exits.") from None
    try:
        yield
    finally:
        lock.unlink()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


class DeepSeek:
    """Only the benchmark retains the API usage; application adapters stay unchanged."""

    def __init__(self, model):
        from openai import OpenAI

        key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise ValueError("Set DEEPSEEK_API_KEY before starting a live run.")
        self.model = model
        self.client = OpenAI(api_key=key, base_url=BASE_URL, timeout=25.0, max_retries=0)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def generate(self, messages):
        from openai import APIError

        started = perf_counter()
        record = {"translation": None, "usage": None, "error": None}
        try:
            response = self.client.chat.completions.create(
                model=self.model, messages=messages, **REQUEST_OPTIONS,
            )
        except APIError as error:
            record["error"] = type(error).__name__
            record["http_status"] = getattr(error, "status_code", None)
        else:
            if response.usage is not None:
                raw = response.usage.model_dump()
                record["usage"] = {key: raw.get(key) for key in TOKEN_FIELDS}
                details = raw.get("prompt_tokens_details") or {}
                if record["usage"]["prompt_cache_hit_tokens"] is None:
                    record["usage"]["prompt_cache_hit_tokens"] = details.get("cached_tokens")
            record["model_reported"] = response.model
            record["request_id"] = response.id
            if not response.choices:
                record["error"] = "no_choice"
            else:
                choice = response.choices[0]
                record["finish_reason"] = choice.finish_reason
                text = choice.message.content
                if choice.finish_reason == "length":
                    record["error"] = "truncated"
                elif isinstance(text, str) and text.strip():
                    record["translation"] = text.strip()
                else:
                    record["error"] = "empty_translation"
        record["elapsed_ms"] = round((perf_counter() - started) * 1000)
        return record


def token_totals(attempts):
    known = Counter()
    unknown = Counter()
    for call in attempts:
        usage = call["usage"] or {}
        for key in TOKEN_FIELDS:
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                known[key] += value
            else:
                unknown[key] += 1
    return {
        "calls": len(attempts),
        "known_tokens": {key: known[key] for key in TOKEN_FIELDS},
        "unknown_counts": {key: unknown[key] for key in TOKEN_FIELDS},
    }


def code_block(text):
    width = 1 + max((len(match) for match in re.findall(r"`+", text)), default=2)
    fence = "`" * max(3, width)
    return f"{fence}text\n{text}\n{fence}"


def make_review(path, samples, attempts):
    pairs = []
    for sample in samples.values():
        name = sample["id"]
        pairs.append((name, "version", "legacy", "current"))
        if sample["context"]:
            pairs.append((name, "context", "current", "current_context"))
    randomizer = random.Random(5665)
    randomizer.shuffle(pairs)
    lines = [
        "# 翻译质量盲评",
        "",
        "每侧总分 0–4。原意准确与完整 0–2，语言是否自然 0–1，"
        "代码、数字及要求的结构是否保留 0–1。存在样本关键错误时将 error 填为 1，否则填 0。",
        "上下文供评审理解原文，只检查待译原文对应的内容。",
        "",
    ]
    mapping = {}
    for index, (name, comparison, reference, candidate) in enumerate(pairs, 1):
        label = f"P{index:02}"
        order = [reference, candidate]
        randomizer.shuffle(order)
        mapping[label] = {
            "sample": name, "comparison": comparison, "category": samples[name]["category"],
            "candidate_side": "left" if order[0] == candidate else "right",
        }
        sample = samples[name]
        lines += [
            f"## {label} · {sample['category']}",
            "",
            f"[原文来源]({sample['url']})",
            "",
            "**原文**",
            code_block(sample["text"]),
            "",
        ]
        if sample["context"]:
            lines += ["**网页上下文**", code_block(sample["context"]), ""]
        lines += ["**判分要点**", *[f"- {check}" for check in sample["checks"]], ""]
        for side, variant in zip(("左", "右"), order):
            lines += [f"**译文{side}**", code_block(attempts[f"{name}/{variant}"][-1]["translation"]), ""]
    (path / "review.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(path / "blind_key.json", mapping)
    with (path / "scores.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=SCORE_FIELDS)
        writer.writeheader()
        writer.writerows({"pair_id": pair} for pair in mapping)


def run_quality(args):
    samples = read_samples(args.samples)
    messages = message_variants(samples)
    plan = {
        "samples": len(samples), "categories": dict(Counter(s["category"] for s in samples.values())),
        "with_context": sum(bool(s["context"]) for s in samples.values()), "model_calls": len(messages),
        "variant_calls": dict(Counter(key.rsplit("/", 1)[1] for key in messages)),
    }
    if args.dry_run:
        print_json(plan)
        return
    config = {
        "baseline": BASELINE, "model": args.model, "target": TARGET, "base_url": BASE_URL,
        "sample_fingerprint": digest(list(samples.values())), "message_fingerprint": digest(messages),
        "request_options": REQUEST_OPTIONS,
    }
    with output_lock(args.out):
        checkpoint = args.out / "quality.json"
        data = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {
            "config": config, "plan": plan, "attempts": {},
            "current_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                             capture_output=True, text=True, check=True).stdout.strip(),
        }
        if data["config"] != config:
            raise ValueError("The input samples, prompt messages or model changed. Use a new output directory.")
        attempts = data["attempts"]
        pending = [key for key in messages if not attempts.get(key) or attempts[key][-1]["error"]]
        if pending:
            with DeepSeek(args.model) as provider:
                for key in pending:
                    result = provider.generate(messages[key])
                    attempts.setdefault(key, []).append(result)
                    write_json(checkpoint, data)
                    print(f"{key} {'ok' if result['error'] is None else result['error']}", flush=True)
        remaining = [key for key in messages if attempts[key][-1]["error"]]
        if remaining:
            raise ValueError(f"{len(remaining)} calls did not produce a usable translation. Rerun to retry only failed calls.")
        if not (args.out / "scores.csv").exists():
            make_review(args.out, samples, attempts)
        print(f"Blind review: {args.out / 'review.md'}")


def read_scores(path, mapping):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    scores = {}
    for row in rows:
        pair = row.get("pair_id")
        if pair not in mapping or pair in scores:
            raise ValueError(f"Unknown or duplicate review pair {pair}.")
        try:
            left, right, left_error, right_error = (int(row[field]) for field in SCORE_FIELDS[1:5])
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"Complete the four score fields for {pair}.") from None
        if not (0 <= left <= 4 and 0 <= right <= 4 and left_error in (0, 1) and right_error in (0, 1)):
            raise ValueError(f"Scores for {pair} must be 0–4 and error flags must be 0 or 1.")
        meta = mapping[pair]
        result = (right, left, right_error, left_error)
        if meta["candidate_side"] == "right":
            result = (left, right, left_error, right_error)
        scores[pair] = {"group": meta["comparison"], "category": meta["category"], "result": result}
    if set(scores) != set(mapping):
        raise ValueError("Some review pairs are missing.")
    return scores.values()


def quality_stats(pairs):
    comparisons = len(pairs)
    differences = [candidate - reference for reference, candidate, _, _ in pairs]
    previous_errors = sum(base_error for _, _, base_error, _ in pairs)
    fixed = sum(base_error and not new_error for _, _, base_error, new_error in pairs)
    introduced = sum(new_error and not base_error for _, _, base_error, new_error in pairs)
    return {
        "n": comparisons,
        "reference_q": round(sum(base for base, _, _, _ in pairs) / comparisons, 3),
        "candidate_q": round(sum(new for _, new, _, _ in pairs) / comparisons, 3),
        "delta_q": round(sum(differences) / comparisons, 3),
        "wins": sum(delta > 0 for delta in differences),
        "ties": differences.count(0),
        "losses": sum(delta < 0 for delta in differences),
        "old_errors": previous_errors, "errors_fixed": fixed,
        "new_errors": introduced, "old_correct": comparisons - previous_errors,
        "old_error_recovery_rate": fixed / previous_errors if previous_errors else None,
        "new_error_rate": introduced / (comparisons - previous_errors) if comparisons > previous_errors else None,
    }


def run_report(args):
    with output_lock(args.out):
        data = json.loads((args.out / "quality.json").read_text(encoding="utf-8"))
        mapping = json.loads((args.out / "blind_key.json").read_text(encoding="utf-8"))
        classifications = defaultdict(list)
        for row in read_scores(args.out / "scores.csv", mapping):
            classifications[row["group"]].append(row["result"])
            classifications[f'{row["group"]}/{row["category"]}'].append(row["result"])
        report = {
            "quality": {group: quality_stats(results) for group, results in sorted(classifications.items())},
            "tokens": {
                variant: token_totals([attempt for key, records in data["attempts"].items()
                                       if key.rsplit("/", 1)[1] == variant for attempt in records])
                for variant in VARIANTS
            },
        }
        write_json(args.out / "report.json", report)
    print_json(report)


def run_cache_group(samples, sequence, provider, enabled):
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from backend import service
    from backend.cache import SQLiteCache

    outcomes = []
    calls = []
    active_sample = None

    def complete(messages):
        result = provider.generate(messages)
        calls.append({"sample": active_sample, **result})
        if result["error"]:
            raise ValueError(result["error"])
        return result["translation"]

    with tempfile.TemporaryDirectory(prefix="evolingua-cost-") as directory:
        store = SQLiteCache(Path(directory) / "cache.sqlite3")
        with patch.object(service, "cache", store), patch.object(service, "make_completer", return_value=complete):
            with TestClient(service.app, base_url=service.LOCAL_ORIGIN) as client:
                store.set_enabled(enabled)
                for active_sample in sequence:
                    sample = samples[active_sample]
                    before = len(calls)
                    started = perf_counter()
                    response = client.post("/translate", headers={"Origin": service.LOCAL_ORIGIN}, json={
                        "api_type": "openai", "base_url": BASE_URL, "model": provider.model,
                        "api_key": "benchmark-in-process", "target": TARGET, "operation": "translate",
                        "page_scope": sample["url"], "text": sample["text"], "context": sample["context"],
                    })
                    source = response.json().get("source")
                    upstream_calls = len(calls) - before
                    cache_verified = source == "cache" and upstream_calls == 0 and enabled
                    model_verified = source == "model" and upstream_calls == 1
                    outcomes.append({
                        "sample": active_sample, "status": response.status_code, "source": source,
                        "upstream_calls": upstream_calls, "verified": cache_verified or model_verified,
                        "elapsed_ms": round((perf_counter() - started) * 1000),
                    })
    return {
        "requests": outcomes, "upstream": calls, "tokens": token_totals(calls),
        "cache_hits": sum(row["source"] == "cache" and row["verified"] for row in outcomes),
    }


def run_cost(args):
    samples = read_samples(args.samples)
    sequence = [line.strip() for line in args.sequence.read_text(encoding="utf-8-sig").splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
    if not sequence or set(sequence) - samples.keys():
        raise ValueError("The sequence must contain one known sample ID per line.")
    if args.dry_run:
        print_json({"requests_per_group": len(sequence), "repeated_ids": len(sequence) - len(set(sequence)),
                    "groups": ["no_cache", "exact_cache"], "model": args.model})
        return
    with output_lock(args.out):
        path = args.out / "cost.json"
        if path.exists():
            raise ValueError("This directory already contains a cost report. Use a new directory for a fresh run.")
        with DeepSeek(args.model) as provider:
            plain = run_cache_group(samples, sequence, provider, False)
            exact = run_cache_group(samples, sequence, provider, True)
        complete = all(row["status"] == 200 and row["verified"]
                       for group in (plain, exact) for row in group["requests"])
        all_reported = all(group["tokens"]["unknown_counts"]["total_tokens"] == 0 for group in (plain, exact))
        uncached = plain["tokens"]["known_tokens"]["total_tokens"]
        cached = exact["tokens"]["known_tokens"]["total_tokens"]
        report = {
            "model": args.model, "target": TARGET, "sequence": sequence,
            "sample_fingerprint": digest(list(samples.values())),
            "request_options": REQUEST_OPTIONS,
            "no_cache": plain, "exact_cache": exact,
            "exact_cache_tsr": (uncached - cached) / uncached if complete and all_reported and uncached else None,
        }
        write_json(path, report)
        print_json({
            "report": str(path), "requests_per_group": len(sequence), "exact_hits": exact["cache_hits"],
            "known_no_cache_tokens": uncached, "known_exact_tokens": cached,
            "exact_cache_tsr": report["exact_cache_tsr"],
        })
        if not complete or not all_reported:
            raise ValueError("Some translations failed or lacked usage. The report preserves observed data.")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, handler, help_text in (
        ("quality", run_quality, "compare both prompts and produce a blind review"),
        ("cost", run_cost, "replay no-cache and exact-cache requests against temporary SQLite"),
    ):
        mode = commands.add_parser(name, help=help_text)
        mode.set_defaults(handler=handler)
        mode.add_argument("--samples", type=Path, required=True, help="UTF-8 JSON Lines sample file")
        mode.add_argument("--out", type=Path, required=True, help="directory for benchmark output")
        mode.add_argument("--model", default="deepseek-flash")
        mode.add_argument("--dry-run", action="store_true", help="validate inputs and print the plan without calls or files")
        if name == "cost":
            mode.add_argument("--sequence", type=Path, required=True, help="one sample ID per line, repeats allowed")
    report = commands.add_parser("report", help="unblind the completed scores.csv and summarize outcomes")
    report.set_defaults(handler=run_report)
    report.add_argument("--out", type=Path, required=True, help="the completed quality run directory")
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        args.handler(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"Benchmark: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
