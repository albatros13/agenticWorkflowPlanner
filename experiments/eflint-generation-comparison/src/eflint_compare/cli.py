from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .models import load_cases
from .providers import APIProvider, FixtureProvider
from .runner import Config, run, summary_table


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare JSON-first and direct eFLINT generation.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List the bundled policy cases.")
    demo = commands.add_parser("demo", help="Offline fixture smoke check; no model or API calls.")
    live = commands.add_parser("run", help="Paired live model benchmark.")
    for command in (demo, live):
        command.add_argument("--out", type=Path, required=True, help="New or empty results directory.")
        command.add_argument("--cases", nargs="+", help="Case IDs (default: all).")
        command.add_argument("--repeats", type=int, default=1)
        command.add_argument("--max-repairs", type=int, default=2)
        command.add_argument("--max-tokens", type=int, default=4096)
        command.add_argument("--order-seed", type=int, default=42, help="Scheduling seed; does not seed the model.")
        command.add_argument("--json-mode", choices=("tool", "text"), default="tool")
    live.add_argument("--provider", choices=("openai", "anthropic"), required=True)
    live.add_argument("--model", required=True, help="Explicit model ID from your provider.")
    live.add_argument("--cases-dir", type=Path, help="Directory of custom case JSON files.")
    live.add_argument("--base-url", help="API base URL including /v1, for a compatible endpoint.")
    live.add_argument("--temperature", type=float, help="Omitted by default for model compatibility.")
    live.add_argument("--timeout", type=float, default=120, help="Timeout per API request in seconds.")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            for case in load_cases():
                print(f"{case.id}: {case.title} ({len(case.repair_scenarios)} development, {len(case.test_scenarios)} held-out)")
            return 0
        cases = load_cases(getattr(args, "cases_dir", None), args.cases)
        config = Config(args.repeats, args.max_repairs, args.max_tokens, args.order_seed, args.json_mode)
        if args.command == "demo":
            provider = FixtureProvider()
        else:
            if args.timeout <= 0:
                raise ValueError("timeout must be positive")
            provider = APIProvider(args.provider, args.model, base_url=args.base_url,
                                   temperature=args.temperature, timeout=args.timeout)
        report = run(provider, cases, config, args.out, progress=lambda message: print(message, flush=True))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        print("Interrupted; completed results remain in the output directory.", file=sys.stderr)
        return 130
    print(summary_table(report))
    print(f"Results: {args.out.resolve()}")
    if any(r["infrastructure_error"] for r in report["runs"]):
        return 2
    if args.command == "demo" and not all(r["final_pass"] for r in report["runs"]):
        return 1
    return 0
