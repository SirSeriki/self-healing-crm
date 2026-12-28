import argparse
import csv
import os
import sys
import tomllib
from collections import Counter
from datetime import UTC, datetime

from . import demo, engine
from .clients import Clay, HubSpot
from .http import ApiError
from .rules import Policy


def load_policy(path: str) -> Policy:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return Policy(**{**raw, "refreshable": tuple(raw["refreshable"])})


def env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Set {name} first. See .env.example.")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="crmheal", description="Keep HubSpot contacts fresh through Clay."
    )
    parser.add_argument("--config", default="config.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run the whole loop offline on made-up data")
    sub.add_parser("setup", help="create the four contact properties")
    refresh = sub.add_parser("refresh", help="label contacts and send stale ones to Clay")
    apply = sub.add_parser("apply", help="write a Clay table export back to HubSpot")
    apply.add_argument("csv_file")
    for command in (refresh, apply):
        command.add_argument(
            "--commit", action="store_true", help="without this, nothing is written"
        )
    args = parser.parse_args(argv)
    policy = load_policy(args.config)

    if args.command == "demo":
        demo.run(policy)
        return

    hubspot = HubSpot(env("HUBSPOT_TOKEN"))
    today = datetime.now(UTC).date()
    try:
        if args.command == "setup":
            print("Created:", ", ".join(hubspot.ensure_properties()) or "nothing, all present")
        elif args.command == "refresh":
            clay = None
            if args.commit:
                clay = Clay(env("CLAY_WEBHOOK_URL"), os.environ.get("CLAY_WEBHOOK_TOKEN", ""))
            plan = engine.refresh(hubspot, clay, policy, today, args.commit)
            print("Status changes:", dict(Counter(plan.status_changes.values())) or "none")
            print(f"{'Sent' if args.commit else 'Would send'} to Clay: {len(plan.to_refresh)}")
            print(f"Stale but over this run's limit: {plan.over_budget}")
            print(f"Already waiting on Clay: {plan.waiting}")
        else:
            with open(args.csv_file, newline="", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            result = engine.apply_results(hubspot, rows, policy, today, args.commit)
            print(f"{'Healed' if args.commit else 'Would heal'}: {result['healed']}")
            print(f"Clay found nothing: {result['not_found']}")
            print(f"Not in HubSpot: {result['unknown']}")
        if getattr(args, "commit", True) is False:
            print("Dry run. Add --commit to write.")
    except ApiError as err:
        sys.exit(f"Stopped: {err}")


if __name__ == "__main__":
    main()
