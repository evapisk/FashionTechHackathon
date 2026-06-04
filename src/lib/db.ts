/**
 * src/lib/db.ts
 *
 * Lightweight local data layer using Node's built-in `node:sqlite` — no server,
 * no signup, no migration step. The schema auto-creates on first import and the
 * data lives in a single file (DB_PATH, default ./closet.db).
 *
 * Still source-agnostic: `source_records` is the raw landing table for ANY
 * ingestion source ('gmail' today); `items` is the normalized closet. JSON
 * columns are stored as TEXT (JSON.stringify) — query them with json_extract().
 */
import { DatabaseSync } from "node:sqlite";
import { env } from "./env.js";

export const db = new DatabaseSync(env.dbPath);

db.exec(`
  CREATE TABLE IF NOT EXISTS source_records (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    source        TEXT NOT NULL,            -- 'gmail' | 'manual' | ...
    raw           TEXT NOT NULL,            -- JSON: untouched source payload
    fields        TEXT,                     -- JSON: normalized fields
    purchase_date TEXT,                     -- ISO string
    price         REAL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
  );

  -- Idempotency: never ingest the same gmail message twice.
  CREATE UNIQUE INDEX IF NOT EXISTS source_records_msgid_uniq
    ON source_records (source, json_extract(fields, '$.message_id'))
    WHERE json_extract(fields, '$.message_id') IS NOT NULL;

  CREATE INDEX IF NOT EXISTS source_records_user_idx ON source_records (user_id);

  CREATE TABLE IF NOT EXISTS items (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    category    TEXT,
    subcategory TEXT,
    colors      TEXT,                       -- JSON array
    pattern     TEXT,
    material    TEXT,
    brand       TEXT,
    size        TEXT,
    formality   TEXT,
    image_url   TEXT,
    sources     TEXT,                       -- JSON array of source_record ids
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
  );

  CREATE INDEX IF NOT EXISTS items_user_idx ON items (user_id);
`);
