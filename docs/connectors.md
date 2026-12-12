# Writing a connector

A connector turns what is new in one outside source into memory events. It lives in this package
(`ai_knowledge_graph/connectors/`) or in a package of your own, registered by entry point, so private
connectors never need to be in this repository.

```python
from ai_knowledge_graph.connectors import Auth, Connector, Event, FetchResult, RetryableError, Setting


class NotesConnector(Connector):
    name = "notes"                      # the key in connectors.yaml and CONNECTORS
    title = "Notes app"
    auth = Auth.API_KEY                 # none | api_key | oauth | service_account
    schedule = "0 */2 * * *"            # default cron, UTC
    settings = (
        Setting("NOTES_API_KEY", help="read-only key"),                     # required secret: environment only
        Setting("NOTES_FOLDER", required=False, secret=False, default="/"),  # may live in connectors.yaml
    )

    def check(self, ctx):               # doctor: prove access works, read nothing into memory
        return "key accepted"

    def fetch(self, ctx, cursor):       # new items since the cursor (yours to shape; stored as JSON)
        page = call_the_api(ctx.setting("NOTES_API_KEY"), since=cursor)
        for note in page.notes:
            ctx.put_raw(f"{note.id}.json", note.json(), "application/json", external_id=note.id)
        return FetchResult(items=page.notes, cursor=page.next_cursor, more=page.has_more)

    async def to_events(self, ctx, items):
        events = []
        for note in items:
            summary = await ctx.write("Summarise this note in two sentences.", note.text)  # capped, redacted
            events.append(Event(name=note.title, body=summary, kind="note", group=None,
                                reference_time=note.created_at, dedupe_key=note.id))
        return events
```

What the runner guarantees:

- **Off means absent.** A connector is imported only when enabled; its settings are checked only then.
- **Cursors.** One per connector and account, in `connector_state`. It moves only after a page's events
  are saved, so a crash re-reads at most one page, and `dedupe_key` stops it being saved twice.
- **Accounts.** Return several from `accounts(ctx)` (one per inbox, per API key) to give each its own
  cursor and run; `ctx.account` says which one is running.
- **Retries.** `RetryableError`, timeouts, connection errors and HTTP 408/425/429/5xx (httpx) are retried
  with backoff; `ConnectorError` and anything else fails the run at once.
- **Spending.** `ctx.write` checks the day's cap before each call (`daily_usd` for the connector,
  `CONTEXT_DAILY_USD` for all of them) and records what it cost. When the cap is reached the run stops as
  `partial` and resumes from its cursor next time.
- **Redaction.** Prompts to `ctx.write`, and every event's name and body, are redacted in code before they
  leave the connector; amounts are masked too when the profile says so.
- **One at a time.** Two runs of the same connector and account never overlap.
- **Raw files.** `ctx.put_raw` keeps a file under `<connector>/[<account>/]<path>` in the configured
  storage, once per content; `ctx.can_store` says whether storage is configured. Set `uses_storage = True`
  if the connector cannot work without it.
- **Tables of its own.** Set `migrations` to a folder of `.sql` files using `{schema}`; `migrate` applies
  them when the connector is enabled.

## In a separate package

```toml
# your package's pyproject.toml
[project.entry-points."ai_knowledge_graph.connectors"]
notes = "my_company_connectors.notes:NotesConnector"
```

Install it beside `ai-knowledge-graph`, enable `notes` in `connectors.yaml`, and run `ai-knowledge-graph doctor`.
