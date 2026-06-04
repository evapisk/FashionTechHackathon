/**
 * src/ingest/gmail.ts
 *
 * Fetches order-confirmation emails via Composio's GMAIL_FETCH_EMAILS and
 * normalizes them into a flat shape the rest of the pipeline can rely on.
 *
 * IMPORTANT: The Composio response shape and the GMAIL_FETCH_EMAILS argument
 * names are NOT assumed here. Field access is deliberately defensive and every
 * guessed path is marked `// TODO: verify`. Run `npm run probe` first, read
 * probe-output.json, then correct the guesses below.
 */
import { composio, GMAIL_TOOL_VERSION } from "../lib/composio.js";
import { env } from "../lib/env.js";

export interface FetchedEmail {
  /** Gmail message id — used as the idempotency key. */
  messageId: string;
  threadId?: string;
  subject?: string;
  from?: string;
  /** ISO-ish date string if we can find one. */
  date?: string;
  /** Best-effort plain-text body for extraction. */
  body: string;
  /** The untouched per-message payload, stored in source_records.raw. */
  raw: unknown;
}

const GMAIL_QUERY = "category:purchases newer_than:2y";
const MAX_RESULTS = 25;

/** Safely read a nested property by trying several candidate paths. */
function firstDefined<T = unknown>(
  obj: unknown,
  paths: string[][],
): T | undefined {
  for (const path of paths) {
    let cur: any = obj;
    let ok = true;
    for (const key of path) {
      if (cur != null && typeof cur === "object" && key in cur) {
        cur = cur[key];
      } else {
        ok = false;
        break;
      }
    }
    if (ok && cur !== undefined) return cur as T;
  }
  return undefined;
}

/** Decode base64url (Gmail encodes message parts this way). */
function decodeBase64Url(data: string): string {
  try {
    const normalized = data.replace(/-/g, "+").replace(/_/g, "/");
    return Buffer.from(normalized, "base64").toString("utf8");
  } catch {
    return "";
  }
}

/**
 * Pull a plain-text body out of one raw email object. Tries the most likely
 * shapes; falls back to a snippet. All paths are guesses — verify against probe.
 */
function extractBody(rawEmail: any): string {
  // TODO: verify — Composio sometimes pre-decodes a text body for you.
  const direct = firstDefined<string>(rawEmail, [
    ["messageText"],
    ["body"],
    ["text"],
    ["plainText"],
    ["bodyText"],
  ]);
  if (typeof direct === "string" && direct.trim()) return direct;

  // TODO: verify — raw Gmail API shape: payload.parts[].body.data (base64url).
  const payload = firstDefined<any>(rawEmail, [["payload"], ["message", "payload"]]);
  if (payload) {
    const collected: string[] = [];
    const walkParts = (part: any) => {
      if (!part || typeof part !== "object") return;
      const mime = part.mimeType ?? part.mime_type;
      const data = part?.body?.data;
      if (typeof data === "string" && (mime === "text/plain" || mime === "text/html")) {
        collected.push(decodeBase64Url(data));
      }
      const parts = part.parts ?? [];
      if (Array.isArray(parts)) parts.forEach(walkParts);
    };
    walkParts(payload);
    if (collected.length) return collected.join("\n");
  }

  // TODO: verify — last resort: the short preview snippet Gmail returns.
  const snippet = firstDefined<string>(rawEmail, [["snippet"], ["preview"]]);
  return typeof snippet === "string" ? snippet : "";
}

/** Normalize one raw email object into FetchedEmail. */
function normalizeEmail(rawEmail: any): FetchedEmail | null {
  // TODO: verify — message id field name.
  const messageId = firstDefined<string>(rawEmail, [
    ["messageId"],
    ["message_id"],
    ["id"],
    ["message", "id"],
  ]);
  if (!messageId) {
    // Without an id we can't dedupe — skip rather than risk duplicates.
    return null;
  }

  // TODO: verify — these header field names.
  const subject = firstDefined<string>(rawEmail, [
    ["subject"],
    ["headers", "subject"],
    ["payload", "headers", "Subject"],
  ]);
  const from = firstDefined<string>(rawEmail, [
    ["sender"],
    ["from"],
    ["headers", "from"],
    ["payload", "headers", "From"],
  ]);
  const date = firstDefined<string>(rawEmail, [
    ["messageTimestamp"],
    ["date"],
    ["internalDate"],
    ["headers", "date"],
  ]);
  const threadId = firstDefined<string>(rawEmail, [["threadId"], ["thread_id"]]);

  return {
    messageId,
    threadId,
    subject,
    from,
    date: date != null ? String(date) : undefined,
    body: extractBody(rawEmail),
    raw: rawEmail,
  };
}

/** Pull the array of raw email objects out of the top-level response. */
function extractEmailArray(response: any): any[] {
  // TODO: verify — where the list of messages actually lives in the response.
  const candidates = firstDefined<any>(response, [
    ["data", "messages"],
    ["data", "emails"],
    ["data", "response_data", "messages"],
    ["data"],
    ["messages"],
    ["emails"],
    ["response_data", "messages"],
  ]);
  if (Array.isArray(candidates)) return candidates;
  return [];
}

/**
 * Fetch up to 25 order-confirmation emails. Returns normalized emails; emails
 * without a discoverable message id are dropped.
 */
export async function fetchOrderEmails(): Promise<FetchedEmail[]> {
  const response = await composio.tools.execute("GMAIL_FETCH_EMAILS", {
    userId: env.composio.userId,
    connectedAccountId: env.composio.connectedAccountId,
    version: GMAIL_TOOL_VERSION,
    arguments: {
      // TODO: verify — argument names. Confirm against probe-output.json.
      query: GMAIL_QUERY,
      max_results: MAX_RESULTS,
    },
  });

  // TODO: verify — Composio usually wraps results with a success flag.
  const successful = firstDefined<boolean>(response, [
    ["successful"],
    ["successfull"],
    ["data", "successful"],
  ]);
  if (successful === false) {
    const error = firstDefined(response, [["error"], ["data", "error"]]);
    throw new Error(`GMAIL_FETCH_EMAILS reported failure: ${JSON.stringify(error)}`);
  }

  const rawEmails = extractEmailArray(response);
  const normalized: FetchedEmail[] = [];
  for (const rawEmail of rawEmails) {
    const email = normalizeEmail(rawEmail);
    if (email) normalized.push(email);
  }
  return normalized;
}
