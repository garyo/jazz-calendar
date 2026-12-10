/**
 * Mail to the newsletters address, for the scraper to read gigs from. Email
 * Routing hands that address's mail to `receiveMail`, which keeps the raw
 * message in R2 and a row in D1 (schema in ../migrations). The scraper
 * decides whose mail it reads (data/mailers.yaml) and queues the gigs it
 * finds as submissions:
 *
 *   GET  /api/mail       the messages waiting, oldest first (PUBLISH_TOKEN)
 *   GET  /api/mail/:id   one raw message
 *   POST /api/mail/:id   {status: done|ignored|failed|new, note?}: what
 *                        became of it. Ignored deletes the message for good;
 *                        new has the scraper read it again.
 *
 * /api/registry counts the messages waiting, so the scraper's one-minute
 * refresh notices new mail.
 */

import {
  hasBearer,
  jsonResponse,
  methodNotAllowed,
  readBody,
  unauthorized,
} from "./worker-http";

export const MAIL_PATH = "/api/mail";

const MAX_SIZE = 4 * 1024 * 1024;
/** Past this many unread, mail is turned away, so a flood can't pile up. */
const MAX_WAITING = 100;
const SHOWN = 20;
const MAX_SUBJECT = 300;
const MAX_NOTE = 500;
const ID = /^[0-9a-f-]{36}$/;
const STATUSES = ["new", "done", "ignored", "failed"] as const;

interface MailEnv {
  DB: D1Database;
  DATA: R2Bucket;
  PUBLISH_TOKEN?: string;
}

/** The statement counting the messages waiting, as `n`. */
export function selectWaitingMail(db: D1Database): D1PreparedStatement {
  return db.prepare("SELECT COUNT(*) AS n FROM mail WHERE status = 'new'");
}

function rawKey(id: string): string {
  return `mail/${id}.eml`;
}

/** The address in a From header: the one in angle brackets, or the whole. */
export function senderOf(from: string | null): string | null {
  const address = (from?.match(/<([^>]+)>/)?.[1] ?? from ?? "")
    .trim()
    .toLowerCase();
  return address.includes("@") ? address : null;
}

/** Keeps a message for the scraper, unless it's too big or too many wait. */
export async function receiveMail(
  message: ForwardableEmailMessage,
  env: MailEnv,
): Promise<void> {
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
  // Newsletters come from a bounce address; the From header says who sent it.
  const sender =
    senderOf(message.headers.get("from")) ?? message.from.toLowerCase();
  const subject = (message.headers.get("subject") ?? "").slice(0, MAX_SUBJECT);
  await env.DB.prepare(
    "INSERT INTO mail (id, received, sender, subject) VALUES (?, ?, ?, ?)",
  )
    .bind(id, new Date().toISOString(), sender, subject)
    .run();
}

async function report(
  request: Request,
  env: MailEnv,
  id: string,
): Promise<Response> {
  const body = await readBody(request);
  if (body instanceof Response) return body;
  const status = STATUSES.find((s) => s === body.status);
  if (!status) {
    return jsonResponse(400, {
      error: `status must be ${STATUSES.join(", ")}`,
    });
  }
  const note =
    typeof body.note === "string" ? body.note.slice(0, MAX_NOTE) : null;
  const handled = status === "new" ? null : new Date().toISOString();
  const row = await env.DB.prepare(
    `UPDATE mail SET status = ?, handled = ?, note = ?
     WHERE id = ? AND status != 'ignored' RETURNING *`,
  )
    .bind(status, handled, note, id)
    .first();
  if (!row) return jsonResponse(404, { error: `No message ${id} to update.` });
  if (status === "ignored") await env.DATA.delete(rawKey(id));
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
