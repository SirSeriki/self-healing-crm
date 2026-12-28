"""Offline run on made-up contacts, so the loop can be seen without any accounts."""

import copy
import random
from collections import Counter
from datetime import date, timedelta

from . import engine, rules
from .rules import Policy

TODAY = date(2027, 1, 4)


class FakeHubSpot:
    def __init__(self, contacts):
        self.store = {c["id"]: c for c in contacts}

    def contacts(self):
        return copy.deepcopy(sorted(self.store.values(), key=lambda c: int(c["id"])))

    def contacts_by_id(self, ids, extra):
        return [copy.deepcopy(self.store[i]) for i in ids if i in self.store]

    def update(self, changes):
        for cid, props in changes.items():
            self.store[cid]["properties"].update(props)


class FakeClay:
    """Finds a new title for most people and nothing for the rest."""

    def __init__(self, unfindable):
        self.unfindable, self.inbox, self.total = unfindable, [], 0

    def send(self, contact):
        self.inbox.append(contact)
        self.total += 1

    def export(self):
        rows = [
            {
                "hubspot_id": c["id"],
                "jobtitle": "" if c["id"] in self.unfindable else "Head of Revenue",
                "phone": "",
            }
            for c in self.inbox
        ]
        self.inbox = []
        return rows


def make_contacts(count=300, seed=7):
    rng, contacts = random.Random(seed), []
    for i in range(1, count + 1):
        contacts.append(
            {
                "id": str(i),
                "properties": {
                    "email": f"person{i}@example.com",
                    "firstname": "Person",
                    "lastname": str(i),
                    "jobtitle": "Revenue Manager",
                    "phone": "+1 555 0100",
                    "lifecyclestage": rng.choice(["lead", "salesqualifiedlead", "opportunity"]),
                    "num_associated_deals": rng.choice(["0", "0", "1"]),
                    rules.ENRICHED_ON: (TODAY - timedelta(days=rng.randint(1, 400))).isoformat(),
                },
            }
        )
    unfindable = {str(i) for i in range(1, count + 1) if rng.random() < 0.1}
    return contacts, unfindable


def run(policy: Policy, rounds=8):
    contacts, unfindable = make_contacts()
    hubspot, clay, day = FakeHubSpot(contacts), FakeClay(unfindable), TODAY
    print("Made-up data. One round every 15 days.\n")
    print(
        f"{'day':>4} {'fresh':>6} {'aging':>6} {'stale':>6} {'human':>6} {'sent':>5} {'healed':>7}"
    )
    for number in range(rounds):
        plan = engine.refresh(hubspot, clay, policy, day, commit=True)
        counts = Counter(c["properties"][rules.STATUS] for c in hubspot.contacts())
        result = engine.apply_results(hubspot, clay.export(), policy, day, commit=True)
        print(
            f"{number * 15:>4} {counts[rules.FRESH]:>6} {counts[rules.AGING]:>6} "
            f"{counts[rules.STALE]:>6} {counts[rules.NEEDS_HUMAN]:>6} "
            f"{len(plan.to_refresh):>5} {result['healed']:>7}"
        )
        day += timedelta(days=15)
    wiped = sum(not c["properties"]["phone"] for c in hubspot.contacts())
    print(f"\nRows sent to Clay: {clay.total}. Phone numbers wiped by blank results: {wiped}.")
    return hubspot, clay
