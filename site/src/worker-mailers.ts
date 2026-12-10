/**
 * The senders whose mail the scraper reads gigs from, stored in D1 and
 * edited on the review page's Mail tab, which also shows the latest mail and
 * what became of it (worker-mail.ts):
 *
 *   GET  /api/admin/mailers       the senders and the latest mail (ADMIN_TOKEN)
 *   POST /api/admin/mailers       add one
 *   POST /api/admin/mailers/:id   {action: save|delete, ...fields}
 *
 * /api/registry serves the senders to the scraper.
 */

import { type Mailer, validateMailer } from "./submission";
import {
  invalid,
  jsonResponse,
  methodNotAllowed,
  readBody,
} from "./worker-http";
import { listedVenues, type VenuesEnv } from "./worker-venues";

export const ADMIN_MAILERS_PATH = "/api/admin/mailers";

const COLUMNS =
  "id, name, senders, presenter, venue, url, hints, private, notes";
const SHOWN_MAIL = 30;

/** The statement that lists the mailers, by name. */
export function selectMailers(db: D1Database): D1PreparedStatement {
  return db.prepare(`SELECT ${COLUMNS} FROM mailers ORDER BY name`);
}

/** A stored mailer, its senders parsed. */
export function mailerOf(row: Record<string, unknown>): Mailer {
  return {
    ...row,
    senders: JSON.parse(String(row.senders)),
    private: row.private === 1,
  } as Mailer;
}

export async function storedMailers(db: D1Database): Promise<Mailer[]> {
  const { results } = await selectMailers(db).all();
  return results.map(mailerOf);
}

function values(m: Mailer): (string | number | null)[] {
  return [
    m.name,
    JSON.stringify(m.senders),
    m.presenter,
    m.venue,
    m.url,
    m.hints,
    m.private ? 1 : 0,
    m.notes,
  ];
}

async function validate(
  env: VenuesEnv,
  body: Record<string, unknown>,
  id?: string,
) {
  const mailers = await storedMailers(env.DB);
  const taken = new Set(mailers.map((m) => m.id).filter((m) => m !== id));
  const venues = await listedVenues(env);
  return validateMailer(id ? { ...body, mailer_id: id } : body, {
    taken,
    venues,
  });
}

async function add(
  env: VenuesEnv,
  body: Record<string, unknown>,
): Promise<Response> {
  const checked = await validate(env, body);
  if (!checked.ok) return invalid(checked.errors);
  const m = checked.value;
  await env.DB.prepare(
    `INSERT INTO mailers (${COLUMNS}, created_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(m.id, ...values(m), new Date().toISOString())
    .run();
  return jsonResponse(201, { mailer: m });
}

async function change(
  env: VenuesEnv,
  id: string,
  body: Record<string, unknown>,
): Promise<Response> {
  const exists = await env.DB.prepare("SELECT id FROM mailers WHERE id = ?")
    .bind(id)
    .first();
  if (!exists) return jsonResponse(404, { error: "No such sender." });
  if (body.action === "delete") {
    await env.DB.prepare("DELETE FROM mailers WHERE id = ?").bind(id).run();
    return jsonResponse(200, { deleted: id });
  }
  if (body.action !== "save") {
    return jsonResponse(400, { error: "action must be save or delete" });
  }
  const checked = await validate(env, body, id);
  if (!checked.ok) return invalid(checked.errors);
  await env.DB.prepare(
    `UPDATE mailers SET name = ?, senders = ?, presenter = ?, venue = ?,
     url = ?, hints = ?, private = ?, notes = ? WHERE id = ?`,
  )
    .bind(...values(checked.value), id)
    .run();
  return jsonResponse(200, { mailer: checked.value });
}

/** An admin mailers request, already authorized; `rest` follows the path. */
export async function adminMailers(
  request: Request,
  env: VenuesEnv,
  rest: string,
): Promise<Response> {
  const all = rest === "" || rest === "/";
  if (all && request.method === "GET") {
    const { results: mail } = await env.DB.prepare(
      `SELECT * FROM mail ORDER BY received DESC LIMIT ${SHOWN_MAIL}`,
    ).all();
    return jsonResponse(200, { mailers: await storedMailers(env.DB), mail });
  }
  if (request.method !== "POST") {
    return methodNotAllowed(all ? "GET, POST" : "POST");
  }
  const body = await readBody(request);
  if (body instanceof Response) return body;
  return all ? add(env, body) : change(env, rest.slice(1), body);
}
