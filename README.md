# Self-healing CRM

People change jobs, so contact data goes bad on its own. This finds HubSpot contacts whose data has gone stale, refreshes them through Clay, and writes the good answers back. When Clay can't fix a record, it stops paying and hands it to a person.

## See it run

No accounts needed. It uses 300 made-up contacts.

    pip install -e ".[dev]"
    crmheal demo

## How it works

1. Every contact is labelled fresh, aging (90 days since enrichment) or stale (180 days).
2. Stale contacts go to a Clay table through a webhook. People with open deals go first.
3. Clay's results are exported as a CSV and written back to HubSpot.
4. A refreshed contact becomes fresh again, and the clock restarts.
5. After three failed tries, the record is marked "Needs a human".

## The choices that matter

| Problem | What this does |
| --- | --- |
| Refreshing everyone burns credits | Caps each run and starts with contacts tied to open deals |
| Clay returns a blank | Keeps the old value. A blank means "not found", not "delete" |
| A send fails halfway | The request is recorded first, so nobody is paid for twice |
| Some people can't be found | Stops after three tries |
| A refresh overwrites campaign data | Only fields listed in `config.toml` can ever change |

## Use it on a HubSpot account

Start with a sandbox or test account. Copy the names in `.env.example` into your environment.

    crmheal setup                          # creates four contact properties
    crmheal refresh                        # dry run: shows what would happen
    crmheal refresh --commit               # labels contacts and sends stale ones to Clay
    crmheal apply clay_export.csv          # dry run
    crmheal apply clay_export.csv --commit

The Clay export needs a `hubspot_id` column, plus columns named after the fields in `config.toml`.

## Limits

- A contact with no enrichment date counts as stale, so the first run will label most of a database stale. The run limit stops that from becoming a large bill.
- Clay accepts 50,000 rows per webhook over its lifetime. After that you need a new one.
- To retry a "Needs a human" record, clear its `Heal: attempts` property.

Contains no employer or client code or data.
