/** Test helpers: D1 over an in-memory SQLite database holding the site's schema. */

import { Database } from "bun:sqlite";

const migrations = new URL("../migrations/", import.meta.url).pathname;
const schema = (
  await Promise.all(
    [...new Bun.Glob("*.sql").scanSync(migrations)]
      .sort()
      .map((name) => Bun.file(migrations + name).text()),
  )
).join("\n");

/** An in-memory database with every migration applied. */
export function freshDatabase(): Database {
  const db = new Database(":memory:");
  db.exec(schema);
  return db;
}

/** D1's statement API over an in-memory SQLite database. */
export function fakeD1(db: Database): D1Database {
  type Value = string | number | null;
  const statement = (sql: string, args: Value[] = []) => ({
    bind: (...values: Value[]) => statement(sql, values),
    run: async () => {
      db.query(sql).run(...args);
      return { success: true, results: [] };
    },
    first: async () => db.query(sql).get(...args) ?? null,
    all: async () => ({ success: true, results: db.query(sql).all(...args) }),
  });
  type Statement = ReturnType<typeof statement>;
  return {
    prepare: (sql: string) => statement(sql),
    batch: async (statements: Statement[]) => {
      const results = [];
      db.run("BEGIN");
      try {
        for (const s of statements) results.push(await s.all());
        db.run("COMMIT");
      } catch (error) {
        db.run("ROLLBACK");
        throw error;
      }
      return results;
    },
  } as unknown as D1Database;
}
