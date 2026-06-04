# running
backend:
npm run probe
npm run ingest
npm run typecheck

frontend:
npm run dev


# Wardrobe Digitizer — Email Receipt Ingestion

Populates a user's closet from their Gmail order-confirmation emails instead of
manual photo entry. This is **one source** of a larger multi-source system, so
the data layer is source-agnostic: everything lands in `source_records` tagged
with a `source` ('gmail' here), and a separate downstream step normalizes into
`items`.

## Pipeline

```
Gmail (Composio)  ─▶  fetch  ─▶  extract (Anthropic)  ─▶  source_records (SQLite)
   gmail.ts                       extract.ts                run.ts orchestrates
```

- `src/ingest/gmail.ts` — fetch order emails via `GMAIL_FETCH_EMAILS`
  (query `category:purchases newer_than:2y`, max 25), normalized defensively.
- `src/ingest/extract.ts` — per email body, asks Claude for a JSON array of
  apparel items; returns `[]` for non-apparel and never throws on bad JSON.
- `src/ingest/run.ts` — orchestrates fetch → extract → insert; idempotent
  (skips Gmail message ids already stored).
- `scripts/probe.ts` — dumps raw Composio responses so you can verify field names.

## Tech

TypeScript · SQLite (built-in `node:sqlite`, zero-config local file) · Composio
(Gmail) · Anthropic API.

---

## ⚠️ Manual steps you must do yourself

The pipeline assumes a **pre-existing connected Gmail account** in Composio.
There is **no OAuth flow in this code** — you connect Gmail in the dashboard.

### 1. Composio account + connect Gmail

1. Create an account at <https://app.composio.dev>.
2. Add the **Gmail** integration and connect your Google account through the
   Composio dashboard (this is the OAuth step — done in the browser, not here).
3. From the dashboard, copy:
   - your **API key**            → `COMPOSIO_API_KEY`
   - the **user id** (entity id) → `COMPOSIO_USER_ID`
   - the **connected account id** → `COMPOSIO_CONNECTED_ACCOUNT_ID`

### 2. Anthropic

1. Get an API key at <https://console.anthropic.com> → `ANTHROPIC_API_KEY`.
2. Optionally set `ANTHROPIC_MODEL` (defaults to `claude-opus-4-8`).

### 3. Database — nothing to do

The data layer is a local SQLite file (`closet.db`) using Node's built-in
`node:sqlite`. It's created automatically with its schema the first time you run
anything. No account, no server, no migration step. (Needs Node ≥ 22.)

### 4. Fill in `.env`

```bash
cp .env.example .env
# then paste in the values from steps 1–2 (DB settings are optional)
```

`.env` is gitignored — never commit it.

### 5. Install deps

```bash
npm install
```

### 6. Probe FIRST (verify real field names)

```bash
npm run probe
```

This fetches 3 emails and writes `probe-output.json`. **Read it.** The Composio
response shape and `GMAIL_FETCH_EMAILS` argument names are not assumed in code —
every guessed field is marked `// TODO: verify` in
[`src/ingest/gmail.ts`](src/ingest/gmail.ts) (and the arg names in
[`scripts/probe.ts`](scripts/probe.ts)). Correct those guesses against what you
see, then continue.

### 7. Ingest

```bash
npm run ingest
```

Fetches up to 25 order emails, extracts apparel items, and inserts into
`source_records` in `closet.db`. Safe to re-run — already-ingested emails are
skipped. Inspect results with any SQLite tool, e.g.:

```bash
sqlite3 closet.db "select source, price, json_extract(fields,'\$.subject') from source_records;"
```

---

## Notes / what's deliberately out of scope

- **`items` normalization** — the raw landing table (`source_records`) is
  populated here; merging/deduping into the normalized `items` closet is a
  separate downstream step, not part of this phase.
- **Embeddings** — skipped for now (no vector column).
- **Frontend** — the closet-grid view is a separate effort and not built here.
- **Field guesses** — anything marked `// TODO: verify` is a guess that must be
  confirmed against `probe-output.json` before you trust ingestion output.
