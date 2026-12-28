"""HubSpot and Clay access."""

import time

from . import rules
from .http import ApiError, request

HUBSPOT = "https://api.hubapi.com"
VERSION = "2026-09"
CLAY_GAP_SECONDS = 0.12  # stays under 10 rows a second

READ_PROPERTIES = [
    "email",
    "firstname",
    "lastname",
    "lifecyclestage",
    "num_associated_deals",
    rules.ENRICHED_ON,
    rules.STATUS,
    rules.REQUESTED_ON,
    rules.ATTEMPTS,
]

PROPERTIES = [
    {"name": rules.ENRICHED_ON, "label": "Heal: enriched on", "type": "date", "fieldType": "date"},
    {
        "name": rules.STATUS,
        "label": "Heal: status",
        "type": "enumeration",
        "fieldType": "select",
        "options": [
            {"label": label, "value": value, "displayOrder": i, "hidden": False}
            for i, (value, label) in enumerate(
                [
                    (rules.FRESH, "Fresh"),
                    (rules.AGING, "Aging"),
                    (rules.STALE, "Stale"),
                    (rules.NEEDS_HUMAN, "Needs a human"),
                ]
            )
        ],
    },
    {
        "name": rules.REQUESTED_ON,
        "label": "Heal: requested on",
        "type": "date",
        "fieldType": "date",
    },
    {"name": rules.ATTEMPTS, "label": "Heal: attempts", "type": "number", "fieldType": "number"},
]


class HubSpot:
    def __init__(self, token: str, base: str = HUBSPOT):
        self.base = base
        self.headers = {"Authorization": f"Bearer {token}"}

    def _call(self, method, path, body=None):
        return request(method, f"{self.base}{path}", self.headers, body)

    def ensure_properties(self) -> list[str]:
        existing = {
            p["name"] for p in self._call("GET", f"/crm/properties/{VERSION}/contacts")["results"]
        }
        created = []
        for prop in PROPERTIES:
            if prop["name"] not in existing:
                body = {"groupName": "contactinformation", **prop}
                self._call("POST", f"/crm/properties/{VERSION}/contacts", body)
                created.append(prop["name"])
        return created

    def contacts(self) -> list[dict]:
        """Read every contact that has an email.

        Search stops at 10,000 results per query, so this restarts from the last
        record ID instead of paging.
        """
        out, last_id = [], "0"
        while True:
            page = self._call(
                "POST",
                f"/crm/objects/{VERSION}/contacts/search",
                {
                    "filterGroups": [
                        {
                            "filters": [
                                {"propertyName": "email", "operator": "HAS_PROPERTY"},
                                {
                                    "propertyName": "hs_object_id",
                                    "operator": "GT",
                                    "value": last_id,
                                },
                            ]
                        }
                    ],
                    "sorts": [{"propertyName": "hs_object_id", "direction": "ASCENDING"}],
                    "properties": READ_PROPERTIES,
                    "limit": 200,
                },
            )["results"]
            if not page:
                return out
            out.extend(page)
            last_id = page[-1]["id"]

    def contacts_by_id(self, ids: list[str], extra: tuple[str, ...]) -> list[dict]:
        out = []
        for start in range(0, len(ids), 100):
            body = {
                "properties": [*READ_PROPERTIES, *extra],
                "inputs": [{"id": i} for i in ids[start : start + 100]],
            }
            path = f"/crm/objects/{VERSION}/contacts/batch/read"
            out += self._call("POST", path, body)["results"]  # unknown IDs are left out
        return out

    def update(self, changes: dict[str, dict]) -> None:
        items = [{"id": cid, "properties": props} for cid, props in changes.items()]
        for start in range(0, len(items), 100):
            result = self._call(
                "POST",
                f"/crm/objects/{VERSION}/contacts/batch/update",
                {"inputs": items[start : start + 100]},
            )
            # A partly failed batch comes back as HTTP 207 with the errors inside.
            if result.get("errors"):
                raise ApiError(207, str(result["errors"]))


class Clay:
    def __init__(self, url: str, token: str = "", gap: float = CLAY_GAP_SECONDS):
        self.url, self.gap = url, gap
        self.headers = {"x-clay-webhook-auth": token} if token else {}

    def send(self, contact: dict) -> None:
        props = contact["properties"]
        row = {
            "hubspot_id": contact["id"],
            "email": props["email"],
            "first_name": props.get("firstname") or "",
            "last_name": props.get("lastname") or "",
        }
        # Each accepted row can cost credits, so an unclear failure is not retried.
        request("POST", self.url, self.headers, row, repeatable=False)
        time.sleep(self.gap)
