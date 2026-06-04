import "dotenv/config";

/** Read a required env var, throwing a clear error if it's missing. */
function required(name: string): string {
  const value = process.env[name];
  if (!value || value.trim() === "") {
    throw new Error(
      `Missing required environment variable: ${name}. ` +
        `Copy .env.example to .env and fill it in (see README).`,
    );
  }
  return value;
}

/** Read an optional env var with a fallback default. */
function optional(name: string, fallback: string): string {
  const value = process.env[name];
  return value && value.trim() !== "" ? value : fallback;
}

export const env = {
  composio: {
    apiKey: required("COMPOSIO_API_KEY"),
    userId: required("COMPOSIO_USER_ID"),
    connectedAccountId: required("COMPOSIO_CONNECTED_ACCOUNT_ID"),
  },
  anthropic: {
    apiKey: required("ANTHROPIC_API_KEY"),
    model: optional("ANTHROPIC_MODEL", "claude-opus-4-8"),
  },
  // Local SQLite file — created automatically on first run. No server, no signup.
  dbPath: optional("DB_PATH", "closet.db"),
  // Whose closet we're filling. Defaults so you don't have to configure it.
  appUserId: optional("APP_USER_ID", "me"),
} as const;
