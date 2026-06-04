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
  // Extraction LLM via OpenRouter (OpenAI-compatible API). Point OPENROUTER_MODEL
  // at any model slug OpenRouter exposes, e.g. "anthropic/claude-sonnet-4".
  openrouter: {
    apiKey: required("OPENROUTER_API_KEY"),
    model: optional("OPENROUTER_MODEL", "anthropic/claude-sonnet-4"),
    baseUrl: optional("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
    // Lower this if your OpenRouter balance is tight (402 "requires more credits").
    maxTokens: Number(optional("OPENROUTER_MAX_TOKENS", "1024")),
  },
  // Local SQLite file — created automatically on first run. No server, no signup.
  dbPath: optional("DB_PATH", "closet.db"),
  // Whose closet we're filling. Defaults so you don't have to configure it.
  appUserId: optional("APP_USER_ID", "me"),
} as const;
