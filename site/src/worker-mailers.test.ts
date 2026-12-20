import type { Database } from "bun:sqlite";
import { beforeEach, describe, expect, test } from "bun:test";
import { sends, validateMailer } from "./submission";
import worker, { type Env } from "./worker";
import { fakeD1, freshDatabase } from "./worker-testing";

const ADMIN = "admin-token";
const PUBLISH = "publish-token";

let db: Database;
let env: Env;

beforeEach(() => {
  db = freshDatabase();
  env = {
    ASSETS: { fetch: async () => new Response("asset") } as unknown as Fetcher,
    DATA: {
      get: async (key: string) =>
        key === "events.json"
          ? { json: async () => ({ venues: [{ id: "example-room" }] }) }
          : null,
    } as unknown as R2Bucket,
    DB: fakeD1(db),
    ADMIN_TOKEN: ADMIN,
    PUBLISH_TOKEN: PUBLISH,
  };
});

const ctx = {
  waitUntil: () => {},
  passThroughOnException: () => {},
} as unknown as ExecutionContext;

function call(path: string, body?: unknown, token = ADMIN): Promise<Response> {
  return worker.fetch(
    new Request(`https://bostonjazzcalendar.com${path}`, {
      method: body ? "POST" : "GET",
      headers: {
        authorization: `Bearer ${token}`,
        ...(body ? { "content-type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    }),
    env,
    ctx,
  );
}

const SERIES = {
  mailer_id: "example-series",
  mailer_name: "The Example Series",
  senders: "News@example.org, @lists.example.org",
  presenter: "The Example Series",
  venue: "example-room",
  url: "https://example.org/",
  hints: "One show per block.",
  private: false,
};

async function listed(): Promise<{
  mailers: { id: string; senders: string[]; private: boolean }[];
  mail: unknown[];
}> {
  return (await call("/api/admin/mailers")).json();
}

describe("validateMailer", () => {
  const ctx = { taken: new Set(["taken"]), venues: new Set(["example-room"]) };

  test("reads the senders as a list, lowercased", () => {
    const checked = validateMailer(SERIES, ctx);
    expect(checked.ok && checked.value.senders).toEqual([
      "news@example.org",
      "@lists.example.org",
    ]);
  });

  test("names what needs fixing", () => {
    const checked = validateMailer(
      { ...SERIES, mailer_id: "taken", senders: "not an address", venue: "x" },
      ctx,
    );
    expect(checked.ok ? null : Object.keys(checked.errors).sort()).toEqual([
      "mailer_id",
      "senders",
      "venue",
    ]);
  });

  test("sends matches addresses, domains and their subdomains", () => {
    const mailer = { senders: ["news@example.org", "@lists.example.org"] };
    expect(sends(mailer, "NEWS@example.org")).toBe(true);
    expect(sends(mailer, "anyone@lists.example.org")).toBe(true);
    expect(sends(mailer, "orders@mail.lists.example.org")).toBe(true);
    expect(sends(mailer, "other@example.org")).toBe(false);
    expect(sends(mailer, "anyone@otherlists.example.org")).toBe(false);
  });
});

describe("the Mail tab's API", () => {
  test("needs the admin token", async () => {
    expect((await call("/api/admin/mailers", undefined, PUBLISH)).status).toBe(
      401,
    );
  });

  test("adds, saves and deletes a sender", async () => {
    expect((await call("/api/admin/mailers", SERIES)).status).toBe(201);
    expect((await call("/api/admin/mailers", SERIES)).status).toBe(400);
    const saved = await call("/api/admin/mailers/example-series", {
      ...SERIES,
      action: "save",
      senders: "news@example.org",
      private: true,
    });
    expect(saved.status).toBe(200);
    expect((await listed()).mailers).toMatchObject([
      { id: "example-series", senders: ["news@example.org"], private: true },
    ]);
    const gone = await call("/api/admin/mailers/example-series", {
      action: "delete",
    });
    expect(gone.status).toBe(200);
    expect((await listed()).mailers).toEqual([]);
  });

  test("serves the senders to the scraper in the registry", async () => {
    await call("/api/admin/mailers", SERIES);
    const res = await call("/api/registry", undefined, PUBLISH);
    const { mailers } = (await res.json()) as { mailers: unknown[] };
    expect(mailers).toEqual([
      {
        id: "example-series",
        name: "The Example Series",
        senders: ["news@example.org", "@lists.example.org"],
        presenter: "The Example Series",
        venue: "example-room",
        url: "https://example.org/",
        hints: "One show per block.",
        private: false,
        notes: null,
      },
    ]);
  });

  test("lists the latest mail and reads a message again", async () => {
    const id = "00000000-0000-4000-8000-000000000001";
    db.prepare(
      `INSERT INTO mail (id, received, sender, subject, status, note)
       VALUES (?, '2026-12-01T12:00:00Z', 'news@example.org', 'March', 'done', 'queued nothing')`,
    ).run(id);
    expect((await listed()).mail).toMatchObject([{ id, status: "done" }]);
    const again = await call(`/api/admin/mail/${id}`, { action: "again" });
    expect(again.status).toBe(200);
    expect(db.query("SELECT status, note FROM mail").get()).toEqual({
      status: "new",
      note: null,
    });
    // Already waiting: nothing to do.
    expect(
      (await call(`/api/admin/mail/${id}`, { action: "again" })).status,
    ).toBe(404);
  });
});
