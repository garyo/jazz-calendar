import type { Database } from "bun:sqlite";
import { beforeEach, describe, expect, test } from "bun:test";
import worker, { type Env } from "./worker";
import { decodeHeader, senderOf } from "./worker-mail";
import { fakeD1, freshDatabase } from "./worker-testing";

const PUBLISH = "publish-token";
const AUTH = { authorization: `Bearer ${PUBLISH}` };
const ADMIN = { authorization: "Bearer admin-token" };
const OWNER = "owner@example.net";

function rawFrom(from: string, subject = "Coming up in March"): string {
  return [
    `From: ${from}`,
    `Subject: ${subject}`,
    "",
    "The Fictional Quartet, Fri Mar 5 at 8pm.",
  ].join("\r\n");
}

const RAW = rawFrom("The Example Series <News@example.org>");

let db: Database;
let env: Env;
let objects: Map<string, ArrayBuffer | string>;
let forwarded: string[];

function fakeBucket(): R2Bucket {
  return {
    put: async (key: string, value: ArrayBuffer | string) => {
      objects.set(key, value);
    },
    get: async (key: string) => {
      const value = objects.get(key);
      return value
        ? {
            body: new Response(value).body,
            text: () => new Response(value).text(),
          }
        : null;
    },
    delete: async (keys: string | string[]) => {
      for (const key of [keys].flat()) objects.delete(key);
    },
  } as unknown as R2Bucket;
}

beforeEach(() => {
  db = freshDatabase();
  objects = new Map();
  forwarded = [];
  env = {
    ASSETS: { fetch: async () => new Response("asset") } as unknown as Fetcher,
    DATA: fakeBucket(),
    DB: fakeD1(db),
    PUBLISH_TOKEN: PUBLISH,
    ADMIN_TOKEN: "admin-token",
    MAIL_OWNER: OWNER,
  };
  const add = db.prepare(
    `INSERT INTO mailers (id, name, senders, private, created_at)
     VALUES (?, ?, ?, ?, '2026-12-01')`,
  );
  add.run("series", "The Example Series", '["news@example.org"]', 0);
  add.run("secret", "A Private Room", '["@private.example"]', 1);
});

const ctx = {
  waitUntil: () => {},
  passThroughOnException: () => {},
} as unknown as ExecutionContext;

/** Delivers a message as Email Routing would; returns why it was rejected, if it was. */
async function deliver(
  raw = RAW,
  rawSize = raw.length,
): Promise<string | null> {
  let rejected: string | null = null;
  const headers = new Headers();
  for (const line of raw.split("\r\n\r\n")[0].split("\r\n")) {
    const [name, ...value] = line.split(": ");
    headers.set(name, value.join(": "));
  }
  const message = {
    from: "bounce-123@mailer.example.net",
    to: "newsletters@bostonjazzcalendar.com",
    headers,
    raw: new Response(raw).body,
    rawSize,
    setReject: (reason: string) => {
      rejected = reason;
    },
    forward: async (to: string) => {
      forwarded.push(to);
    },
  } as unknown as ForwardableEmailMessage;
  await worker.email(message, env);
  return rejected;
}

function call(path: string, init?: RequestInit): Promise<Response> {
  return worker.fetch(
    new Request(`https://bostonjazzcalendar.com${path}`, init),
    env,
    ctx,
  );
}

async function waiting(): Promise<{ id: string; sender: string }[]> {
  const res = await call("/api/mail", { headers: AUTH });
  expect(res.status).toBe(200);
  return ((await res.json()) as { mail: { id: string; sender: string }[] })
    .mail;
}

function report(id: string, body: unknown): Promise<Response> {
  return call(`/api/mail/${id}`, {
    method: "POST",
    headers: { ...AUTH, "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

describe("senderOf", () => {
  test("takes the address from a From header", () => {
    expect(senderOf("The Example Series <News@Example.org>")).toBe(
      "news@example.org",
    );
    expect(senderOf("news@example.org")).toBe("news@example.org");
    expect(senderOf("Nobody")).toBeNull();
    expect(senderOf(null)).toBeNull();
  });
});

describe("decodeHeader", () => {
  test("decodes encoded words, joining those split mid-character", () => {
    expect(
      decodeHeader(
        "=?utf-8?q?Just_added!_The_Fictional_Lou?= =?utf-8?q?nge_=F0=9F=93=85?=",
      ),
    ).toBe("Just added! The Fictional Lounge 📅");
    // 📅 split between two base64 words.
    expect(decodeHeader("Jam =?UTF-8?B?8J8=?= =?UTF-8?B?k4U=?= tonight")).toBe(
      "Jam 📅 tonight",
    );
    expect(decodeHeader("=?iso-8859-1?q?Caf=E9?= Example")).toBe(
      "Café Example",
    );
  });

  test("leaves plain text and malformed words alone", () => {
    expect(decodeHeader("Coming up in March")).toBe("Coming up in March");
    expect(decodeHeader("Odd =?utf-8?x?abc?=")).toBe("Odd =?utf-8?x?abc?=");
    expect(decodeHeader("=?no-such-charset?q?Hi?=")).toBe("Hi");
  });
});

describe("receiving mail", () => {
  test("lists a message under its decoded subject", async () => {
    await deliver(rawFrom("news@example.org", "=?utf-8?q?Caf=C3=A9_jazz?="));
    expect(db.query("SELECT subject FROM mail").get()).toEqual({
      subject: "Café jazz",
    });
  });

  test("keeps the message and lists it under its From address", async () => {
    expect(await deliver()).toBeNull();
    const [message] = await waiting();
    expect(message).toMatchObject({
      sender: "news@example.org",
      subject: "Coming up in March",
    });
    const raw = await call(`/api/mail/${message.id}`, { headers: AUTH });
    expect(raw.headers.get("content-type")).toBe("message/rfc822");
    expect(await raw.text()).toBe(RAW);
  });

  test("keeps the owner's mail, such as a forward", async () => {
    await deliver(rawFrom(`Owner <${OWNER}>`));
    expect(await waiting()).toMatchObject([{ sender: OWNER }]);
    expect(forwarded).toEqual([]);
  });

  test("passes other mail on to the owner, a private sender's too", async () => {
    await deliver(rawFrom("stranger@example.com"));
    await deliver(rawFrom("Gigs <info@private.example>"));
    expect(forwarded).toEqual([OWNER, OWNER]);
    expect(await waiting()).toEqual([]);
    expect(objects.size).toBe(0);
    // Listed on the Mail tab by sender and subject, never read.
    expect(
      db.query("SELECT sender, status, note FROM mail ORDER BY sender").all(),
    ).toEqual([
      {
        sender: "info@private.example",
        status: "passed",
        note: "A Private Room is private",
      },
      {
        sender: "stranger@example.com",
        status: "passed",
        note: "not from a sender on the Mail tab",
      },
    ]);
    const [{ id }] = db.query("SELECT id FROM mail").all() as { id: string }[];
    expect((await report(id, { status: "done" })).status).toBe(404);
  });

  test("keeps a listed sender's confirmation request and passes it on too", async () => {
    await deliver(rawFrom("news@example.org", "Please Confirm Subscription"));
    expect(await waiting()).toHaveLength(1);
    expect(forwarded).toEqual([OWNER]);
    await deliver(); // an ordinary newsletter isn't passed on
    expect(forwarded).toEqual([OWNER]);
  });

  test("drops other mail when no owner is set", async () => {
    env.MAIL_OWNER = undefined;
    expect(await deliver(rawFrom("stranger@example.com"))).toBeNull();
    expect(forwarded).toEqual([]);
    expect(await waiting()).toEqual([]);
    expect(db.query("SELECT COUNT(*) AS n FROM mail").get()).toEqual({ n: 0 });
  });

  test("turns away a message that's too big", async () => {
    expect(await deliver(RAW, 5 * 1024 * 1024)).toBe("Message too large");
    expect(await waiting()).toEqual([]);
  });

  test("turns mail away once too much is waiting", async () => {
    for (let i = 0; i < 100; i++) await deliver();
    expect(await deliver()).toContain("Mailbox full");
  });

  test("counts what's waiting in the registry", async () => {
    await deliver();
    const res = await call("/api/registry", { headers: AUTH });
    expect(((await res.json()) as { mail: number }).mail).toBe(1);
  });
});

describe("the scraper's mail API", () => {
  test("needs the publish token", async () => {
    await deliver();
    const [{ id }] = await waiting();
    for (const path of ["/api/mail", `/api/mail/${id}`]) {
      expect((await call(path)).status).toBe(401);
    }
  });

  test("records what became of a message", async () => {
    await deliver();
    const [{ id }] = await waiting();
    const res = await report(id, {
      status: "done",
      note: "queued 1 gig",
      queued: 1,
    });
    expect(res.status).toBe(200);
    expect(await waiting()).toEqual([]);
    const row = () => db.query("SELECT status, note, queued FROM mail").get();
    expect(row()).toEqual({ status: "done", note: "queued 1 gig", queued: 1 });
    // Kept, so it can be read again.
    expect((await report(id, { status: "new" })).status).toBe(200);
    expect(await waiting()).toHaveLength(1);
    expect(row()).toEqual({ status: "new", note: null, queued: null });
    await report(id, { status: "done", queued: "many" });
    expect(row()).toMatchObject({ queued: null });
  });

  test("keeps the text the model read and the log, for the Mail tab", async () => {
    await deliver();
    const [{ id }] = await waiting();
    const shown = () =>
      call(`/api/admin/mail/${id}`, { headers: ADMIN }).then((r) => r.json());
    expect(await shown()).toEqual({ text: null, log: null });
    await report(id, {
      status: "done",
      note: "queued nothing",
      text: "Hi!",
      log: "The model listed 0 shows.",
    });
    expect(await shown()).toEqual({
      text: "Hi!",
      log: "The model listed 0 shows.",
    });
    const original = await call(`/api/admin/mail/${id}/original`, {
      headers: ADMIN,
    });
    expect(original.headers.get("content-type")).toBe("message/rfc822");
    expect(await original.text()).toBe(RAW);
    expect(
      (await call(`/api/admin/mail/${id}`, { headers: AUTH })).status,
    ).toBe(401);
  });

  test("takes a report with a long newsletter's text", async () => {
    await deliver();
    const [{ id }] = await waiting();
    const text = "A long newsletter. ".repeat(6000);
    const res = await report(id, { status: "done", queued: 0, text });
    expect(res.status).toBe(200);
    expect(await waiting()).toEqual([]);
  });

  test("deletes an ignored message for good", async () => {
    await deliver();
    const [{ id }] = await waiting();
    expect((await report(id, { status: "ignored" })).status).toBe(200);
    expect(objects.size).toBe(0);
    expect((await call(`/api/mail/${id}`, { headers: AUTH })).status).toBe(404);
    expect((await report(id, { status: "new" })).status).toBe(404);
  });

  test("rejects an unknown status or id", async () => {
    await deliver();
    const [{ id }] = await waiting();
    expect((await report(id, { status: "lost" })).status).toBe(400);
    expect((await call("/api/mail/nope", { headers: AUTH })).status).toBe(404);
  });
});
