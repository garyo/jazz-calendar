/**
 * The owner's review page for submissions and the venues added with them
 * (public/admin.html). The admin
 * token is kept in sessionStorage when allowed, so it lasts until the tab
 * closes; every API call sends it.
 */

import { byId, type Child, h, safeUrl } from "./dom";
import {
  alreadyListed,
  byName,
  listedText,
  matchesTerms,
  searchTerms,
} from "./listings";
import type { Run } from "./runs";
import {
  type FieldErrors,
  type Hidden,
  type Mailer,
  type MailMessage,
  OTHER_VENUE,
  type ReviewAct,
  type Ruled,
  type Ruling,
  repeatsOf,
  STATUSES,
  type Status,
  type Submission,
  scheduleText,
  venueSlug,
} from "./submission";
import { showFieldErrors, showGroup, venueOptions } from "./submit";
import {
  addDays,
  dayKey,
  formatDate,
  formatWallClock,
  TIME_ZONE,
} from "./time";
import type {
  CalendarEvent,
  EventsFile,
  Regular,
  StatusFile,
  Venue,
} from "./types";

const TOKEN_KEY = "admin-token";
const API = "/api/admin/submissions";
const VENUES_API = "/api/admin/venues";
const HIDDEN_API = "/api/admin/hidden";
const REVIEW_API = "/api/admin/review";
const RULINGS_API = "/api/admin/rulings";
const RUNS_API = "/api/admin/runs";
const MAILERS_API = "/api/admin/mailers";
const MAIL_API = "/api/admin/mail";
/** How often the Runs tab checks on a run that's waiting or running. */
const RUN_POLL_MS = 15_000;
/** A regular not confirmed for this many days is due a check. */
const RECHECK_DAYS = 90;

const REPEATS: [string, string][] = [
  ["once", "One night"],
  ["weekly", "Every week"],
  ["monthly", "Some weeks of the month"],
];
const DAYS: [string, string][] = [
  ["mon", "Mon"],
  ["tue", "Tue"],
  ["wed", "Wed"],
  ["thu", "Thu"],
  ["fri", "Fri"],
  ["sat", "Sat"],
  ["sun", "Sun"],
];
const WEEKS: [string, string][] = [
  ["1", "1st"],
  ["2", "2nd"],
  ["3", "3rd"],
  ["4", "4th"],
  ["5", "5th"],
  ["-1", "Last"],
];
const JAZZ_LEVELS: [string, string][] = [
  ["", "Choose…"],
  ["dedicated", "Dedicated: a jazz room"],
  ["regular", "Regular: books jazz often"],
  ["occasional", "Occasional"],
];
const VENUE_FIELDS = [
  "venue_id",
  "venue_name",
  "venue_address",
  "venue_town",
  "venue_neighborhood",
  "venue_url",
  "venue_jazz_level",
];

const signin = byId<HTMLFormElement>("signin");
const tokenInput = byId<HTMLInputElement>("admin-token");
const signinStatus = byId<HTMLElement>("signin-status");
const review = byId<HTMLElement>("review");
const list = byId<HTMLOListElement>("review-list");
const reviewStatus = byId<HTMLElement>("review-status");
const search = byId<HTMLInputElement>("review-search");
const searchCount = byId<HTMLElement>("review-search-count");

let token = readToken();
/** Every listed venue: the feed's and those added here. */
let venues = new Map<string, Venue>();
/** The venues added here, which this page can change. */
let added: Venue[] = [];
/** Each source's name for people, by id, from the feed's credits. */
let sourceNames = new Map<string, string>();
/** What the calendar lists now, to show what a pending submission may repeat. */
let listings: { events: CalendarEvent[]; regulars: Regular[] } = {
  events: [],
  regulars: [],
};
const PAGES = ["acts", "venues", "hidden", "runs", "mail"] as const;
let tab: Status | (typeof PAGES)[number] = "pending";
/** The kind of message the Mail tab shows: a MailKind, or all. */
let mailShown = "all";

function readToken(): string {
  try {
    return sessionStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

function saveToken(value: string): void {
  token = value;
  try {
    if (value) sessionStorage.setItem(TOKEN_KEY, value);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    // Without storage the token lasts until the page closes.
  }
}

function showSignin(message = ""): void {
  saveToken("");
  review.hidden = true;
  signin.hidden = false;
  signinStatus.textContent = message;
  tokenInput.focus();
}

class Unauthorized extends Error {}

interface ApiResult {
  status: number;
  body: {
    error?: string;
    fields?: FieldErrors;
    submissions?: Submission[];
    submission?: Submission;
    venues?: Venue[];
    hidden?: Hidden[];
    acts?: ReviewAct[];
    rulings?: Ruling[];
    runs?: Run[];
    mailers?: Mailer[];
    mail?: MailMessage[];
    text?: string | null;
    log?: string | null;
  };
}

async function api(path: string, body?: unknown): Promise<ApiResult> {
  const headers: Record<string, string> = { authorization: `Bearer ${token}` };
  if (body) headers["content-type"] = "application/json";
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 401) throw new Unauthorized();
  return {
    status: response.status,
    body: await response.json().catch(() => ({})),
  };
}

const stampFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: TIME_ZONE,
  dateStyle: "medium",
  timeStyle: "short",
});

function stamp(iso: string): string {
  return stampFormat.format(new Date(iso));
}

function when(s: Submission): string {
  if (s.kind === "regular") return scheduleText(s);
  const day = formatDate(s.date ?? "") ?? s.date;
  if (!s.start_time) return `${day}, time TBA`;
  const end = s.end_time ? `–${formatWallClock(s.end_time)}` : "";
  return `${day}, ${formatWallClock(s.start_time)}${end}`;
}

function where(s: Submission): string {
  const venue = s.venue ? venues.get(s.venue) : undefined;
  if (venue) return `${venue.name}, ${venue.town}`;
  return s.venue ?? `${s.venue_name}, ${s.venue_town} (not listed)`;
}

function link(href: string, text: string): Node {
  const safe = safeUrl(href);
  return safe
    ? h("a", { href: safe, target: "_blank", rel: "noopener noreferrer" }, text)
    : document.createTextNode(text);
}

function input(
  name: string,
  value: string | null | undefined,
  type = "text",
): HTMLInputElement {
  return h("input", { name, type, value: value ?? "", autocomplete: "off" });
}

function select(
  name: string,
  options: [string, string][],
  value: string,
): HTMLSelectElement {
  const el = h(
    "select",
    { name },
    ...options.map(([v, label]) => h("option", { value: v }, label)),
  );
  el.value = value;
  return el;
}

function field(label: string, control: HTMLElement, wide = false): HTMLElement {
  return h(
    "label",
    { class: wide ? "form-field form-field-wide" : "form-field" },
    h("span", { class: "form-label" }, label),
    control,
  );
}

/** A row of checkboxes, as a field. */
function checkboxes(
  name: string,
  legend: string,
  options: [string, string][],
  chosen: readonly (string | number)[],
): HTMLElement {
  const picked = new Set(chosen.map(String));
  return h(
    "fieldset",
    { class: "form-field form-field-wide form-choices" },
    h("legend", { class: "form-label" }, legend),
    h(
      "div",
      { class: "form-checks" },
      ...options.map(([value, label]) => {
        const box = h("input", { type: "checkbox", name, value });
        box.checked = picked.has(value);
        return h("label", { class: "form-check" }, box, label);
      }),
    ),
  );
}

function venueSelect(s: Submission): HTMLSelectElement {
  const el = h(
    "select",
    { name: "venue" },
    h("option", { value: "" }, "Choose a listed venue…"),
    ...venueOptions(venues.values()),
  );
  if (s.venue && !venues.has(s.venue)) {
    el.append(h("option", { value: s.venue }, s.venue));
  }
  if (!s.venue) {
    el.append(h("option", { value: OTHER_VENUE }, "Add it as a new venue…"));
  }
  el.value = s.venue ?? OTHER_VENUE;
  return el;
}

/** A venue's fields, named as the API takes them. */
function venueFields(v: Partial<Venue>, newId: boolean): HTMLElement[] {
  const id = input("venue_id", v.id);
  id.readOnly = !newId;
  return [
    field("Name", input("venue_name", v.name), true),
    field("Id", id),
    field("Jazz", select("venue_jazz_level", JAZZ_LEVELS, v.jazz_level ?? "")),
    field("Street address", input("venue_address", v.address), true),
    field("Town", input("venue_town", v.town)),
    field("Neighborhood", input("venue_neighborhood", v.neighborhood)),
    field("Website", input("venue_url", v.url, "url"), true),
  ];
}

function relevanceChoice(s: Submission): Node {
  const radio = (value: string, label: string) => {
    const el = h("input", { type: "radio", name: "relevance", value });
    el.checked = s.relevance === value;
    return h("label", { class: "form-check" }, el, label);
  };
  return h(
    "fieldset",
    { class: "review-relevance form-field" },
    h("legend", { class: "form-label" }, "Relevance"),
    radio("jazz", "Jazz"),
    radio("adjacent", "Jazz-adjacent"),
  );
}

/** When an approved regular was last confirmed, flagged once it's due a check. */
function confirmation(s: Submission): Node | null {
  if (s.kind !== "regular" || s.status !== "approved" || !s.checked) {
    return null;
  }
  const due = s.checked <= addDays(dayKey(new Date()), -RECHECK_DAYS);
  const text = `Last confirmed running ${formatDate(s.checked) ?? s.checked}.`;
  return due
    ? h("p", { class: "review-flag" }, `${text} Check it still runs.`)
    : h("p", { class: "form-hint" }, text);
}

/** What a pending submission may repeat that the calendar already lists. */
function listedFlag(s: Submission): Node | null {
  if (s.status !== "pending") return null;
  const { events, regulars } = listings;
  const today = dayKey(new Date());
  const listed = alreadyListed(s, events, regulars, today);
  if (listed.length === 0) return null;
  const when = s.date ? "that night" : "on those days";
  return h(
    "p",
    { class: "review-flag" },
    `Already listed there ${when}: ${listedText(listed)}.`,
  );
}

/** A list item holding a card, found by searching for any of `texts`. */
function card(content: Node, ...texts: (string | null)[]): HTMLLIElement {
  const search = texts.filter(Boolean).join(" ");
  return h("li", { class: "review-card", "data-search": search }, content);
}

/**
 * A card's content folded to one line, `head`, until opened; `opened` runs
 * the first time it opens.
 */
function folding(
  head: Child[],
  body: Node,
  opened?: () => void,
): HTMLDetailsElement {
  const fold = h("details", { class: "fold" }, h("summary", {}, ...head), body);
  if (opened) {
    fold.addEventListener("toggle", function first() {
      if (!fold.open) return;
      fold.removeEventListener("toggle", first);
      opened();
    });
  }
  return fold;
}

/**
 * Hides the cards that don't match the search, or (on the Mail tab) aren't
 * of the kind shown, and says how many match.
 */
function applySearch(): void {
  const terms = searchTerms(search.value);
  const cards = list.querySelectorAll<HTMLElement>("[data-search]");
  let shown = 0;
  for (const item of cards) {
    const { kind } = item.dataset;
    item.hidden =
      !matchesTerms([item.dataset.search ?? ""], terms) ||
      (kind !== undefined && mailShown !== "all" && kind !== mailShown);
    if (!item.hidden) shown += 1;
  }
  searchCount.textContent = terms.length
    ? `${shown} of ${cards.length} match`
    : "";
}

function button(label: string, value: string, primary = false): Node {
  const kind = primary ? "button button-primary" : "button";
  return h("button", { type: "submit", class: kind, value }, label);
}

function renderCard(s: Submission): HTMLLIElement {
  const tba = h("input", { type: "checkbox", name: "time_tba" });
  tba.checked = s.start_time === null;
  const unlisted = s.venue === null;
  const meta = h(
    "header",
    { class: "review-meta" },
    h(
      "p",
      { class: "review-when" },
      h("strong", {}, when(s)),
      ` · ${where(s)}`,
    ),
    h(
      "p",
      {},
      `Sent ${stamp(s.created_at)} by ${s.submitter_name} `,
      h(
        "a",
        { href: `mailto:${encodeURIComponent(s.submitter_email)}` },
        `<${s.submitter_email}>`,
      ),
    ),
    h(
      "p",
      {},
      "Link to verify the gig (the listing links here too): ",
      link(s.url, s.url),
    ),
    s.notes && h("blockquote", { class: "review-notes" }, s.notes),
    s.reviewed_at &&
      h("p", { class: "form-hint" }, `Reviewed ${stamp(s.reviewed_at)}`),
    confirmation(s),
    listedFlag(s),
  );
  const repeats = select("repeats", REPEATS, repeatsOf(s));
  const date = field("Date", input("date", s.date, "date"));
  const days = checkboxes("days", "Days", DAYS, s.days ?? []);
  const weeks = checkboxes("nth", "Which weeks", WEEKS, s.nth ?? []);
  const price = field("Price", input("price", s.price));
  const presenter = field("Presented by", input("presenter", s.presenter));
  const venue = venueSelect(s);
  const newVenue =
    unlisted &&
    h(
      "fieldset",
      { class: "review-fields review-new-venue form-field-wide" },
      h("legend", { class: "form-label" }, "New venue"),
      ...venueFields(
        {
          id: venueSlug(s.venue_name ?? ""),
          name: s.venue_name ?? "",
          address: s.venue_address,
          town: s.venue_town ?? "",
          url: s.venue_url,
        },
        true,
      ),
    );
  const sync = () => {
    showGroup(date, repeats.value === "once");
    showGroup(price, repeats.value === "once");
    showGroup(presenter, repeats.value === "once");
    showGroup(days, repeats.value !== "once");
    showGroup(weeks, repeats.value === "monthly");
    if (newVenue) showGroup(newVenue, venue.value === OTHER_VENUE);
  };
  const approved = s.status === "approved";
  const outcome = h("p", { class: "submit-status", role: "status" });
  const form = h(
    "form",
    { id: `review-${s.id}`, novalidate: "" },
    meta,
    h(
      "div",
      { class: "review-fields" },
      field("Title", input("title", s.title), true),
      field("How often", repeats),
      date,
      days,
      weeks,
      field("Starts", input("start_time", s.start_time, "time")),
      field("Ends", input("end_time", s.end_time, "time")),
      h("label", { class: "form-check" }, tba, "Time TBA"),
      field("Venue", venue, true),
      newVenue,
      price,
      presenter,
      relevanceChoice(s),
      field(
        "Editor note (private)",
        h("textarea", { name: "editor_note", rows: "2" }, s.editor_note ?? ""),
        true,
      ),
    ),
    h(
      "div",
      { class: "review-actions" },
      button(approved ? "Save changes" : "Approve", "approve", true),
      approved && s.kind === "regular" && button("Still running", "confirm"),
      s.status !== "rejected" &&
        button(approved ? "Unpublish" : "Reject", "reject"),
      outcome,
    ),
  );
  sync();
  form.addEventListener("change", sync);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const action = (event.submitter as HTMLButtonElement | null)?.value;
    if (action === "approve" || action === "reject" || action === "confirm") {
      void act(form, s, action, outcome);
    }
  });
  return card(
    form,
    s.title,
    where(s),
    when(s),
    s.submitter_name,
    s.submitter_email,
    s.notes,
    s.editor_note,
  );
}

/** The form's text fields by name; fields hidden (so disabled) are left out. */
function texts(data: FormData, names: string[]): Record<string, string> {
  return Object.fromEntries(
    names
      .filter((name) => data.has(name))
      .map((name) => [name, data.get(name)?.toString() ?? ""]),
  );
}

function edits(form: HTMLFormElement): Record<string, unknown> {
  const data = new FormData(form);
  return {
    ...texts(data, [
      "title",
      "repeats",
      "date",
      "start_time",
      "end_time",
      "venue",
      "price",
      "presenter",
      "editor_note",
      ...VENUE_FIELDS,
    ]),
    days: data.getAll("days"),
    nth: data.getAll("nth").map(Number),
    time_tba: data.has("time_tba"),
    relevance: data.get("relevance"),
  };
}

/**
 * Sends one card's change. On success reloads the tab, saying what was done,
 * and when the change takes the card off this tab (`leaves`), first plays it
 * out; otherwise shows what went wrong on the card.
 */
async function send(
  form: HTMLFormElement,
  outcome: HTMLElement,
  path: string,
  body: unknown,
  done: (result: ApiResult) => string,
  leaves = false,
): Promise<void> {
  outcome.textContent = "Saving…";
  outcome.dataset.kind = "info";
  try {
    const result = await api(path, body);
    showFieldErrors(form, result.body.fields ?? {});
    if (result.status === 200 || result.status === 201) {
      const message = done(result);
      outcome.textContent = `✓ ${message}`;
      const card = form.closest("li");
      await load(message, leaves && card ? leave(card) : undefined);
      return;
    }
    outcome.textContent = result.body.error ?? `Error ${result.status}`;
    outcome.dataset.kind = "error";
  } catch (error) {
    if (error instanceof Unauthorized) return showSignin("Sign in again.");
    outcome.textContent = "Couldn’t reach the site.";
    outcome.dataset.kind = "error";
  }
}

/**
 * Plays a card off the list: it slides aside and fades, then the space it
 * held closes. The list is a flex column, so the negative margin takes up the
 * gap below the card too.
 */
async function leave(card: HTMLElement): Promise<void> {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  await card.animate([{}, { opacity: 0, transform: "translateX(2rem)" }], {
    duration: 350,
    delay: 250,
    easing: "ease-in",
    fill: "forwards",
  }).finished;
  card.style.overflow = "hidden";
  const gap = getComputedStyle(list).rowGap;
  await card.animate(
    [
      { height: `${card.offsetHeight}px` },
      {
        height: "0",
        paddingBlock: "0",
        borderWidth: "0",
        marginBottom: `-${gap}`,
      },
    ],
    { duration: 250, easing: "ease-out", fill: "forwards" },
  ).finished;
}

const DONE = {
  approve: "Approved",
  reject: "Rejected",
  confirm: "Confirmed",
} as const;

function act(
  form: HTMLFormElement,
  s: Submission,
  action: keyof typeof DONE,
  outcome: HTMLElement,
): Promise<void> {
  const changes = edits(form);
  const body =
    action === "approve"
      ? { action, edits: changes }
      : action === "reject"
        ? { action, edits: { editor_note: changes.editor_note } }
        : { action };
  return send(
    form,
    outcome,
    `${API}/${s.id}`,
    body,
    (result) =>
      `${DONE[action]} “${result.body.submission?.title ?? s.title}”.`,
    action !== "confirm",
  );
}

/** A card for a venue added here, or for adding one when `v` is null. */
function renderVenue(v: Venue | null): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  const form = h(
    "form",
    { novalidate: "" },
    v
      ? h(
          "p",
          { class: "review-when" },
          h("strong", {}, v.name),
          ` · ${v.town}`,
        )
      : h("p", { class: "review-when" }, h("strong", {}, "Add a venue")),
    h("div", { class: "review-fields" }, ...venueFields(v ?? {}, v === null)),
    h(
      "div",
      { class: "review-actions" },
      ...(v
        ? [button("Save", "save", true), button("Delete", "delete")]
        : [button("Add", "add", true)]),
      outcome,
    ),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const action = (event.submitter as HTMLButtonElement | null)?.value;
    const fields = texts(new FormData(form), VENUE_FIELDS);
    const name = fields.venue_name || v?.name;
    if (!v) {
      void send(form, outcome, VENUES_API, fields, () => `Added ${name}.`);
    } else if (action === "save" || action === "delete") {
      const path = `${VENUES_API}/${encodeURIComponent(v.id)}`;
      const done = action === "save" ? "Saved" : "Deleted";
      void send(
        form,
        outcome,
        path,
        { action, ...fields },
        () => `${done} ${name}.`,
        action === "delete",
      );
    }
  });
  return v
    ? card(form, v.name, v.town, v.id, v.neighborhood ?? null)
    : h("li", { class: "review-card" }, form);
}

/** A card for a hidden listing, or for hiding one when `entry` is null. */
function renderHidden(entry: Hidden | null): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  if (entry) {
    const venue = entry.venue
      ? (venues.get(entry.venue)?.name ?? entry.venue)
      : "any venue";
    const night = entry.night
      ? (formatDate(entry.night) ?? entry.night)
      : "any night";
    const form = h(
      "form",
      { novalidate: "" },
      h(
        "p",
        { class: "review-when" },
        h("strong", {}, entry.title ? `“${entry.title}”` : "Every listing"),
        ` · ${venue} · ${night}`,
      ),
      h(
        "p",
        { class: "form-hint" },
        `Hidden since ${formatDate(entry.requested) ?? entry.requested}.`,
      ),
      entry.note && h("blockquote", { class: "review-notes" }, entry.note),
      h(
        "div",
        { class: "review-actions" },
        button("Show again", "delete"),
        outcome,
      ),
    );
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const path = `${HIDDEN_API}/${entry.id}`;
      void send(
        form,
        outcome,
        path,
        { action: "delete" },
        () => "Shown again.",
        true,
      );
    });
    return card(form, entry.title, venue, entry.note);
  }
  const venue = h(
    "select",
    { name: "venue" },
    h("option", { value: "" }, "Any venue"),
    ...venueOptions(venues.values()),
  );
  const form = h(
    "form",
    { novalidate: "" },
    h("p", { class: "review-when" }, h("strong", {}, "Hide listings")),
    h(
      "p",
      { class: "form-hint" },
      "Every field given must match. Title words match whole words, ignoring case: “Pat Example” alone hides every listing with that name, at any venue, and their weekly series. Hidden listings leave the site within a minute or two.",
    ),
    h(
      "div",
      { class: "review-fields" },
      field("Words in the title", input("title", null), true),
      field("Venue", venue),
      field("Night", input("night", null, "date")),
      field(
        "Private note: who asked, and how",
        h("textarea", { name: "note", rows: "2" }),
        true,
      ),
    ),
    h(
      "div",
      { class: "review-actions" },
      button("Hide", "hide", true),
      outcome,
    ),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const fields = texts(new FormData(form), [
      "title",
      "venue",
      "night",
      "note",
    ]);
    void send(form, outcome, HIDDEN_API, fields, () => "Hidden.");
  });
  return h("li", { class: "review-card" }, form);
}

const MAILER_FIELDS = [
  "mailer_id",
  "mailer_name",
  "senders",
  "presenter",
  "venue",
  "url",
  "hints",
  "notes",
];

function textarea(
  name: string,
  value: string | null | undefined,
  rows = 3,
): HTMLElement {
  const el = h("textarea", { name, rows: String(rows) });
  el.value = value ?? "";
  return el;
}

/** A card for a sender whose mail is read, or for adding one when `m` is null. */
function renderMailer(m: Mailer | null): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  const id = input("mailer_id", m?.id);
  id.readOnly = m !== null;
  const venue = h(
    "select",
    { name: "venue" },
    h("option", { value: "" }, "None: each email says"),
    ...venueOptions(venues.values()),
  );
  venue.value = m?.venue ?? "";
  const secret = h("input", { type: "checkbox", name: "private" });
  secret.checked = m?.private ?? false;
  const form = h(
    "form",
    { novalidate: "" },
    m
      ? null
      : h(
          "p",
          { class: "form-hint" },
          "Until a sender is added here, its mail comes to you. Once it is, the scraper reads it, but anything asking you to confirm a subscription still comes to you as well.",
        ),
    h(
      "div",
      { class: "review-fields" },
      field("Name", input("mailer_name", m?.name), true),
      field("Id", id),
      field(
        "Sends from: addresses, or @domain",
        input("senders", m?.senders.join(", ")),
        true,
      ),
      field("Presenter to credit", input("presenter", m?.presenter)),
      field("Venue, when an email names none", venue),
      field("Link every gig gets", input("url", m?.url, "url"), true),
      field("Hints for reading its mail", textarea("hints", m?.hints), true),
      field("Notes", textarea("notes", m?.notes, 2), true),
      h(
        "label",
        { class: "form-check form-field-wide" },
        secret,
        "Private: no model reads its mail, even forwarded; it comes to you",
      ),
    ),
    h(
      "div",
      { class: "review-actions" },
      ...(m
        ? [button("Save", "save", true), button("Delete", "delete")]
        : [button("Add", "add", true)]),
      outcome,
    ),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const action = (event.submitter as HTMLButtonElement | null)?.value;
    const text = texts(new FormData(form), MAILER_FIELDS);
    const fields = { ...text, private: secret.checked };
    const name = text.mailer_name || m?.name;
    if (!m) {
      void send(form, outcome, MAILERS_API, fields, () => `Added ${name}.`);
    } else if (action === "save" || action === "delete") {
      const done = action === "save" ? "Saved" : "Deleted";
      void send(
        form,
        outcome,
        `${MAILERS_API}/${encodeURIComponent(m.id)}`,
        { action, ...fields },
        () => `${done} ${name}.`,
        action === "delete",
      );
    }
  });
  if (!m) {
    const fold = folding([h("strong", {}, "Add a sender")], form);
    return h("li", { class: "review-card review-row" }, fold);
  }
  const venueName = m.venue ? (venues.get(m.venue)?.name ?? m.venue) : null;
  const head = [
    h("strong", {}, m.name),
    m.private ? h("span", { class: "status-tag" }, "Private") : null,
    h(
      "span",
      { class: "fold-meta" },
      [m.senders.join(", "), venueName].filter(Boolean).join(" · "),
    ),
  ];
  const item = card(
    folding(head, form),
    m.name,
    m.id,
    m.senders.join(" "),
    m.presenter,
    venueName,
  );
  item.classList.add("review-row");
  return item;
}

/** What became of a message, as the Mail tab sorts them. */
type MailKind =
  | "queued"
  | "nothing"
  | "waiting"
  | "passed"
  | "failed"
  | "unread";

const MAIL_KINDS: Record<MailKind, string> = {
  queued: "Queued shows",
  nothing: "Nothing queued",
  waiting: "Waiting",
  passed: "Passed on to you",
  failed: "Failed",
  unread: "Not read",
};

function mailKind(m: MailMessage): MailKind {
  switch (m.status) {
    case "done":
      return m.queued ? "queued" : "nothing";
    case "new":
      return "waiting";
    case "ignored":
      return "unread";
    default:
      return m.status;
  }
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

const SUMMARY_DAYS = 7;

/**
 * What became of the past week's mail, and buttons that show one kind of
 * message at a time.
 */
function mailSummary(mail: MailMessage[]): HTMLLIElement {
  const since = Date.now() - SUMMARY_DAYS * 24 * 60 * 60 * 1000;
  const recent = mail.filter((m) => Date.parse(m.received) >= since);
  const count = (kind: MailKind) =>
    recent.filter((m) => mailKind(m) === kind).length;
  const read = recent.filter((m) => m.status === "done").length;
  const shows = recent.reduce((sum, m) => sum + (m.queued ?? 0), 0);
  const parts = [
    plural(recent.length, "message"),
    `${read} read`,
    `${plural(shows, "show")} queued`,
    `${count("passed")} passed on to you`,
    count("failed") ? `${count("failed")} failed` : null,
  ];
  const kinds = (Object.keys(MAIL_KINDS) as MailKind[]).map(
    (kind) => [kind, mail.filter((m) => mailKind(m) === kind).length] as const,
  );
  if (!kinds.some(([kind, n]) => kind === mailShown && n)) mailShown = "all";
  const choice = (value: string, label: string, n: number) => {
    const radio = h("input", { type: "radio", name: "mail-shown", value });
    radio.checked = value === mailShown;
    return h("label", {}, radio, h("span", {}, `${label} ${n}`));
  };
  const filters = h(
    "fieldset",
    { class: "presets mail-filters" },
    h("legend", { class: "sr-only" }, "Show"),
    choice("all", "All", mail.length),
    ...kinds.filter(([, n]) => n).map(([k, n]) => choice(k, MAIL_KINDS[k], n)),
  );
  filters.addEventListener("change", (event) => {
    mailShown = (event.target as HTMLInputElement).value;
    applySearch();
  });
  return h(
    "li",
    { class: "mail-summary" },
    h(
      "p",
      {},
      h("strong", {}, `Last ${SUMMARY_DAYS} days: `),
      `${parts.filter(Boolean).join(", ")}.`,
    ),
    filters,
  );
}

/** Saves a kept message's original, as the API sends it only with the token. */
async function saveOriginal(
  m: MailMessage,
  outcome: HTMLElement,
): Promise<void> {
  const response = await fetch(`${MAIL_API}/${m.id}/original`, {
    headers: { authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    outcome.textContent = "Couldn’t get the original.";
    return;
  }
  const link = h("a", {
    href: URL.createObjectURL(await response.blob()),
    download: `${m.subject || m.id}.eml`,
  });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

/** Fills `details` with a message's log and the text the model read. */
async function showDetails(
  m: MailMessage,
  details: HTMLElement,
): Promise<void> {
  try {
    const { text, log } = (await api(`${MAIL_API}/${m.id}`)).body;
    const unread = "The scraper hasn’t read it yet.";
    details.replaceChildren(
      h("h3", {}, "What became of each show"),
      h("pre", { class: "mail-text" }, log ?? (text ? "No log kept." : unread)),
      h("h3", {}, "What the model read"),
      h("pre", { class: "mail-text" }, text ?? unread),
    );
  } catch (error) {
    if (error instanceof Unauthorized) return showSignin("Sign in again.");
    details.replaceChildren(
      h("p", { class: "form-hint" }, "Couldn’t load the details."),
    );
  }
}

/** A one-line card for a message to the newsletters address, opening on what became of it. */
function renderMail(m: MailMessage): HTMLLIElement {
  const kind = mailKind(m);
  const outcome = h("p", { class: "submit-status", role: "status" });
  const again = m.status === "done" || m.status === "failed";
  const kept = m.status !== "ignored" && m.status !== "passed";
  const details = h(
    "div",
    { class: "mail-details" },
    h("p", { class: "form-hint" }, "Loading…"),
  );
  const original = h(
    "button",
    { type: "button", class: "button" },
    "Save original",
  );
  original.addEventListener("click", () => void saveOriginal(m, outcome));
  const form = h(
    "form",
    { novalidate: "" },
    h(
      "p",
      { class: "form-hint" },
      m.note
        ? `${m.note[0].toUpperCase()}${m.note.slice(1)}`.replace(/\.?$/, ".")
        : `${MAIL_KINDS[kind]}.`,
    ),
    kept
      ? h(
          "div",
          { class: "review-actions" },
          again ? button("Read again", "again") : null,
          original,
          outcome,
        )
      : null,
    kept ? details : null,
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void send(
      form,
      outcome,
      `${MAIL_API}/${m.id}`,
      { action: "again" },
      () => "The scraper will read it again within a minute or two.",
    );
  });
  const tag =
    kind === "queued"
      ? `Queued ${m.queued}`
      : kind === "passed"
        ? "Passed on"
        : MAIL_KINDS[kind];
  const head = [
    h("span", { class: "status-tag", "data-kind": kind }, tag),
    h("strong", {}, m.subject || "(no subject)"),
    h("span", { class: "fold-meta" }, `${m.sender} · ${stamp(m.received)}`),
  ];
  const opened = kept ? () => void showDetails(m, details) : undefined;
  const item = card(folding(head, form, opened), m.subject, m.sender, m.note);
  item.classList.add("review-row");
  item.dataset.kind = kind;
  return item;
}

const VERDICTS: Record<Ruled | "unknown", string> = {
  jazz: "Jazz",
  adjacent: "Jazz-adjacent",
  other: "Not jazz",
  unknown: "Can’t tell",
};

/** The ruling a ruling button submitted, if one did. */
function ruled(event: SubmitEvent): Ruled | null {
  const value = (event.submitter as HTMLButtonElement | null)?.value;
  return value === "jazz" || value === "adjacent" || value === "other"
    ? value
    : null;
}

/** A card for an act awaiting a ruling. */
function renderAct(act: ReviewAct): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  const sure =
    act.verdict === "unknown"
      ? ""
      : `, ${Math.round(act.confidence * 100)}% sure`;
  const form = h(
    "form",
    { novalidate: "" },
    h(
      "p",
      { class: "review-when" },
      h("strong", {}, act.url ? link(act.url, act.title) : act.title),
      ` · ${act.venue_name}`,
    ),
    h(
      "p",
      { class: "form-hint" },
      act.nights.map((night) => formatDate(night) ?? night).join(", "),
    ),
    h("p", {}, `Classifier: ${VERDICTS[act.verdict]}${sure}. ${act.reason}`),
    h(
      "p",
      { class: "form-hint" },
      act.listed
        ? `Listed now as ${VERDICTS[act.listed].toLowerCase()}.`
        : "Left off the calendar now.",
    ),
    h(
      "div",
      { class: "review-actions" },
      button("Jazz", "jazz"),
      button("Jazz-adjacent", "adjacent"),
      button("Not jazz", "other"),
      outcome,
    ),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const relevance = ruled(event);
    if (!relevance) return;
    const body = { venue: act.venue, title: act.title, relevance };
    void send(
      form,
      outcome,
      RULINGS_API,
      body,
      () => `“${act.title}”: ${VERDICTS[relevance].toLowerCase()}.`,
      true,
    );
  });
  return card(form, act.title, act.venue_name);
}

/** A card for a ruling made, to undo it. */
function renderRuling(ruling: Ruling): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  const venue = venues.get(ruling.venue)?.name ?? ruling.venue;
  const form = h(
    "form",
    { novalidate: "" },
    h(
      "p",
      { class: "review-when" },
      h("strong", {}, ruling.title),
      ` · ${venue}: ${VERDICTS[ruling.relevance]}`,
    ),
    h(
      "p",
      { class: "form-hint" },
      `Decided ${formatDate(ruling.decided) ?? ruling.decided}.`,
    ),
    h("div", { class: "review-actions" }, button("Undo", "delete"), outcome),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const body = { venue: ruling.venue, title: ruling.title, action: "delete" };
    void send(
      form,
      outcome,
      RULINGS_API,
      body,
      () => `Undid “${ruling.title}”.`,
      true,
    );
  });
  return card(form, ruling.title, venue);
}

/** A card for ruling on any listed act, including one its source settles. */
function renderNewRuling(): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  const titles = [...new Set(listings.events.map((e) => e.title))].sort(byName);
  const form = h(
    "form",
    { novalidate: "" },
    h("p", { class: "review-when" }, h("strong", {}, "Rule on an act")),
    h(
      "p",
      { class: "form-hint" },
      "For an act that never comes up for review, such as one at a source listed as all jazz. Give the title as listed: the ruling covers every listing with that title at the venue.",
    ),
    h(
      "div",
      { class: "review-fields" },
      field(
        "Title",
        h("input", {
          name: "title",
          list: "listed-titles",
          autocomplete: "off",
        }),
        true,
      ),
      h(
        "datalist",
        { id: "listed-titles" },
        ...titles.map((title) => h("option", { value: title })),
      ),
      field(
        "Venue",
        h("select", { name: "venue" }, ...venueOptions(venues.values())),
      ),
    ),
    h(
      "div",
      { class: "review-actions" },
      button("Jazz", "jazz"),
      button("Jazz-adjacent", "adjacent"),
      button("Not jazz", "other"),
      outcome,
    ),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const relevance = ruled(event);
    if (!relevance) return;
    const fields = texts(new FormData(form), ["title", "venue"]);
    void send(
      form,
      outcome,
      RULINGS_API,
      { ...fields, relevance },
      () => `“${fields.title}”: ${VERDICTS[relevance].toLowerCase()}.`,
    );
  });
  return h("li", { class: "review-card" }, form);
}

const RUN_KINDS: [Run["kind"], string, string][] = [
  [
    "full",
    "Full run",
    "Pulls the latest code, scrapes every source afresh and publishes. Takes several minutes; one every half hour.",
  ],
  [
    "source",
    "One source",
    "Pulls the latest code, scrapes just this source afresh and publishes. One a source every ten minutes.",
  ],
  [
    "rebuild",
    "Rebuild",
    "Pulls the latest code and rebuilds the calendar from what was last scraped, without fetching the venues’ pages again: for a change to the code or the rules.",
  ],
];
const RUN_STATUSES: Record<Run["status"], string> = {
  queued: "Waiting for the scraper",
  running: "Running",
  done: "Done",
  failed: "Failed",
};

function sourceName(id: string): string {
  return sourceNames.get(id) ?? id;
}

function runTitle(run: Run): string {
  if (run.kind === "source") return `Scrape ${sourceName(run.source ?? "")}`;
  return run.kind === "full" ? "Full run" : "Rebuild";
}

/** The card for asking for a run; `status` gives the sources and the last scrape. */
function renderRunForm(status: StatusFile | null): HTMLLIElement {
  const outcome = h("p", { class: "submit-status", role: "status" });
  const sources = h(
    "select",
    { name: "source" },
    h("option", { value: "" }, "Choose…"),
    ...(status?.sources ?? [])
      .map((s) => s.id)
      .sort((a, b) => byName(sourceName(a), sourceName(b)))
      .map((id) => h("option", { value: id }, sourceName(id))),
  );
  const kinds = RUN_KINDS.map(([kind, label, hint]) => {
    const radio = h("input", { type: "radio", name: "kind", value: kind });
    radio.checked = kind === "full";
    return h(
      "label",
      { class: "form-check run-kind" },
      radio,
      h("span", {}, h("strong", {}, label), h("br", {}), hint),
    );
  });
  const sourceField = field("Source", sources);
  const sync = () =>
    showGroup(sourceField, new FormData(form).get("kind") === "source");
  const form = h(
    "form",
    { novalidate: "" },
    h("p", { class: "review-when" }, h("strong", {}, "Run the scraper now")),
    h(
      "p",
      { class: "form-hint" },
      "The scraper checks for a request every minute. ",
      status ? `The last scrape published ${stamp(status.generated_at)}.` : "",
    ),
    h(
      "fieldset",
      { class: "form-field form-field-wide form-choices" },
      h("legend", { class: "form-label" }, "Run"),
      h("div", { class: "run-kinds" }, ...kinds),
    ),
    h("div", { class: "review-fields" }, sourceField),
    h(
      "div",
      { class: "review-actions" },
      button("Ask for this run", "run", true),
      outcome,
    ),
  );
  sync();
  form.addEventListener("change", sync);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const fields = texts(new FormData(form), ["kind", "source"]);
    void send(form, outcome, RUNS_API, fields, (result) =>
      result.status === 201
        ? "Asked for the run."
        : "That run is already waiting.",
    );
  });
  return h("li", { class: "review-card" }, form);
}

function renderRun(run: Run): HTMLLIElement {
  const times = [
    `asked ${stamp(run.requested)}`,
    run.started && `started ${stamp(run.started)}`,
    run.finished && `finished ${stamp(run.finished)}`,
  ].filter(Boolean);
  const form = h(
    "form",
    {},
    h(
      "p",
      { class: "review-when" },
      h("strong", {}, runTitle(run)),
      " · ",
      h(
        "span",
        { class: `run-status run-${run.status}` },
        RUN_STATUSES[run.status],
      ),
    ),
    h("p", { class: "form-hint" }, `${times.join(", ")}.`),
    run.error && h("p", { class: "review-flag" }, run.error),
  );
  return card(form, runTitle(run), RUN_STATUSES[run.status], run.error);
}

let runPoll: ReturnType<typeof setTimeout> | undefined;

/** The Runs tab's cards, checking back while a run is waiting or running. */
async function runCards(): Promise<[HTMLLIElement[], string]> {
  const [{ runs = [] }, status] = await Promise.all([
    api(RUNS_API).then((result) => result.body),
    fetch("/data/status.json").then(
      (response) => response.json() as Promise<StatusFile>,
      () => null,
    ),
  ]);
  if (runs.some((run) => run.status === "queued" || run.status === "running")) {
    runPoll = setTimeout(() => {
      if (tab === "runs") void load();
    }, RUN_POLL_MS);
  }
  return [
    [renderRunForm(status), ...runs.map(renderRun)],
    `${runs.length} recent ${runs.length === 1 ? "run" : "runs"}`,
  ];
}

/** The feed's venues and those added here. */
async function loadVenues(): Promise<void> {
  const [feed, mine] = await Promise.all([
    fetch("/data/events.json").then(
      (response) => response.json() as Promise<EventsFile>,
      () => null,
    ),
    api(VENUES_API),
  ]);
  added = (mine.body.venues ?? []).sort((a, b) => byName(a.name, b.name));
  listings = { events: feed?.events ?? [], regulars: feed?.regulars ?? [] };
  sourceNames = new Map((feed?.sources ?? []).map((s) => [s.id, s.name]));
  venues = new Map(
    [...(feed?.venues ?? []), ...added].map((venue) => [venue.id, venue]),
  );
  if (!feed) reviewStatus.textContent = "Couldn’t load the venue list.";
}

/** The current tab's cards, and how many things it lists. */
async function tabCards(): Promise<[HTMLLIElement[], string]> {
  if (tab === "venues") {
    const cards = [renderVenue(null), ...added.map(renderVenue)];
    return [cards, `${added.length} added here`];
  }
  if (tab === "acts") {
    const { acts = [], rulings = [] } = (await api(REVIEW_API)).body;
    const decided = rulings.length
      ? [
          h("li", { class: "review-divider" }, h("h2", {}, "Decided")),
          ...rulings.map(renderRuling),
        ]
      : [];
    return [
      [renderNewRuling(), ...acts.map(renderAct), ...decided],
      `${acts.length} awaiting a ruling, ${rulings.length} decided`,
    ];
  }
  if (tab === "runs") return runCards();
  if (tab === "mail") {
    const { mailers = [], mail = [] } = (await api(MAILERS_API)).body;
    return [
      [
        mailSummary(mail),
        ...mail.map(renderMail),
        h("li", { class: "review-divider" }, h("h2", {}, "Senders")),
        renderMailer(null),
        ...mailers.map(renderMailer),
      ],
      `${mailers.length} senders, ${mail.length} recent messages`,
    ];
  }
  if (tab === "hidden") {
    const hidden = (await api(HIDDEN_API)).body.hidden ?? [];
    return [
      [renderHidden(null), ...hidden.map(renderHidden)],
      `${hidden.length} hidden`,
    ];
  }
  const submissions =
    (await api(`${API}?status=${tab}`)).body.submissions ?? [];
  return [submissions.map(renderCard), `${submissions.length} ${tab}`];
}

/** Shows on the Pending and Acts tabs how many things await a decision. */
async function loadBadges(): Promise<void> {
  const [pending, review] = await Promise.all([
    api(`${API}?status=pending`),
    api(REVIEW_API),
  ]);
  const counts: Record<string, number | undefined> = {
    pending: pending.body.submissions?.length,
    acts: review.body.acts?.length,
  };
  for (const badge of document.querySelectorAll<HTMLElement>("[data-badge]")) {
    const count = counts[badge.dataset.badge ?? ""] ?? 0;
    badge.textContent = String(count);
    badge.hidden = count === 0;
  }
}

/**
 * Reloads the current tab, saying `message` if given. The new cards replace
 * the old once `ready` settles: a card playing out (`leave`) finishes first.
 */
async function load(message = "", ready?: Promise<void>): Promise<void> {
  clearTimeout(runPoll);
  reviewStatus.textContent = "Loading…";
  try {
    const [[cards, count]] = await Promise.all([
      loadVenues().then(tabCards),
      loadBadges(),
    ]);
    await ready;
    list.replaceChildren(...cards);
    applySearch();
    reviewStatus.textContent = message ? `${message} ${count}.` : `${count}.`;
  } catch (error) {
    if (error instanceof Unauthorized) {
      return showSignin("That token didn’t work.");
    }
    reviewStatus.textContent = "Couldn’t load submissions.";
  }
}

function start(): Promise<void> {
  signin.hidden = true;
  review.hidden = false;
  return load();
}

signin.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = tokenInput.value.trim();
  if (!value) return;
  saveToken(value);
  tokenInput.value = "";
  void start();
});

byId("status-tabs").addEventListener("change", (event) => {
  const value = (event.target as HTMLInputElement).value;
  tab =
    PAGES.find((page) => page === value) ??
    STATUSES.find((known) => known === value) ??
    "pending";
  mailShown = "all";
  void load();
});
byId("refresh").addEventListener("click", () => void load());
search.addEventListener("input", applySearch);
byId("signout").addEventListener("click", () => showSignin());

if (token) void start();
else showSignin();
