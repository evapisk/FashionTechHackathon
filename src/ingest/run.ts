/**
 * src/ingest/run.ts
 *
 * Orchestrates the Gmail ingestion: fetch order emails -> extract apparel items
 * -> insert into source_records. Idempotent: emails whose Gmail message id is
 * already stored are skipped, so re-running is safe and cheap (no re-extract).
 *
 * Run:  npm run ingest
 */
import { randomUUID } from "node:crypto";
import { fetchOrderEmails, type FetchedEmail } from "./gmail.js";
import { extractItems } from "./extract.js";
import { db } from "../lib/db.js";
import { env } from "../lib/env.js";

const SOURCE = "gmail";

/** Best-effort parse of an email date into an ISO string. */
function parseDate(raw: string | undefined): string | null {
  if (!raw) return null;
  // Gmail internalDate is epoch milliseconds as a string.
  if (/^\d{10,}$/.test(raw.trim())) {
    const ms = Number(raw.trim());
    const d = new Date(ms);
    return Number.isNaN(d.getTime()) ? null : d.toISOString();
  }
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

/** Sum item prices into a single order total, or null if none are numeric. */
function totalPrice(items: { price: number | string | null }[]): number | null {
  let total = 0;
  let found = false;
  for (const it of items) {
    const n = typeof it.price === "string" ? Number(it.price.replace(/[^0-9.]/g, "")) : it.price;
    if (typeof n === "number" && Number.isFinite(n)) {
      total += n;
      found = true;
    }
  }
  return found ? Number(total.toFixed(2)) : null;
}

/** Fetch the set of Gmail message ids we've already ingested. */
function loadExistingMessageIds(): Set<string> {
  const rows = db
    .prepare(
      `SELECT json_extract(fields, '$.message_id') AS mid
         FROM source_records
        WHERE user_id = ? AND source = ?`,
    )
    .all(env.appUserId, SOURCE) as { mid: string | null }[];

  const ids = new Set<string>();
  for (const row of rows) {
    if (typeof row.mid === "string") ids.add(row.mid);
  }
  return ids;
}

const insertRecord = db.prepare(
  `INSERT INTO source_records (id, user_id, source, raw, fields, purchase_date, price)
   VALUES (?, ?, ?, ?, ?, ?, ?)`,
);

async function ingestEmail(email: FetchedEmail): Promise<number> {
  const items = await extractItems(email.body);

  const fields = {
    message_id: email.messageId,
    thread_id: email.threadId ?? null,
    subject: email.subject ?? null,
    from: email.from ?? null,
    date: email.date ?? null,
    items,
  };

  try {
    insertRecord.run(
      randomUUID(),
      env.appUserId,
      SOURCE,
      JSON.stringify(email.raw),
      JSON.stringify(fields),
      parseDate(email.date),
      totalPrice(items),
    );
  } catch (err) {
    // Unique-index hit (already inserted) is fine; anything else we surface.
    if (err instanceof Error && /UNIQUE constraint failed/i.test(err.message)) {
      console.log(`  - ${email.messageId}: already inserted, skipping.`);
      return 0;
    }
    throw err;
  }

  console.log(`  + ${email.messageId}: stored (${items.length} apparel item(s)).`);
  return items.length;
}

async function main() {
  console.log(`Ingesting "${SOURCE}" emails for user ${env.appUserId}…\n`);

  const existing = loadExistingMessageIds();
  const emails = await fetchOrderEmails();
  console.log(`Fetched ${emails.length} email(s); ${existing.size} already ingested.\n`);

  let inserted = 0;
  let skipped = 0;
  let itemCount = 0;

  for (const email of emails) {
    if (existing.has(email.messageId)) {
      skipped++;
      continue;
    }
    itemCount += await ingestEmail(email);
    inserted++;
  }

  console.log(
    `\nDone. Inserted ${inserted} new record(s) (${itemCount} apparel item(s)), ` +
      `skipped ${skipped} already-ingested.`,
  );
  console.log(
    "Note: source_records is the raw landing table. Normalizing into `items` " +
      "is a separate downstream step (not part of this phase).",
  );
}

main().catch((err) => {
  console.error("ingest failed:", err);
  process.exit(1);
});
