/**
 * Link-preview cards: images of a night's shows that the scraper draws
 * (scraper/src/jazzcal/card.py) for tonight and tomorrow night, and
 * publishes as og/<night>.png. The site serves them at /og/<night>.png, and
 * the home page's og:image points at the one for the night a link asks for
 * with ?day=, or tonight's (worker-page.ts). Without one, the page keeps its
 * static image.
 */

import { addDays, type DayKey, nightOf } from "./time";

export const CARD_PREFIX = "og/";
export const CARD_PATH = `/${CARD_PREFIX}`;
export const CARD_TYPE = "image/png";
const CARD = /^og\/(\d{4}-\d{2}-\d{2})\.png$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

export function cardKey(day: DayKey): string {
  return `${CARD_PREFIX}${day}.png`;
}

export function isCardKey(key: string): boolean {
  return CARD.test(key);
}

/** The night a link to the home page asks for: its ?day=, or tonight. */
export function linkedNight(url: URL, now: Date): DayKey {
  const day = url.searchParams.get("day") ?? "";
  return DAY.test(day) ? day : nightOf(now);
}

/**
 * Remove the cards for nights before yesterday: no link uses them, since
 * only tonight's and tomorrow's are ever published.
 */
export async function pruneCards(bucket: R2Bucket, now: Date): Promise<void> {
  const oldest = cardKey(addDays(nightOf(now), -1));
  const listed = await bucket.list({ prefix: CARD_PREFIX });
  const stale = listed.objects
    .map((object) => object.key)
    .filter((key) => key < oldest);
  if (stale.length) await bucket.delete(stale);
}

/**
 * The card's address for a night, versioned by its ETag so crawlers that
 * cache images fetch a redrawn one; null when there's no card for it.
 */
export async function cardUrl(
  bucket: R2Bucket,
  origin: string,
  day: DayKey,
): Promise<string | null> {
  const key = cardKey(day);
  const object = await bucket.head(key);
  return object ? `${origin}/${key}?v=${object.etag}` : null;
}
