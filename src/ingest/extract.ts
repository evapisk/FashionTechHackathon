/**
 * src/ingest/extract.ts
 *
 * Turns one email body into a list of apparel items using the Anthropic API.
 * Contract:
 *   - Returns ONLY apparel items; non-apparel emails yield [].
 *   - Never throws on bad model output — malformed JSON returns [].
 */
import Anthropic from "@anthropic-ai/sdk";
import { env } from "../lib/env.js";

const anthropic = new Anthropic({ apiKey: env.anthropic.apiKey });

export interface ExtractedItem {
  brand: string | null;
  item: string | null;
  category: string | null;
  color: string | null;
  price: number | string | null;
  image_url: string | null;
  product_url: string | null;
}

const SYSTEM_PROMPT = `You extract apparel purchases from order-confirmation emails.

Return ONLY a JSON array. Each element describes one apparel/footwear/accessory
product in the email, with exactly these keys:
  - "brand":       brand or retailer name, or null
  - "item":        the product name as written, or null
  - "category":    a short category like "top", "bottom", "dress", "outerwear",
                   "shoes", "accessory", or null
  - "color":       primary color if stated, or null
  - "price":       numeric price for that item if stated, else null
  - "image_url":   product image URL if present, else null
  - "product_url": product/listing URL if present, else null

Rules:
- If the email contains NO apparel/footwear/accessory products (e.g. it is a
  shipping update, electronics receipt, groceries, a newsletter), return [].
- One array element per distinct product. Do not invent products or fields.
- Output the raw JSON array only — no prose, no markdown, no code fences.`;

/** Remove ```json / ``` fences and surrounding whitespace if present. */
function stripCodeFences(text: string): string {
  let t = text.trim();
  if (t.startsWith("```")) {
    t = t.replace(/^```[a-zA-Z]*\s*/, "").replace(/```\s*$/, "");
  }
  return t.trim();
}

/** Pull the first balanced JSON array out of arbitrary text. */
function sliceJsonArray(text: string): string | null {
  const start = text.indexOf("[");
  const end = text.lastIndexOf("]");
  if (start === -1 || end === -1 || end < start) return null;
  return text.slice(start, end + 1);
}

/**
 * Extract apparel items from a single email body.
 * Always resolves to an array — never throws on bad model JSON.
 */
export async function extractItems(emailBody: string): Promise<ExtractedItem[]> {
  if (!emailBody || !emailBody.trim()) return [];

  let responseText: string;
  try {
    const message = await anthropic.messages.create({
      model: env.anthropic.model,
      max_tokens: 2048,
      system: [
        {
          type: "text",
          text: SYSTEM_PROMPT,
          // Static prompt → cache it to cut cost across the batch of emails.
          cache_control: { type: "ephemeral" },
        },
      ],
      messages: [
        {
          role: "user",
          content: `Email body:\n\n${emailBody}`,
        },
      ],
    });

    responseText = message.content
      .filter((block): block is Anthropic.TextBlock => block.type === "text")
      .map((block) => block.text)
      .join("");
  } catch (err) {
    console.error("  ! Anthropic request failed:", err);
    return [];
  }

  const cleaned = stripCodeFences(responseText);
  const candidate = sliceJsonArray(cleaned) ?? cleaned;

  try {
    const parsed = JSON.parse(candidate);
    if (!Array.isArray(parsed)) return [];
    return parsed as ExtractedItem[];
  } catch {
    console.error("  ! Could not parse model output as JSON; skipping email.");
    return [];
  }
}
