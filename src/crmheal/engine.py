"""Joins the rules to the outside world."""

from datetime import date

from . import rules
from .rules import Policy


def refresh(hubspot, clay, policy: Policy, today: date, commit: bool) -> rules.Plan:
    plan = rules.make_plan(hubspot.contacts(), policy, today)
    if not commit:
        return plan
    if plan.status_changes:
        hubspot.update({cid: {rules.STATUS: s} for cid, s in plan.status_changes.items()})
    for contact in plan.to_refresh:
        attempts = int(contact["properties"].get(rules.ATTEMPTS) or 0) + 1
        # Record the request first. If the send then fails, the record waits for the
        # retry window. The other order could pay for the same person twice.
        hubspot.update(
            {
                contact["id"]: {
                    rules.REQUESTED_ON: today.isoformat(),
                    rules.ATTEMPTS: str(attempts),
                }
            }
        )
        clay.send(contact)
    return plan


def apply_results(hubspot, rows: list[dict], policy: Policy, today: date, commit: bool) -> dict:
    """Write Clay's answers back. `rows` come from a Clay table export."""
    ids = sorted({i for row in rows if (i := (row.get("hubspot_id") or "").strip()).isdigit()})
    found = hubspot.contacts_by_id(ids, policy.refreshable)
    by_id = {c["id"]: c["properties"] for c in found}
    updates, not_found, unknown = {}, 0, 0
    for row in rows:
        contact_id = (row.get("hubspot_id") or "").strip()
        if contact_id not in by_id:
            unknown += 1
            continue
        change = rules.merge_refresh(by_id[contact_id], row, policy, today)
        if change:
            updates[contact_id] = change
        else:
            not_found += 1
    if commit and updates:
        hubspot.update(updates)
    return {"healed": len(updates), "not_found": not_found, "unknown": unknown}
