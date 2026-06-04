import { Composio } from "@composio/core";
import { env } from "./env.js";

/**
 * Composio client. Authentication is via a PRE-EXISTING connected account
 * (connected manually in the Composio dashboard) — we never run any OAuth /
 * initiate / link flow here. We only pass userId + connectedAccountId on each
 * tool execution.
 */
export const composio = new Composio({ apiKey: env.composio.apiKey });

/** Pinned tool version for GMAIL_FETCH_EMAILS, per the hard constraints. */
export const GMAIL_TOOL_VERSION = "20251111_00";
