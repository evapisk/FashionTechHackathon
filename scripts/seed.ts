/**
 * scripts/seed.ts
 *
 * Populates closet.db with a batch of realistic fake data so the frontend can
 * be built against real-looking content — no Gmail/Composio/Anthropic keys
 * required. Re-runnable: it wipes existing rows for the seed user first.
 *
 * Run:  npm run seed
 *
 * Also writes seed/items.json + seed/source_records.json so a browser frontend
 * (which can't read node:sqlite directly) can import the data as a stopgap.
 */
import { randomUUID } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { db } from "../src/lib/db.js";

const USER_ID = process.env.APP_USER_ID?.trim() || "me";

interface SeedItem {
  brand: string;
  name: string;
  category: string;
  subcategory: string;
  colors: string[];
  pattern: string | null;
  material: string;
  size: string;
  formality: string;
  price: number;
}

// One fake "order" (email) -> one or more items it contained.
interface SeedOrder {
  brand: string;
  retailer: string;
  date: string; // ISO
  items: SeedItem[];
}

const ORDERS: SeedOrder[] = [
  {
    brand: "Uniqlo",
    retailer: "Uniqlo <orders@uniqlo.com>",
    date: "2024-09-14",
    items: [
      { brand: "Uniqlo", name: "Supima Cotton Crew Neck T-Shirt", category: "top", subcategory: "t-shirt", colors: ["white"], pattern: null, material: "cotton", size: "M", formality: "casual", price: 14.9 },
      { brand: "Uniqlo", name: "Slim Fit Chino Pants", category: "bottom", subcategory: "chinos", colors: ["khaki"], pattern: null, material: "cotton", size: "32", formality: "smart casual", price: 39.9 },
    ],
  },
  {
    brand: "Levi's",
    retailer: "Levi's <no-reply@levi.com>",
    date: "2024-07-02",
    items: [
      { brand: "Levi's", name: "501 Original Fit Jeans", category: "bottom", subcategory: "jeans", colors: ["indigo"], pattern: null, material: "denim", size: "32", formality: "casual", price: 98 },
    ],
  },
  {
    brand: "Nike",
    retailer: "Nike <orders@nike.com>",
    date: "2025-01-20",
    items: [
      { brand: "Nike", name: "Air Force 1 '07", category: "shoes", subcategory: "sneakers", colors: ["white"], pattern: null, material: "leather", size: "10", formality: "casual", price: 115 },
      { brand: "Nike", name: "Sportswear Club Fleece Hoodie", category: "outerwear", subcategory: "hoodie", colors: ["heather grey"], pattern: null, material: "fleece", size: "L", formality: "casual", price: 60 },
    ],
  },
  {
    brand: "COS",
    retailer: "COS <hello@cos.com>",
    date: "2024-11-08",
    items: [
      { brand: "COS", name: "Oversized Wool Coat", category: "outerwear", subcategory: "coat", colors: ["camel"], pattern: null, material: "wool", size: "M", formality: "smart casual", price: 250 },
      { brand: "COS", name: "Merino Roll-Neck Sweater", category: "top", subcategory: "sweater", colors: ["charcoal"], pattern: null, material: "merino wool", size: "M", formality: "smart casual", price: 89 },
    ],
  },
  {
    brand: "Aritzia",
    retailer: "Aritzia <orders@aritzia.com>",
    date: "2025-03-11",
    items: [
      { brand: "Aritzia", name: "Effortless Pant", category: "bottom", subcategory: "trousers", colors: ["black"], pattern: null, material: "polyester blend", size: "S", formality: "business", price: 128 },
      { brand: "Aritzia", name: "Contour Longsleeve Top", category: "top", subcategory: "long sleeve", colors: ["white"], pattern: null, material: "nylon blend", size: "S", formality: "casual", price: 38 },
    ],
  },
  {
    brand: "Madewell",
    retailer: "Madewell <shop@madewell.com>",
    date: "2024-05-19",
    items: [
      { brand: "Madewell", name: "Tiered Midi Dress", category: "dress", subcategory: "midi dress", colors: ["navy"], pattern: "floral", material: "viscose", size: "M", formality: "smart casual", price: 138 },
    ],
  },
  {
    brand: "Patagonia",
    retailer: "Patagonia <orders@patagonia.com>",
    date: "2024-12-02",
    items: [
      { brand: "Patagonia", name: "Better Sweater Fleece Jacket", category: "outerwear", subcategory: "fleece jacket", colors: ["forest green"], pattern: null, material: "recycled polyester", size: "L", formality: "casual", price: 159 },
    ],
  },
  {
    brand: "New Balance",
    retailer: "New Balance <orders@newbalance.com>",
    date: "2025-02-27",
    items: [
      { brand: "New Balance", name: "574 Core Sneaker", category: "shoes", subcategory: "sneakers", colors: ["grey"], pattern: null, material: "suede", size: "10", formality: "casual", price: 89.99 },
    ],
  },
  {
    brand: "Everlane",
    retailer: "Everlane <hi@everlane.com>",
    date: "2024-10-21",
    items: [
      { brand: "Everlane", name: "The Way-High Drape Pant", category: "bottom", subcategory: "trousers", colors: ["toffee"], pattern: null, material: "tencel", size: "6", formality: "business", price: 98 },
      { brand: "Everlane", name: "The Organic Cotton Crew", category: "top", subcategory: "t-shirt", colors: ["bone"], pattern: null, material: "organic cotton", size: "S", formality: "casual", price: 30 },
      { brand: "Everlane", name: "The Day Loafer", category: "shoes", subcategory: "loafers", colors: ["black"], pattern: null, material: "leather", size: "8", formality: "business", price: 168 },
    ],
  },
  {
    brand: "Zara",
    retailer: "Zara <noreply@zara.com>",
    date: "2025-04-06",
    items: [
      { brand: "Zara", name: "Striped Poplin Shirt", category: "top", subcategory: "shirt", colors: ["blue", "white"], pattern: "striped", material: "cotton", size: "M", formality: "smart casual", price: 49.9 },
      { brand: "Zara", name: "Pleated Mini Skirt", category: "bottom", subcategory: "skirt", colors: ["black"], pattern: "plaid", material: "polyester", size: "S", formality: "casual", price: 45.9 },
      { brand: "Zara", name: "Faux Leather Crossbody Bag", category: "accessory", subcategory: "bag", colors: ["cognac"], pattern: null, material: "faux leather", size: "one size", formality: "casual", price: 39.9 },
    ],
  },
];

/** Deterministic placeholder image so the grid renders something real. */
function imageFor(item: SeedItem): string {
  const slug = `${item.brand}-${item.name}`.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  return `https://picsum.photos/seed/${slug}/400/500`;
}

function main() {
  console.log(`Seeding fake closet data for user "${USER_ID}"…\n`);

  // Re-runnable: clear this user's existing rows first.
  db.prepare("DELETE FROM items WHERE user_id = ?").run(USER_ID);
  db.prepare("DELETE FROM source_records WHERE user_id = ?").run(USER_ID);

  const insertSource = db.prepare(
    `INSERT INTO source_records (id, user_id, source, raw, fields, purchase_date, price)
     VALUES (?, ?, 'gmail', ?, ?, ?, ?)`,
  );
  const insertItem = db.prepare(
    `INSERT INTO items
       (id, user_id, category, subcategory, colors, pattern, material, brand, size, formality, image_url, sources)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  );

  const exportItems: Record<string, unknown>[] = [];
  const exportSources: Record<string, unknown>[] = [];
  let itemCount = 0;

  ORDERS.forEach((order, i) => {
    const sourceId = randomUUID();
    const messageId = `seed-${String(i + 1).padStart(3, "0")}`;
    const orderTotal = Number(order.items.reduce((s, it) => s + it.price, 0).toFixed(2));
    const fields = {
      message_id: messageId,
      subject: `Your ${order.brand} order is confirmed`,
      from: order.retailer,
      date: order.date,
      items: order.items.map((it) => ({
        brand: it.brand,
        item: it.name,
        category: it.category,
        color: it.colors[0],
        price: it.price,
        image_url: imageFor(it),
        product_url: null,
      })),
    };
    insertSource.run(
      sourceId,
      USER_ID,
      JSON.stringify({ note: "synthetic seed data", retailer: order.retailer }),
      JSON.stringify(fields),
      new Date(order.date).toISOString(),
      orderTotal,
    );
    exportSources.push({ id: sourceId, source: "gmail", fields, purchase_date: order.date, price: orderTotal });

    for (const it of order.items) {
      const itemId = randomUUID();
      const imageUrl = imageFor(it);
      insertItem.run(
        itemId,
        USER_ID,
        it.category,
        it.subcategory,
        JSON.stringify(it.colors),
        it.pattern,
        it.material,
        it.brand,
        it.size,
        it.formality,
        imageUrl,
        JSON.stringify([sourceId]),
      );
      exportItems.push({
        id: itemId,
        user_id: USER_ID,
        category: it.category,
        subcategory: it.subcategory,
        colors: it.colors,
        pattern: it.pattern,
        material: it.material,
        brand: it.brand,
        size: it.size,
        formality: it.formality,
        image_url: imageUrl,
        sources: [sourceId],
      });
      itemCount++;
    }
  });

  // Also dump JSON for a browser frontend that can't read SQLite directly.
  mkdirSync("seed", { recursive: true });
  writeFileSync("seed/items.json", JSON.stringify(exportItems, null, 2));
  writeFileSync("seed/source_records.json", JSON.stringify(exportSources, null, 2));

  console.log(`Inserted ${ORDERS.length} orders and ${itemCount} items into closet.db.`);
  console.log("Wrote seed/items.json and seed/source_records.json for the frontend.");
}

main();
