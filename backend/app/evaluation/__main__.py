import argparse
import asyncio

from app.evaluation.runner import format_results, run_all


async def main():
    parser = argparse.ArgumentParser(prog="python -m app.evaluation", description="Run the agent scenario evaluation.")
    parser.add_argument("--mode", choices=["simulated", "live"], default="simulated")
    parser.add_argument("--model", help="model id for live mode, for example one listed at /models")
    parser.add_argument("--runs", type=int, default=3, help="runs per scenario in live mode")
    args = parser.parse_args()

    if args.mode == "simulated":
        print("Simulated evaluation (scripted model, no API calls)\n")
        print(format_results(await run_all(), show_latency=False))
        return

    if not args.model:
        parser.error("--model is required in live mode")

    from app.providers.registry import get_provider

    provider = await get_provider(args.model)
    print(f"Live evaluation: {args.model}, {args.runs} runs per scenario\n")
    print(format_results(await run_all(provider, args.runs), show_latency=True))


if __name__ == "__main__":
    asyncio.run(main())