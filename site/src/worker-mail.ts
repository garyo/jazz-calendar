/**
 * Mail to the newsletters address, for the scraper to read gigs from. Email
 * Routing hands that address's mail to `receiveMail`. Mail from a sender on
 * the review page's Mail tab (worker-mailers.ts), or from the owner
 * (MAIL_OWNER, a secret), is kept for the scraper: the raw message in R2 and
 * a row in D1 (schema in ../migrations). The rest, a private sender's
 * included, goes on to the owner, so a list's confirmation request reaches
 * them; the Mail tab lists it too, by sender and subject. A kept message that
 * looks like a list's request to confirm a subscription goes on to the owner
 * as well, so it isn't lost to the scraper when the sender is listed before
 * the owner subscribes. The scraper queues the gigs it finds as submissions:
 *
 *   GET  /api/mail       the messages waiting, oldest first (PUBLISH_TOKEN)
 *   GET  /api/mail/:id   one raw message
 *   POST /api/mail/:id   {status: done|ignored|failed|new, note?, queued?,
 *                        text?, log?}: what became of it, how many shows it
 *                        queued, the text the model read, and the log of
 *                        what became of each show in it.
 *                        Ignored deletes the message for good; new has the
 *                        scraper read it again.
 *
 * The Mail tab reads a message too (ADMIN_TOKEN):
 *
 *   GET  /api/admin/mail/:id           {text, log}: what the model read and
 *                                      what came of it, or nulls
 *   GET  /api/admin/mail/:id/original  the raw message, to save as .eml
 *   POST /api/admin/mail/:id           {action: again}: have the scraper read
 *                                      it again, after its sender's hints
 *                                      change
 *
 * /api/registry counts the messages waiting, so the scraper's one-minute
 * refresh notices new mail.
 */

import { sends } from "./submission";
import {
  hasBearer,
  jsonResponse,
  methodNotAllowed,
  readBody,
  unauthorized,
} from "./worker-http";
import { storedMailers } from "./worker-mailers";

export const MAIL_PATH = "/api/mail";
export const ADMIN_MAIL_PATH = "/api/admin/mail";

const MAX_SIZE = 4 * 1024 * 1024;
/** Past this many unread, mail is turned away, so a flood can't pile up. */
const MAX_WAITING = 100;
const SHOWN = 20;
const MAX_SUBJECT = 300;
const MAX_NOTE = 500;
const MAX_TEXT = 200_000;
/** A report's size: its text and log, at up to 4 bytes a character. */
const MAX_REPORT = 2 * 1024 * 1024;
/** Subjects of lists' requests to confirm a subscription, and their welcomes. */
const CONFIRMATION = /confirm|verif|activat|opt[- ]?in|subscription|welcome/i;
const ID = /^[0-9a-f-]{36}$/;
const STATUSES = ["new", "done", "ignored", "failed"] as const;

interface MailEnv {
  DB: D1Database;
  DATA: R2Bucket;
  PUBLISH_TOKEN?: string;
  /** The owner's address: their forwards are read, and others' mail goes to them. */
  MAIL_OWNER?: string;
}

/** The statement counting the messages waiting, as `n`. */
export function selectWaitingMail(db: D1Database): D1PreparedStatement {
  return db.prepare("SELECT COUNT(*) AS n FROM mail WHERE status = 'new'");
}

function rawKey(id: string): string {
  return `mail/${id}.eml`;
}

function textKey(id: string): string {
  return `mail/${id}.txt`;
}

function logKey(id: string): string {
  return `mail/${id}.log`;
}

/** The address in a From header: the one in angle brackets, or the whole. */
export function senderOf(from: string | null): string | null {
  const address = (from?.match(/<([^>]+)>/)?.[1] ?? from ?? "")
    .trim()
    .toLowerCase();
  return address.includes("@") ? address : null;
}

const ENCODED_WORD = /=\?([^?\s]+)\?([bq])\?([^?\s]*)\?=/gi;

/**
 * A header with its encoded words (RFC 2047) decoded, as mail sends text
 * that isn't ASCII: "=?utf-8?q?caf=C3=A9?=" is "café". Adjacent words are
 * decoded together, as one character may be split between two.
 */
export function decodeHeader(value: string): string {
  const words = new RegExp(`(?:${ENCODED_WORD.source}\\s*)+`, "gi");
  return value.replace(words, (run) => {
    let text = "";
    let charset = "";
    let bytes: number[] = [];
    const flush = () => {
      text += decodeBytes(bytes, charset);
      bytes = [];
    };
    for (const [, name, encoding, data] of run.matchAll(ENCODED_WORD)) {
      // Drop a language tag (RFC 2231): utf-8*en.
      const next = name.toLowerCase().split("*")[0];
      if (next !== charset) flush();
      charset = next;
      bytes.push(
        ...(encoding.toLowerCase() === "b" ? base64Bytes(data) : qBytes(data)),
      );
    }
    flush();
    // Whitespace after the last word belongs to the text that follows.
    return text + (run.match(/\s+$/)?.[0] ?? "");
  });
}

function qBytes(data: string): number[] {
  const bytes: number[] = [];
  for (let i = 0; i < data.length; i++) {
    const hex = data.slice(i + 1, i + 3);
    if (data[i] === "=" && /^[0-9a-f]{2}$/i.test(hex)) {
      bytes.push(Number.parseInt(hex, 16));
      i += 2;
    } else {
      bytes.push(data[i] === "_" ? 0x20 : data.charCodeAt(i));
    }
  }
  return bytes;
}

function base64Bytes(data: string): number[] {
  try {
    return [...atob(data)].map((c) => c.charCodeAt(0));
  } catch {
    return [];
  }
}

function decodeBytes(bytes: number[], charset: string): string {
  if (!bytes.length) return "";
  const array = new Uint8Array(bytes);
  try {
    return new TextDecoder(charset).decode(array);
  } catch {
    return new TextDecoder().decode(array);
  }
}

/**
 * Keeps a message for the scraper, unless it's too big or too many wait;
 * passes on to the owner what isn't for the scraper.
 */
export async function receiveMail(
  message: ForwardableEmailMessage,
  env: MailEnv,
): Promise<void> {
  // Newsletters come from a bounce address; the From header says who sent it.
  const sender =
    senderOf(message.headers.get("from")) ?? message.from.toLowerCase();
  const owner = env.MAIL_OWNER?.toLowerCase();
  const subject = decodeHeader(message.headers.get("subject") ?? "").slice(
    0,
    MAX_SUBJECT,
  );
  if (sender !== owner) {
    const mailer = (await storedMailers(env.DB)).find((m) => sends(m, sender));
    if (!mailer || mailer.private) {
      if (owner) {
        await message.forward(owner);
        const why = mailer
          ? `${mailer.name} is private`
          : "not from a sender on the Mail tab";
        await listPassed(env.DB, sender, subject, why);
      }
      return;
    }
  }
  if (message.rawSize > MAX_SIZE) {
    message.setReject("Message too large");
    return;
  }
  const waiting = await selectWaitingMail(env.DB).first<{ n: number }>();
  if ((waiting?.n ?? 0) >= MAX_WAITING) {
    message.setReject("Mailbox full; please try again later");
    return;
  }
  const id = crypto.randomUUID();
  const raw = await new Response(message.raw).arrayBuffer();
  await env.DATA.put(rawKey(id), raw, {
    httpMetadata: { contentType: "message/rfc822" },
  });
  await env.DB.prepare(
    "INSERT INTO mail (id, received, sender, subject) VALUES (?, ?, ?, ?)",
  )
    .bind(id, new Date().toISOString(), sender, subject)
    .run();
  if (owner && sender !== owner && CONFIRMATION.test(subject)) {
    try {
      await message.forward(owner);
    } catch (error) {
      console.error("couldn't pass a confirmation on to the owner", error);
    }
  }
}

/** Lists a message passed on to the owner: its sender and subject, never its text. */
async function listPassed(
  db: D1Database,
  sender: string,
  subject: string,
  why: string,
): Promise<void> {
  const now = new Date().toISOString();
  try {
    await db
      .prepare(
        `INSERT INTO mail (id, received, sender, subject, status, handled, note)
         VALUES (?, ?, ?, ?, 'passed', ?, ?)`,
      )
      .bind(crypto.randomUUID(), now, sender, subject, now, why)
      .run();
  } catch (error) {
    console.error("couldn't list mail passed on to the owner", error);
  }
}

async function report(
  request: Request,
  env: MailEnv,
  id: string,
): Promise<Response> {
  const body = await readBody(request, MAX_REPORT);
  if (body instanceof Response) return body;
  const status = STATUSES.find((s) => s === body.status);
  if (!status) {
    return jsonResponse(400, {
      error: `status must be ${STATUSES.join(", ")}`,
    });
  }
  const note =
    typeof body.note === "string" ? body.note.slice(0, MAX_NOTE) : null;
  const queued =
    Number.isSafeInteger(body.queued) && Number(body.queued) >= 0
      ? Number(body.queued)
      : null;
  const handled = status === "new" ? null : new Date().toISOString();
  const row = await env.DB.prepare(
    `UPDATE mail SET status = ?, handled = ?, note = ?, queued = ?
     WHERE id = ? AND status NOT IN ('ignored', 'passed') RETURNING *`,
  )
    .bind(status, handled, note, queued, id)
    .first();
  if (!row) return jsonResponse(404, { error: `No message ${id} to update.` });
  if (status === "ignored") {
    await env.DATA.delete([rawKey(id), textKey(id), logKey(id)]);
  } else {
    for (const [key, value] of [
      [textKey(id), body.text],
      [logKey(id), body.log],
    ] as const) {
      if (typeof value !== "string") continue;
      await env.DATA.put(key, value.slice(0, MAX_TEXT), {
        httpMetadata: { contentType: "text/plain; charset=utf-8" },
      });
    }
  }
  return jsonResponse(200, { mail: row });
}

/** A mail API request from the scraper; `rest` follows /api/mail. */
export async function routeMail(
  request: Request,
  env: MailEnv,
  rest: string,
): Promise<Response> {
  if (!(await hasBearer(request, env.PUBLISH_TOKEN))) {
    return unauthorized("publish");
  }
  const id = rest.replace(/^\//, "");
  if (id === "") {
    if (request.method !== "GET") return methodNotAllowed("GET");
    const { results } = await env.DB.prepare(
      `SELECT id, received, sender, subject FROM mail
       WHERE status = 'new' ORDER BY received LIMIT ${SHOWN}`,
    ).all();
    return jsonResponse(200, { mail: results });
  }
  if (!ID.test(id)) return jsonResponse(404, { error: "Not found." });
  if (request.method === "POST") return report(request, env, id);
  if (request.method !== "GET") return methodNotAllowed("GET, POST");
  const object = await env.DATA.get(rawKey(id));
  if (!object) return jsonResponse(404, { error: "Not found." });
  return new Response(object.body, {
    headers: { "content-type": "message/rfc822" },
  });
}

/** A Mail tab request for one message, already authorized; `rest` follows the path. */
export async function adminMail(
  request: Request,
  env: MailEnv,
  rest: string,
): Promise<Response> {
  const [id, part] = rest.slice(1).split("/");
  if (!ID.test(id) || (part !== undefined && part !== "original")) {
    return jsonResponse(404, { error: "Not found." });
  }
  if (request.method === "GET") {
    if (part) {
      const object = await env.DATA.get(rawKey(id));
      if (!object) return jsonResponse(404, { error: "Not kept." });
      return new Response(object.body, {
        headers: {
          "content-type": "message/rfc822",
          "content-disposition": `attachment; filename="${id}.eml"`,
        },
      });
    }
    const [text, log] = await Promise.all(
      [textKey(id), logKey(id)].map(async (key) => {
        const object = await env.DATA.get(key);
        return object ? object.text() : null;
      }),
    );
    return jsonResponse(200, { text, log });
  }
  if (request.method !== "POST" || part) return methodNotAllowed("GET, POST");
  const body = await readBody(request);
  if (body instanceof Response) return body;
  if (body.action !== "again") {
    return jsonResponse(400, { error: "action must be again" });
  }
  const row = await env.DB.prepare(
    `UPDATE mail SET status = 'new', handled = NULL, note = NULL, queued = NULL
     WHERE id = ? AND status IN ('done', 'failed') RETURNING *`,
  )
    .bind(id)
    .first();
  if (!row) return jsonResponse(404, { error: "No message to read again." });
  return jsonResponse(200, { mail: row });
}
