/**
 * scripts/probe.ts
 *
 * Discovery script. Fetches a few emails through Composio's GMAIL_FETCH_EMAILS
 * and pretty-prints the RAW JSON response so we can read the real field names
 * before writing defensive parsing code.
 *
 * Run:  npm run probe
 *
 * Why this exists: we are explicitly NOT assuming the Composio response shape
 * or the GMAIL_FETCH_EMAILS argument names. Read the output of this script and
 * then correct every `// TODO: verify` in src/ingest/gmail.ts to match reality.
 */
import { writeFileSync } from "node:fs";
import { composio, GMAIL_TOOL_VERSION } from "../src/lib/composio.js";
import { env } from "../src/lib/env.js";

async function main() {
  console.log("Fetching up to 3 emails via GMAIL_FETCH_EMAILS…\n");

  const result = await composio.tools.execute("GMAIL_FETCH_EMAILS", {
    userId: env.composio.userId,
    connectedAccountId: env.composio.connectedAccountId,
    version: GMAIL_TOOL_VERSION,
    arguments: {
      // TODO: verify — these argument names are GUESSES. The whole point of
      // this script is to find out the real ones. Common candidates seen on
      // GMAIL_FETCH_EMAILS: `query`, `max_results`, `maxResults`, `ids_only`.
      query: "category:purchases newer_than:2y",
      max_results: 3,
    },
  });

  const pretty = JSON.stringify(result, null, 2);
  console.log(pretty);

  // Also dump to a gitignored file so it's easy to scroll/grep.
  writeFileSync("probe-output.json", pretty);
  console.log("\n— Wrote full response to probe-output.json (gitignored).");
  console.log(
    "\nNext: open probe-output.json, find where the email list lives and what\n" +
      "each email's id / subject / body fields are actually called, then fix the\n" +
      "`// TODO: verify` lines in src/ingest/gmail.ts.",
  );
}

main().catch((err) => {
  console.error("probe failed:", err);
  process.exit(1);
});
