"""Pure decision logic. No network calls, so every rule is easy to test."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

# Custom contact properties this tool owns.
ENRICHED_ON = "heal_enriched_on"
STATUS = "heal_status"
REQUESTED_ON = "heal_requested_on"
ATTEMPTS = "heal_attempts"

FRESH, AGING, STALE, NEEDS_HUMAN = "fresh", "aging", "stale", "needs_human"

LATE_STAGES = {"salesqualifiedlead": 2, "opportunity": 3}


@dataclass(frozen=True)
class Policy:
    aging_after_days: int
    stale_after_days: int
    max_refreshes_per_run: int
    retry_after_days: int
    max_attempts: int
    refreshable: tuple[str, ...]

    def __post_init__(self):
        if not 0 < self.aging_after_days < self.stale_after_days:
            raise ValueError("aging_after_days must be above 0 and below stale_after_days")
        if min(self.max_refreshes_per_run, self.retry_after_days, self.max_attempts) < 1:
            raise ValueError("limits must be at least 1")


@dataclass(frozen=True)
class Plan:
    status_changes: dict[str, str]  # contact id -> new status
    to_refresh: list[dict]  # contacts to send to Clay, most valuable first
    over_budget: int
    waiting: int


def parse_day(value) -> date | None:
    return datetime.fromisoformat(value).date() if value else None


def classify(props: dict, policy: Policy, today: date) -> str:
    enriched = parse_day(props.get(ENRICHED_ON))
    age = None if enriched is None else (today - enriched).days
    if age is not None and age < policy.aging_after_days:
        return FRESH
    if age is not None and age < policy.stale_after_days:
        return AGING
    # Clay couldn't fix it after several tries. Asking again only burns credits.
    if int(props.get(ATTEMPTS) or 0) >= policy.max_attempts and not is_waiting(
        props, policy, today
    ):
        return NEEDS_HUMAN
    return STALE


def is_waiting(props: dict, policy: Policy, today: date) -> bool:
    asked = parse_day(props.get(REQUESTED_ON))
    return asked is not None and today - asked < timedelta(days=policy.retry_after_days)


def value_score(props: dict) -> int:
    """Rank who gets refreshed first when there are more stale records than budget."""
    open_work = 5 if int(props.get("num_associated_deals") or 0) > 0 else 0
    return open_work + LATE_STAGES.get(props.get("lifecyclestage") or "", 0)


def make_plan(contacts: list[dict], policy: Policy, today: date) -> Plan:
    changes, stale, waiting = {}, [], 0
    for contact in contacts:
        props = contact["properties"]
        status = classify(props, policy, today)
        if status != props.get(STATUS):
            changes[contact["id"]] = status
        if status != STALE or not props.get("email"):
            continue
        if is_waiting(props, policy, today):
            waiting += 1
        else:
            stale.append(contact)
    stale.sort(key=lambda c: (-value_score(c["properties"]), int(c["id"])))
    limit = policy.max_refreshes_per_run
    return Plan(changes, stale[:limit], max(0, len(stale) - limit), waiting)


def merge_refresh(current: dict, returned: dict, policy: Policy, today: date) -> dict:
    """Work out what to write back for one refreshed contact.

    A blank from Clay means "not found", not "delete it", so blanks never
    overwrite. If Clay found nothing at all, the record stays stale.
    """
    found = {f: (returned.get(f) or "").strip() for f in policy.refreshable}
    found = {f: v for f, v in found.items() if v}
    if not found:
        return {}
    changed = {f: v for f, v in found.items() if v != (current.get(f) or "")}
    return {**changed, ENRICHED_ON: today.isoformat(), STATUS: FRESH, ATTEMPTS: "0"}
