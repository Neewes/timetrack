"use strict";
// Zeiterfassung – PWA. Spricht ausschließlich mit der REST-API desselben Servers.

const COLORS = ["#338cf2", "#f28c26", "#8c66e6", "#1aad9e", "#eb5273", "#73b333", "#d9a61a", "#59738f"];
const SEARCH_FROM = 2;   // ab so vielen Kunden erscheint ein Suchfeld (Startseite und Reiter Kunden)
const $ = (sel) => document.querySelector(sel);

// „Neu in dieser Version“: erscheint jedem Benutzer einmal (gelesen wird pro Benutzer auf dem Server vermerkt).
// Für das nächste Update: neue id vergeben und Inhalt ersetzen. admin: nur für Admins sichtbar.
const NEWS = {
  id: "2026-12-watch-kurzauswahl",
  sections: [
    { title: "⌚ Apple Watch: Kunden schneller auswählen", html: () => `
      <p>Der Kurzbefehl „Zeit starten“ kann jetzt zuerst nur die <b>3 zuletzt verwendeten Kunden</b> zeigen und darunter
      <b>„Alle anzeigen“</b> – meist ist der Kunde so mit einem Tipp gewählt. Dafür den Kurzbefehl auf dem iPhone einmal umbauen:</p>
      <ol>
        <li><b>Inhalte von URL abrufen</b> – GET <code>${esc(location.origin)}/api/customers/recent</code> (statt <code>…/names</code>), Header wie bisher</li>
        <li><b>Aus Liste auswählen</b> – wie bisher</li>
        <li>Neu: <b>Wenn</b> Ausgewähltes Objekt <b>ist</b> „Alle anzeigen“:
          <b>Inhalte von URL abrufen</b> GET <code>${esc(location.origin)}/api/customers/names</code> und noch einmal <b>Aus Liste auswählen</b>.
          <b>Sonst:</b> Aktion <b>Text</b> mit „Ausgewähltes Objekt“.</li>
        <li>Beim Start (POST <code>/api/timer/start</code>) als <code>customer</code> jetzt <b>Wenn-Ergebnis</b> einsetzen – der Rest bleibt.</li>
      </ol>
      <p class="muted">Der alte Kurzbefehl funktioniert weiter. Die ausführliche Anleitung steht in der Einrichtungsanleitung (Abschnitt 5.1).</p>` },
  ],
};
const state = { view: "timer", customers: [], timer: null, week: [], month: monthKey(new Date()),
                filter: null, booked: "all", entries: [], editing: null, color: 0,
                detail: null, detailEntries: [], detailFilter: "all", search: "", dayEntries: [],
                me: null, users: [], viewUser: "", tokens: [] };   // viewUser: "" = ich, "all" = alle, sonst Benutzer-ID (nur Admins)
let tick = null;
const LONG_RUN = 10 * 3600;   // ab hier fragt die Timer-Karte, ob das Stoppen vergessen wurde
const busy = new Set();       // laufende Aktionen – verhindert Doppeltipps (zweimal Start, zweimal Stopp …)

// ---------- Hilfen ----------
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function monthKey(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; }
function pad(n) { return String(n).padStart(2, "0"); }
function hm(sec) { const m = Math.floor(sec / 60); return `${Math.floor(m / 60)}:${pad(m % 60)}`; }
function hms(sec) { return `${Math.floor(sec / 3600)}:${pad(Math.floor(sec / 60) % 60)}:${pad(sec % 60)}`; }
function clock(ts) { const d = new Date(ts * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; }
function isoDay(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function color(c) { return COLORS[(c?.color ?? 0) % COLORS.length]; }
function customer(id) { return state.customers.find((c) => c.id === id); }
function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }
// ---------- Kundensuche ----------
// Vergleich ohne Groß/Klein und Akzente; Umlaute passen sowohl als „ü“, „ue“ als auch „u“ (Müller = Mueller = Muller).
// Mehrere Wörter: jedes muss im Namen, in der Kundennummer oder in der Notiz vorkommen. Liefert für jedes Zeichen des
// normalisierten Texts die Stelle im Original, damit Treffer im Namen markiert werden können.
const UMLAUT = [{ ä: "ae", ö: "oe", ü: "ue", ß: "ss" }, { ä: "a", ö: "o", ü: "u", ß: "ss" }];
function normMap(s, mode) {
  let out = ""; const map = [];
  for (let i = 0; i < s.length; i++) {
    const lo = s[i].toLocaleLowerCase("de");
    const n = UMLAUT[mode][lo] ?? lo.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    for (const ch of n) {
      if (mode === 1 && ch === "e" && /[aou]$/.test(out)) continue;   // „ue“ wie „u“: Mueller = Muller
      out += ch; map.push(i);
    }
  }
  return { out, map };
}
function terms() { return state.search.split(/\s+/).filter(Boolean); }
// null = passt nicht; sonst Rang (kleiner = besser) und Trefferbereiche in Name (ranges) und Nummer (nranges)
function findMatch(c) {
  const ts = terms();
  if (!ts.length) return { score: 0, ranges: [], nranges: [] };
  let score = 0; const ranges = [], nranges = [];
  for (const t of ts) {
    let best = null;
    for (const mode of [0, 1]) {
      const q = normMap(t, mode).out, name = normMap(c.name, mode);
      for (let at = name.out.indexOf(q); at >= 0; at = name.out.indexOf(q, at + 1)) {
        const start = name.map[at], end = name.map[at + q.length - 1] + 1;
        const s = start === 0 ? 0 : /[\s\-/.,&(]/.test(c.name[start - 1]) ? 1 : 2;   // Anfang > Wortanfang > mittendrin
        if (!best || s < best.s) best = { s, start, end };
        if (s === 0) break;
      }
    }
    // Kundennummer: ohne Umlaut-Regeln, Anfang zählt wie ein Namensanfang
    const num = (c.number || "").toLocaleLowerCase("de"), at = num.indexOf(t.toLocaleLowerCase("de"));
    if (at >= 0 && (!best || (at === 0 ? 0 : 2) < best.s)) best = { s: at === 0 ? 0 : 2, start: at, end: at + t.length, num: true };
    if (!best && c.note && [0, 1].some((m) => normMap(c.note, m).out.includes(normMap(t, m).out))) best = { s: 3 };
    if (!best) return null;
    score += best.s;
    if (best.start !== undefined) (best.num ? nranges : ranges).push([best.start, best.end]);
  }
  return { score, ranges, nranges };
}
// Gefilterte Kunden, die besten Treffer zuerst (sonst bleibt die gewohnte Reihenfolge)
function searched() {
  if (!terms().length) return state.customers;
  return state.customers.map((c, i) => ({ c, i, m: findMatch(c) })).filter((x) => x.m)
    .sort((a, b) => a.m.score - b.m.score || a.i - b.i).map((x) => x.c);
}
// Name bzw. Kundennummer (field "number") mit markierten Treffern (HTML-sicher)
function highlight(c, field = "name") {
  const text = c[field] || "", m = findMatch(c), ranges = m ? (field === "number" ? m.nranges : m.ranges) : [];
  if (!ranges.length) return esc(text);
  const marked = new Array(text.length).fill(false);
  for (const [a, b] of ranges) for (let i = a; i < b; i++) marked[i] = true;
  let html = "", open = false;
  for (let i = 0; i < text.length; i++) {
    if (marked[i] !== open) { html += open ? "</mark>" : "<mark>"; open = marked[i]; }
    html += esc(text[i]);
  }
  return html + (open ? "</mark>" : "");
}
function dayLabel(day) {
  const today = isoDay(new Date()), yesterday = isoDay(new Date(Date.now() - 864e5));
  return day === today ? "Heute" : day === yesterday ? "Gestern"
    : new Date(day + "T12:00").toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "short", year: "2-digit" });
}
function byDay(entries) {
  const days = new Map();
  for (const e of entries) {
    const key = isoDay(new Date(e.start * 1000));
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(e);
  }
  return [...days];
}
function weekStart() {
  const d = new Date(); d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));   // Montag
  return d;
}
function hhmm(d) { return `${pad(d.getHours())}:${pad(d.getMinutes())}`; }
function roundDown5(d) { const r = new Date(d); r.setSeconds(0, 0); r.setMinutes(r.getMinutes() - (r.getMinutes() % 5)); return r; }
function bookedParam(f) { return f === "open" ? "&booked=0" : f === "booked" ? "&booked=1" : ""; }
function dialogOpen() { return !!document.querySelector("dialog[open]"); }
function isAdmin() { return !!state.me?.is_admin; }
function userQ() { return state.viewUser ? `&user_id=${state.viewUser}` : ""; }   // wessen Zeiten angezeigt werden
// Fremde Einträge bearbeiten nur Admins; buchen (Kreis antippen) darf jeder
function canEdit(e) { return isAdmin() || e.user_id === state.me?.id; }
function openIfAllowed(e) {
  if (!e) return;
  if (canEdit(e)) return openEntry(e);
  toast(`Den Eintrag von ${e.user} kann nur ein Admin bearbeiten – Kreis antippen zum Buchen`);
}
function userName(id) { const u = state.users.find((x) => x.id === id); return u ? u.display_name : ""; }

function toast(msg, action, onAction, error = false) {
  const t = $("#toast"), b = $("#toast-action");
  $("#toast-msg").textContent = msg;
  t.classList.toggle("error", error);
  b.hidden = !action; b.textContent = action || "";
  b.onclick = action ? () => { t.hidden = true; onAction(); } : null;
  t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), action ? 6000 : error ? 5000 : 2500);
}

function token() { try { return localStorage.getItem("zeitapp-token") || ""; } catch { return ""; } }

async function api(method, path, body) {
  let res;
  const used = token();
  try {
    res = await fetch(path, {
      method,
      headers: { "Authorization": `Bearer ${used}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("Keine Verbindung zum Server – Netz prüfen und nochmal versuchen");
  }
  let data = {};
  try { data = res.headers.get("Content-Type")?.includes("json") ? await res.json() : { message: "" }; } catch {}
  if (res.status === 401) { if (used === token()) showLogin(data.message); throw new Error(data.message || "Nicht angemeldet"); }
  if (res.status >= 502 && res.status <= 504) throw new Error(`Server gerade nicht erreichbar (Fehler ${res.status})`);
  if (!res.ok) throw new Error(data.message || `Fehler ${res.status}`);
  return data;
}

async function run(fn) {
  try { return await fn(); } catch (e) { toast(e.message || "Verbindung fehlgeschlagen", null, null, true); }
}

// Aktion nur einmal gleichzeitig ausführen; der auslösende Button wird solange gedimmt
async function once(key, fn, btn) {
  if (busy.has(key)) return;
  busy.add(key); btn?.classList.add("busy");
  try { return await run(fn); } finally { busy.delete(key); btn?.classList.remove("busy"); }
}

// ---------- Navigation ----------
const ACTION = { timer: "＋ Nachtragen", times: "＋ Nachtragen", customers: "＋ Kunde", customer: "＋ Nachtragen",
                 account: "", users: "＋ Benutzer", settings: "" };

// Jede Ansicht hat eine eigene Adresse (#zeiten/3, #kunde/5 …): so funktionieren Browser-Zurück,
// Wischen am iPhone und Neuladen, ohne dass man an der falschen Stelle landet.
function hashFor() {
  if (state.view === "times") return "#zeiten" + (state.filter ? `/${state.filter}` : "");
  if (state.view === "customer") return `#kunde/${state.detail}`;
  return { customers: "#kunden", account: "#konto", users: "#benutzer", settings: "#einstellungen" }[state.view] || "#timer";
}

function pushNav() { if (location.hash !== hashFor()) history.pushState({ prev: location.hash }, "", hashFor()); }

// Zurück-Links: kam man von genau dort, echt zurückgehen (sonst springt Browser-Zurück wieder hin)
function goBack(hash, fallback) { if (history.state?.prev === hash) history.back(); else fallback(); }

function applyHash() {
  const [name, id] = location.hash.slice(1).split("/");
  const num = Number(id) || null;
  if (name === "zeiten") { state.filter = num; show("times", false); }
  else if (name === "kunde" && num) { state.detail = num; state.detailFilter = "all"; show("customer", false); }
  else if (name === "konto") show("account", false);
  else if (name === "benutzer" && isAdmin()) show("users", false);
  else if (name === "einstellungen" && isAdmin()) show("settings", false);
  else show(name === "kunden" ? "customers" : "timer", false);
  if (location.hash !== hashFor()) history.replaceState(null, "", hashFor());   // z. B. #benutzer ohne Admin-Rechte
}

function setTitle(t) { $("#title").textContent = t; document.title = t === "Zeiterfassung" ? t : `${t} – Zeiterfassung`; }

function setFilter(id) { state.filter = id; pushNav(); run(loadTimes); }

function show(view, push = true) {
  // Suche beim Wechsel der Ansicht leeren – außer zwischen Kundenliste und einem Kunden (zurück = alte Trefferliste)
  const keep = new Set([view, state.view]).size === 2 && [view, state.view].every((v) => v === "customers" || v === "customer");
  if (view !== state.view && !keep) { state.search = ""; $("#grid-search").value = $("#customer-search").value = ""; }
  if (view === "settings" && state.view !== "settings") state.settingsFresh = true;   // Formulare neu befüllen
  state.view = view;
  document.querySelectorAll(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  const tab = view === "customer" ? "customers" : view;
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.view === tab));
  setTitle({ timer: "Zeiterfassung", times: "Zeiten", customers: "Kunden", account: "Mein Konto", users: "Benutzer", settings: "Server-Einstellungen",
             customer: customer(state.detail)?.name || "Kunde" }[view]);
  $("#btn-action").textContent = ACTION[view];
  $("#btn-action").hidden = !ACTION[view];
  if (push) pushNav();
  window.scrollTo(0, 0);
  refresh();
}

// Jede Ladefunktion zählt ihre Aufrufe mit: Kommt eine ältere Antwort erst nach einer neueren an
// (schnelles Blättern, langsames Netz), wird sie verworfen statt das Neuere zu überschreiben.
const seq = { refresh: 0, times: 0, detail: 0 };

async function refresh() {
  if (!state.me) return;   // noch nicht angemeldet – der Anmeldedialog ist offen
  const n = ++seq.refresh;
  await run(async () => {
    const [customers, timer, week] = await Promise.all([
      api("GET", "/api/customers"), api("GET", "/api/timer"),
      api("GET", `/api/entries?from=${isoDay(weekStart())}`)]);
    if (n !== seq.refresh) return;
    state.customers = customers; state.timer = timer; state.week = week;
    renderTimer(); renderGrid();
    if (state.view === "times") await loadTimes();
    if (state.view === "customers") renderCustomers();
    if (state.view === "customer") await loadDetail();
    if (state.view === "account") await loadAccount();
    if (state.view === "users") await loadUsers();
    if (state.view === "settings") await loadSettings();
  });
}

// ---------- Timer (es können mehrere gleichzeitig laufen) ----------
function runningEntries() { return state.timer?.entries || []; }
function runningIds() { return new Set(runningEntries().map((e) => e.customer_id)); }

function elapsedOf(e) {
  // Server-Startzeit ist maßgeblich; lokale Uhr nur für die Anzeige, korrigiert um den Versatz zur Serveruhr
  const offset = state.timer?.offset || 0;
  return Math.max(0, Math.floor(Date.now() / 1000 - offset - e.start));
}

function renderStats() {
  const today = isoDay(new Date());
  let day = 0, week = 0;
  for (const e of state.week) {
    const d = e.running ? elapsedOf(e) : e.duration_s || 0;
    week += d;
    if (isoDay(new Date(e.start * 1000)) === today) day += d;
  }
  $("#stats").innerHTML = `<div><small>Heute</small>${hm(day)} h</div><div><small>Diese Woche</small>${hm(week)} h</div>`;
}

function timerCard(e) {
  return `<div class="card timer" data-timer="${e.id}" style="background:${color(customer(e.customer_id))}">
      <div class="timer-label">${esc(e.customer)}</div>
      <div class="timer-time" data-elapsed>${hms(elapsedOf(e))}</div>
      <div class="timer-since">seit ${clock(e.start)} Uhr</div>
      <button class="forgot" data-act="forgot" hidden>Läuft schon sehr lange – Stoppen vergessen? Ende nachtragen ›</button>
      <input class="timer-note" data-note placeholder="Notiz hinzufügen …" maxlength="500" autocomplete="off" value="${esc(e.note)}">
      <div class="timer-buttons"><button class="stop" data-act="stop">Stopp</button></div>
      <div class="timer-buttons small">
        <button class="ghost" data-act="edit">Bearbeiten</button>
        <button class="ghost" data-act="discard">Verwerfen</button>
      </div>
    </div>`;
}

function renderTimer() {
  const t = state.timer, box = $("#timers"), list = runningEntries();
  clearInterval(tick);
  if (t) t.offset = Date.now() / 1000 - (t.now ?? Date.now() / 1000);
  // Wer gerade eine Notiz tippt, behält sein Feld – sonst würde die 30-s-Aktualisierung es leeren
  const typing = box.contains(document.activeElement) && document.activeElement.matches("[data-note]");
  const key = list.map((e) => e.id).join(",");
  if (!typing || box.dataset.key !== key) {
    box.dataset.key = key;
    box.classList.toggle("multi", list.length > 1);
    box.innerHTML = list.length ? list.map(timerCard).join("") : `<div class="card timer idle">
        <div class="timer-label">Kein Timer läuft</div>
        <div class="timer-time">0:00:00</div>
        <div class="timer-since">${state.customers.length ? "Kunde unten antippen zum Starten" : "Zuerst unter „Kunden“ einen Kunden anlegen"}</div>
      </div>`;
  }
  const upd = () => {
    for (const e of list) {
      const card = box.querySelector(`[data-timer="${e.id}"]`);
      if (!card) continue;
      const el = elapsedOf(e);
      card.querySelector("[data-elapsed]").textContent = hms(el);
      card.querySelector('[data-act="forgot"]').hidden = el < LONG_RUN;
    }
    renderStats();
  };
  upd();
  if (list.length) tick = setInterval(upd, 1000);
}

const RECENT = 3;   // so viele zuletzt verwendete Kunden stehen oben

function tileHtml(c, run) {
  return `<button class="tile${run.has(c.id) ? " active" : ""}" data-id="${c.id}" style="background:${color(c)}">
      ${c.number ? `<small class="tile-num">${highlight(c, "number")}</small>` : ""}<span>${highlight(c)}</span><small>${run.has(c.id) ? "▶ läuft …" : c.unbooked_s ? `offen ${hm(c.unbooked_s)} h` : "▶ starten"}</small>
    </button>`;
}

function renderRecent(run) {
  // Erst ab mehr Kunden als Plätzen sinnvoll – sonst stünden oben nur dieselben Kacheln wie unten
  const list = state.customers.length > RECENT
    ? state.customers.filter((c) => c.my_last_used).sort((a, b) => b.my_last_used - a.my_last_used).slice(0, RECENT) : [];
  $("#recent").hidden = !list.length;
  $("#recent-grid").innerHTML = list.map((c) => tileHtml(c, run)).join("");
}

function renderGrid() {
  const grid = $("#customer-grid"), run = runningIds();
  renderRecent(run);
  const list = searched();
  $("#grid-search").hidden = state.customers.length < SEARCH_FROM;
  grid.innerHTML = list.map((c) => tileHtml(c, run)).join("");
  const empty = $("#grid-empty");
  empty.hidden = list.length > 0;
  empty.innerHTML = state.customers.length ? `Kein Kunde passt zu „${esc(state.search)}“`
    : `Noch keine Kunden. <button class="link" id="grid-new">Ersten Kunden anlegen</button>`;
}

// Läuft schon etwas, fragen: zusätzlich starten oder wechseln (die laufenden stoppen)?
function askStart(c, run) {
  return new Promise((resolve) => {
    const dlg = $("#dlg-start");
    const names = run.map((e) => `„${e.customer}“`).join(", ");
    $("#dlg-start-title").textContent = `„${c.name}“ starten`;
    $("#dlg-start-text").textContent = run.length === 1 ? `Für ${names} läuft schon ein Timer.` : `Es laufen schon ${run.length} Timer: ${names}.`;
    $("#dlg-start-switch").textContent = run.length === 1 ? `Wechseln – ${run[0].customer} stoppen` : "Wechseln – alle anderen stoppen";
    dlg.returnValue = "";
    dlg.addEventListener("close", () => resolve(dlg.returnValue), { once: true });
    dlg.showModal();
  });
}

async function startCustomer(id) {
  const run = runningEntries(), mine = run.find((e) => e.customer_id === id);
  if (mine) return toast(`Timer für „${mine.customer}“ läuft bereits`, "Stoppen", () => stopTimer(mine.id));
  if (busy.has("timer")) return;
  let sw = false;
  if (run.length) {
    const choice = await askStart(customer(id), run);
    if (choice !== "parallel" && choice !== "switch") return;
    sw = choice === "switch";
  }
  await once("timer", async () => {
    const r = await api("POST", "/api/timer/start", { customer_id: id, switch: sw, source: "pwa" });
    toast(r.message);
    state.search = ""; $("#grid-search").value = "";
    if (state.view !== "timer") show("timer"); else await refresh();
  }, document.querySelector(`.tile[data-id="${id}"]`));
}

function cardOf(id) { return $("#timers").querySelector(`[data-timer="${id}"]`); }

async function stopTimer(id) {
  const note = cardOf(id)?.querySelector("[data-note]");
  await once("timer", async () => {
    const r = await api("POST", "/api/timer/stop", { entry_id: id, ...(note ? { note: note.value.trim() } : {}) });
    toast(r.message); await refresh();
  }, cardOf(id)?.querySelector('[data-act="stop"]'));
}

function discardTimer(id) {
  const e = runningEntries().find((x) => x.id === id);
  if (!e || !confirm(`Timer für „${e.customer}“ verwerfen? Die Zeit wird nicht gespeichert.`)) return;
  once("timer", async () => {
    const r = await api("POST", "/api/timer/discard", { entry_id: id }); toast(r.message); await refresh();
  }, cardOf(id)?.querySelector('[data-act="discard"]'));
}

async function saveTimerNote(id) {
  const e = runningEntries().find((x) => x.id === id), input = cardOf(id)?.querySelector("[data-note]");
  if (!e || !input) return;
  const v = input.value.trim();
  if (busy.has("timer") || v === (e.note || "")) return;   // Stopp nimmt die Notiz selbst mit
  await run(async () => { Object.assign(e, await api("PATCH", `/api/entries/${id}`, { note: v })); toast("Notiz gespeichert"); });
}

// ---------- Eintragszeilen (Zeiten und Kundenansicht) ----------
function entryRow(e, withCustomer) {
  const time = `${clock(e.start)} – ${e.running ? "läuft" : clock(e.end)}`;
  const who = state.viewUser === "all" && e.user ? `<span class="who">${esc(e.user)}</span>` : "";
  const head = who + (withCustomer ? esc(e.customer) : time);
  const sub = [withCustomer ? time : "", esc(e.note)].filter(Boolean).join(" · ");
  return `<div class="entry${e.booked ? " booked" : ""}" data-entry="${e.id}" tabindex="0" role="button">
      <button class="check${e.booked ? " on" : ""}" data-book="${e.id}" ${e.running ? "disabled" : ""}
        style="--c:${color(customer(e.customer_id))}" aria-pressed="${e.booked}"
        title="${e.running ? "Läuft noch" : e.booked ? "Gebucht – antippen für ungebucht" : "Als gebucht markieren"}"
        aria-label="${e.booked ? "Gebucht – antippen für ungebucht" : "Als gebucht markieren"}">✓</button>
      <div class="grow">${head}${sub ? `<div class="note">${sub}</div>` : ""}</div>
      <span class="val">${e.running ? `läuft ${hm(Math.max(0, Date.now() / 1000 - e.start))}` : hm(e.duration_s)}</span></div>`;
}

function entryDays(entries, withCustomer) {
  return byDay(entries).map(([day, list]) => {
    const sumDay = list.reduce((a, e) => a + (e.duration_s || 0), 0);
    const openDay = list.reduce((a, e) => a + (e.booked ? 0 : e.duration_s || 0), 0);
    return `<div class="day-head"><span>${dayLabel(day)}</span><span>${openDay && openDay !== sumDay ? `offen ${hm(openDay)} / ` : ""}${hm(sumDay)} h</span></div>
      <div class="card list">${list.map((e) => entryRow(e, withCustomer)).join("")}</div>`;
  }).join("");
}

async function toggleBooked(list, id) {
  const e = list.find((x) => x.id === id);
  if (!e || e.running) return;
  await once(`book-${id}`, async () => {
    await api("PATCH", `/api/entries/${id}`, { booked: !e.booked });
    toast(e.booked ? "Als ungebucht markiert" : "Als gebucht markiert"); await refresh();
  });
}

// ---------- Zeiten ----------
async function loadTimes() {
  const [y, m] = state.month.split("-").map(Number);
  $("#month-label").textContent = new Date(y, m - 1, 1).toLocaleDateString("de-DE", { month: "long", year: "numeric" });
  $("#month-today").hidden = state.month === monthKey(new Date());
  if (state.filter && !customer(state.filter)) state.filter = null;
  const sel = $("#times-customer");
  sel.innerHTML = `<option value="">Alle Kunden</option>` +
    state.customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  sel.value = state.filter || "";
  $("#times-back").hidden = !state.filter;
  fillUserSelect($("#times-user"));
  document.querySelectorAll("#times-booked button").forEach((b) => b.classList.toggle("sel", b.dataset.f === state.booked));

  const q = `month=${state.month}` + (state.filter ? `&customer_id=${state.filter}` : "") + bookedParam(state.booked) + userQ();
  const n = ++seq.times;
  const [sum, entries] = await Promise.all([api("GET", `/api/summary?month=${state.month}${userQ()}`), api("GET", `/api/entries?${q}`)]);
  if (n !== seq.times) return;
  state.entries = entries;
  // Alle Benutzer: Summe pro Person (ohne Kundenfilter, gilt für den ganzen Monat)
  const per = !state.filter && sum.users?.length ? sum.users : [];
  $("#summary-users").hidden = !per.length;
  $("#summary-users").innerHTML = per.map((u) => `
    <div data-user="${u.id}" tabindex="0" role="button" title="Nur ${esc(u.name)} anzeigen"><span class="grow">👤 ${esc(u.name)}</span>
      <span class="val">${u.unbooked_s ? `<small>offen ${hm(u.unbooked_s)} · </small>` : ""}${hm(u.total_s)} h</span></div>`).join("");
  const rows = state.filter ? sum.customers.filter((r) => r.id === state.filter) : sum.customers;
  const total = rows.reduce((a, r) => a + r.total_s, 0), open = rows.reduce((a, r) => a + r.unbooked_s, 0);
  $("#month-total").textContent = `gesamt ${hm(total)} h` + (open ? ` · offen ${hm(open)} h` : "");
  const max = Math.max(1, ...rows.map((r) => r.total_s));
  $("#summary").hidden = !rows.length;
  $("#summary").innerHTML = rows.map((r) => `
    <div data-filter="${r.id}" tabindex="0" role="button" title="Nur ${esc(r.name)} anzeigen"><span class="dot" style="background:${COLORS[r.color % 8]}"></span>
      <div class="grow">${esc(r.name)}<div class="bar" style="width:${(r.total_s / max) * 100}%;background:${COLORS[r.color % 8]}"></div></div>
      <span class="val">${r.unbooked_s ? `<small>offen ${hm(r.unbooked_s)} · </small>` : ""}${hm(r.total_s)} h</span></div>`).join("");

  const what = state.booked === "open" ? "ungebuchten " : state.booked === "booked" ? "gebuchten " : "";
  $("#entries").innerHTML = entries.length ? entryDays(entries, !state.filter)
    : `<p class="hint empty">Keine ${what}Zeiten in diesem Monat${state.filter ? ` für ${esc(customer(state.filter)?.name)}` : ""}.</p>`;
  $("#btn-export").disabled = !entries.some((e) => !e.running);
}

function shiftMonth(delta) {
  const [y, m] = state.month.split("-").map(Number);
  state.month = monthKey(new Date(y, m - 1 + delta, 1));
  run(loadTimes);
}

async function downloadCsv(query, filename) {
  await run(async () => {
    const res = await fetch(`/api/export.csv?${query}`, { headers: { Authorization: `Bearer ${token()}` } });
    if (!res.ok) throw new Error("Export fehlgeschlagen");
    const file = new File([await res.blob()], filename, { type: "text/csv" });
    if (navigator.canShare?.({ files: [file] }) && matchMedia("(pointer: coarse)").matches) {
      try { return await navigator.share({ files: [file] }); } catch (e) { if (e.name === "AbortError") return; }
    }
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(file), download: file.name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
}

function userSuffix() {
  if (state.viewUser === "all") return "-alle";
  return state.viewUser ? "-" + slug(userName(Number(state.viewUser))) : "";
}

function slug(s) { return s.normalize("NFKD").replace(/[^\w]+/g, "-").replace(/^-|-$/g, "").toLowerCase(); }

function exportTimes() {
  const c = customer(state.filter);
  const q = `month=${state.month}` + (c ? `&customer_id=${c.id}` : "") + bookedParam(state.booked) + userQ();
  const suffix = state.booked === "open" ? "-ungebucht" : state.booked === "booked" ? "-gebucht" : "";
  downloadCsv(q, `zeiten-${state.month}${c ? "-" + slug(c.name) : ""}${userSuffix()}${suffix}.csv`);
}

// ---------- Ein Kunde: Zeiten und Buchung ----------
function openDetail(id) {
  state.detail = id; state.detailFilter = "all";
  show("customer");
}

async function loadDetail() {
  const c = customer(state.detail);
  if (!c) { state.detail = null; show("customers", false); return history.replaceState(null, "", hashFor()); }   // z. B. gelöscht
  setTitle(c.name);
  const info = [c.number && `Kundennr. ${c.number}`, c.note].filter(Boolean).join(" · ");
  $("#detail-note").hidden = !info; $("#detail-note").textContent = info;
  fillUserSelect($("#detail-user"));
  const n = ++seq.detail;
  const r = await api("GET", `/api/customers/${c.id}/entries?${userQ().slice(1)}`);
  if (n !== seq.detail || state.view !== "customer") return;
  state.detailEntries = r.entries;
  $("#detail-unbooked").textContent = `${hm(r.unbooked_s)} h`;
  $("#detail-sub").textContent = `${plural(r.unbooked_count, "ungebuchter Eintrag", "ungebuchte Einträge")} · gebucht ${hm(r.booked_s)} h · gesamt ${hm(r.total_s)} h`;
  const all = $("#btn-book-all");
  all.disabled = $("#detail-export").disabled = r.unbooked_count === 0;
  all.dataset.count = r.unbooked_count; all.dataset.seconds = r.unbooked_s;
  const runningHere = runningIds().has(c.id);
  $("#detail-start").hidden = !!state.viewUser;   // Timer starten nur für sich selbst
  $("#detail-start").disabled = runningHere;
  $("#detail-start").textContent = runningHere ? "Timer läuft" : "▶ Timer starten";
  document.querySelectorAll("#detail-filter button").forEach((b) => b.classList.toggle("sel", b.dataset.f === state.detailFilter));
  const shown = r.entries.filter((e) => state.detailFilter === "all" || (state.detailFilter === "open" ? !e.booked : e.booked));
  $("#detail-entries").innerHTML = shown.length ? entryDays(shown, false)
    : `<p class="hint empty">${state.detailFilter === "open" && r.entries.length ? "Alles gebucht 🎉" : "Keine Einträge"}</p>`;
}

async function bookAll() {
  const c = customer(state.detail), b = $("#btn-book-all");
  const n = Number(b.dataset.count);
  const whose = state.viewUser === "all" ? " (alle Benutzer)" : state.viewUser ? ` (${userName(Number(state.viewUser))})` : "";
  if (!confirm(`${plural(n, "Eintrag", "Einträge")} (${hm(Number(b.dataset.seconds))} h) für „${c.name}“${whose} als gebucht markieren?`)) return;
  await once("book-all", async () => {
    const r = await api("POST", `/api/customers/${c.id}/book?${userQ().slice(1)}`);
    toast(r.message, r.entry_ids?.length ? "Rückgängig" : null, () => run(async () => {
      await api("POST", "/api/entries/unbook", { ids: r.entry_ids });
      toast("Buchung zurückgenommen"); await refresh();
    }));
    await refresh();
  }, b);
}

function exportDetail() {
  const c = customer(state.detail);
  downloadCsv(`customer_id=${c.id}&booked=0${userQ()}`, `zeiten-${slug(c.name)}${userSuffix()}-ungebucht.csv`);
}

// ---------- Einträge bearbeiten ----------
function defaultCustomer() {
  if (state.view === "customer" && customer(state.detail)) return state.detail;
  if (state.filter && customer(state.filter)) return state.filter;
  // sonst der zuletzt benutzte Kunde
  return state.customers.reduce((best, c) => ((c.last_used || 0) > (best.last_used || 0) ? c : best)).id;
}

// Neuer Eintrag: Ende = jetzt (auf 5 min), Beginn = Ende des letzten heutigen Eintrags, sonst eine Stunde vorher
function defaultTimes() {
  const end = roundDown5(new Date());
  let start = new Date(end - 3600e3);
  const today = isoDay(end);
  const ends = state.week.filter((x) => !x.running && x.end && isoDay(new Date(x.end * 1000)) === today && x.end * 1000 < end - 5 * 60e3)
    .map((x) => x.end * 1000);
  // nur wenn die Lücke plausibel ist – sonst wäre der Vorschlag z. B. „seit 7 Uhr“ am späten Abend
  if (ends.length && end - Math.max(...ends) <= 4 * 3600e3) start = new Date(Math.max(...ends));
  return { start, end };
}

function openEntry(e, focusEnd = false) {
  const dlg = $("#dlg-entry"), f = dlg.querySelector("form");
  if (!state.customers.length) return toast("Zuerst einen Kunden anlegen");
  state.editing = e;
  const running = !!e?.running;
  f.customer_id.innerHTML = state.customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const def = e ? { start: new Date(e.start * 1000), end: e.end ? new Date(e.end * 1000) : null } : defaultTimes();
  f.customer_id.value = e ? e.customer_id : defaultCustomer();
  // Admins: Benutzer wählbar (neuer Eintrag: der gerade angezeigte, sonst man selbst)
  $("#entry-user-line").hidden = !isAdmin();
  if (isAdmin()) {
    f.user_id.innerHTML = state.users.filter((u) => u.active || u.id === e?.user_id)
      .map((u) => `<option value="${u.id}">${esc(u.display_name)}${u.id === state.me.id ? " (ich)" : ""}</option>`).join("");
    f.user_id.value = e ? e.user_id : (Number(state.viewUser) || state.me.id);
  }
  f.day.value = isoDay(def.start);
  f.start.value = hhmm(def.start);
  f.end.value = def.end ? hhmm(def.end) : "";
  // Laufender Timer: Ende ist freiwillig – wer es einträgt, beendet den Timer zu dieser Zeit
  f.end.required = !running;
  $("#entry-end-label").textContent = running ? "Ende (optional)" : "Ende";
  $("#entry-adjust").hidden = running;
  f.note.value = e?.note || "";
  f.booked.checked = !!e?.booked;
  $("#entry-booked-line").hidden = running;
  $("#dlg-entry-title").textContent = e ? (running ? "Laufender Timer" : "Eintrag bearbeiten") : "Zeit nachtragen";
  $("#entry-delete").hidden = !e;
  state.dayEntries = [];
  updateDuration();
  loadDayEntries();
  dlg.returnValue = ""; // sonst wirkt ein früheres „Sichern“ beim Schließen mit Esc nach
  dlg.showModal();
  // Fokus auf die Überschrift, nicht aufs erste Feld – sonst klappt iOS sofort die Kundenauswahl auf
  if (focusEnd) f.end.focus(); else $("#dlg-entry-title").focus();
}

// Einträge des gewählten Tages laden, um Überschneidungen anzuzeigen
async function loadDayEntries() {
  const day = $("#dlg-entry form").day.value;
  if (!day) return;
  try {
    const f = $("#dlg-entry form"), uid = isAdmin() && f.user_id.value ? `&user_id=${f.user_id.value}` : "";
    const list = await api("GET", `/api/entries?from=${day}&to=${day}${uid}`);
    if ($("#dlg-entry form").day.value === day) { state.dayEntries = list; updateDuration(); }
  } catch { /* nur ein Hinweis – ohne Verbindung einfach weglassen */ }
}

function entryTimes() {
  const f = $("#dlg-entry form");
  const start = new Date(`${f.day.value}T${f.start.value}`);
  if (!f.end.value) return { start, end: null };
  let end = new Date(`${f.day.value}T${f.end.value}`);
  if (end < start) end = new Date(end.getTime() + 864e5); // über Mitternacht → Folgetag
  return { start, end };
}

function updateDuration() {
  const f = $("#dlg-entry form"), out = $("#entry-duration"), ov = $("#entry-overlap");
  const { start, end } = entryTimes(), running = !!state.editing?.running;
  out.classList.remove("warn");
  ov.hidden = true;
  if (isNaN(start)) return (out.textContent = "");
  if (running && !end) {
    if (start > new Date()) { out.classList.add("warn"); return (out.textContent = "Beginn liegt in der Zukunft"); }
    out.textContent = `Läuft seit ${hm((Date.now() - start) / 1000)} h – Ende eintragen, um den Timer zu dieser Zeit zu beenden`;
  } else {
    if (isNaN(end)) return (out.textContent = "");
    const dur = (end - start) / 1000;
    out.textContent = `Dauer ${hm(dur)} h${end.getDate() !== start.getDate() ? " (endet am Folgetag)" : ""}`;
    if (running) out.textContent += " – Timer wird beim Sichern beendet";
    if (end > new Date(Date.now() + 60e3) && running) { out.classList.add("warn"); out.textContent = "Ende liegt in der Zukunft – zum Beenden jetzt „Stopp“ benutzen"; }
    else if (dur === 0 || dur > 12 * 3600) { out.classList.add("warn"); out.textContent += dur === 0 ? " – Beginn und Ende gleich?" : " – ungewöhnlich lang, bitte prüfen"; }
  }
  // Überschneidung mit anderen Zeiten desselben Tages?
  const s = start / 1000, t = (end || new Date()) / 1000;
  const hit = state.dayEntries.find((x) => x.id !== state.editing?.id && s < (x.end ?? Date.now() / 1000) && x.start < t);
  if (hit) {
    ov.hidden = false;
    ov.textContent = `Überschneidet sich mit ${hit.customer} ${clock(hit.start)} – ${hit.running ? "läuft" : clock(hit.end)}`;
  }
}

function adjust(kind) {
  const f = $("#dlg-entry form");
  if (kind === "now") f.end.value = hhmm(new Date());
  else {
    const [h, m] = (f.end.value || f.start.value).split(":").map(Number);
    const t = ((h * 60 + m + Number(kind)) % 1440 + 1440) % 1440;
    f.end.value = `${pad(Math.floor(t / 60))}:${pad(t % 60)}`;
  }
  updateDuration();
}

// Wirft bei Fehlern – der Dialog bleibt dann offen und zeigt die Meldung
async function saveEntry() {
  const f = $("#dlg-entry form"), e = state.editing;
  const { start, end } = entryTimes();
  if (isNaN(start) || (end && isNaN(end))) throw new Error("Bitte Tag und Uhrzeiten prüfen");
  const body = { customer_id: Number(f.customer_id.value), start: Math.floor(start / 1000), note: f.note.value.trim() };
  if (end) body.end = Math.floor(end / 1000);
  if (!e?.running) body.booked = f.booked.checked;
  if (isAdmin() && f.user_id.value && Number(f.user_id.value) !== e?.user_id) body.user_id = Number(f.user_id.value);
  if (e) await api("PATCH", `/api/entries/${e.id}`, body);
  else await api("POST", "/api/entries", body);
  toast(!e ? `Nachgetragen: ${customer(body.customer_id)?.name} ${hm(body.end - body.start)} h`
    : e.running && end ? `Timer beendet: ${hm(body.end - body.start)} h` : "Gespeichert");
  refresh();
}

async function deleteEntry() {
  const e = state.editing;
  if (!confirm(e.running ? "Laufenden Timer löschen? Die Zeit wird nicht gespeichert." : "Eintrag löschen?")) return;
  $("#dlg-entry").close("cancel");
  await run(async () => {
    await api("DELETE", `/api/entries/${e.id}`);
    toast("Eintrag gelöscht", e.running ? null : "Rückgängig", () => run(async () => {
      await api("POST", "/api/entries", { customer_id: e.customer_id, start: e.start, end: e.end, note: e.note, booked: e.booked,
                                          ...(e.user_id !== state.me?.id ? { user_id: e.user_id } : {}) });
      toast("Wiederhergestellt"); await refresh();
    }));
    await refresh();
  });
}

// ---------- Kunden ----------
function renderCustomers() {
  const list = searched(), run = runningIds();
  $("#customer-search").hidden = state.customers.length < SEARCH_FROM;
  $("#customer-list").innerHTML = list.length ? list.map((c) => `
    <div data-customer="${c.id}" tabindex="0" role="button"><span class="dot" style="background:${color(c)}"></span>
      <div class="grow">${c.number ? `<span class="cnum">${highlight(c, "number")}</span>` : ""}${highlight(c)}${c.note ? `<div class="muted">${esc(c.note)}</div>` : ""}</div>
      <span class="val">${run.has(c.id) ? "▶ läuft · " : ""}${c.unbooked_s ? `${hm(c.unbooked_s)} h offen` : c.total_s ? "alles gebucht" : "noch keine Zeiten"}</span>
      <span class="chev">›</span></div>`).join("")
    : `<div class="muted">${state.customers.length ? `Kein Kunde passt zu „${esc(state.search)}“` : "Noch keine Kunden – oben rechts „＋ Kunde“ antippen"}</div>`;
}

function openCustomer(c) {
  const dlg = $("#dlg-customer"), f = dlg.querySelector("form");
  state.editing = c;
  state.color = c ? c.color : state.customers.length % COLORS.length;
  f.name.value = c?.name || ""; f.number.value = c?.number || ""; f.note.value = c?.note || "";
  $("#dlg-customer-title").textContent = c ? "Kunde bearbeiten" : "Neuer Kunde";
  $("#customer-delete").hidden = !c || !isAdmin();   // Löschen nimmt die Zeiten aller Benutzer mit
  renderSwatches();
  dlg.returnValue = ""; // sonst wirkt ein früheres „Sichern“ beim Schließen mit Esc nach
  dlg.showModal();
  // Neuer Kunde: gleich den Namen tippen. Bearbeiten: keine Tastatur, bis man ein Feld antippt
  if (c) $("#dlg-customer-title").focus(); else f.name.focus();
}

function renderSwatches() {
  $("#swatches").innerHTML = COLORS.map((col, i) =>
    `<button type="button" data-color="${i}" class="${i === state.color ? "sel" : ""}" style="background:${col}" aria-label="Farbe ${i + 1}"></button>`).join("");
}

async function saveCustomer() {
  const f = $("#dlg-customer form"), c = state.editing;
  const body = { name: f.name.value.trim(), number: f.number.value.trim(), note: f.note.value.trim(), color: state.color };
  if (!body.name) throw new Error("Bitte einen Namen eingeben");
  if (c) { await api("PATCH", `/api/customers/${c.id}`, body); toast("Gespeichert"); }
  else {
    const n = await api("POST", "/api/customers", body);
    toast(`„${n.name}“ angelegt`, "Timer starten", () => startCustomer(n.id));
  }
  refresh();
}

async function deleteCustomer() {
  const c = state.editing;
  const n = c.all_entry_count ?? c.entry_count;
  const msg = n ? `„${c.name}“ und ${plural(n, "Eintrag", "Einträge")} aller Benutzer endgültig löschen? Das lässt sich nicht rückgängig machen.`
    : `„${c.name}“ löschen?`;
  if (!confirm(msg)) return;
  $("#dlg-customer").close("cancel");
  await run(async () => {
    await api("DELETE", `/api/customers/${c.id}${n ? "?force=1" : ""}`);
    if (state.filter === c.id) { state.filter = null; history.replaceState(null, "", hashFor()); }
    toast(`„${c.name}“ gelöscht`);
    if (state.view === "customer") { show("customers", false); history.replaceState(null, "", hashFor()); }
    else await refresh();
  });
}

// ---------- Anmeldung ----------
function showLogin(problem) {
  const dlg = $("#dlg-login"), f = dlg.querySelector("form");
  if (dlg.open) { $("#login-status").textContent = problem ? `⚠︎ ${problem}` : ""; return; }
  document.querySelectorAll("dialog[open]").forEach((d) => d.close("cancel"));
  f.password.value = ""; f.token.value = "";
  $("#login-status").textContent = problem && token() ? `⚠︎ ${problem}` : "";
  dlg.returnValue = "";
  dlg.showModal();
  (f.username.value ? f.password : f.username).focus();
}

function storeToken(v) {
  try { if (v) localStorage.setItem("zeitapp-token", v); else localStorage.removeItem("zeitapp-token"); }
  catch { throw new Error("Speichern auf diesem Gerät nicht möglich (privater Modus?)"); }
}

async function doLogin() {
  const f = $("#dlg-login form"), tok = f.token.value.trim();
  let t;
  if (tok) {   // API-Token (oder alter gemeinsamer Token) direkt – vorher prüfen, damit ein Tippfehler auffällt
    const res = await fetch("/api/me", { headers: { Authorization: `Bearer ${tok}` } }).catch(() => null);
    if (!res) throw new Error("Keine Verbindung zum Server");
    if (res.status === 401) throw new Error("Token ist falsch – bitte nochmal prüfen");
    t = tok;
  } else {
    if (!f.username.value.trim() || !f.password.value) throw new Error("Benutzername und Passwort eingeben");
    const res = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: f.username.value.trim(), password: f.password.value }) }).catch(() => null);
    if (!res) throw new Error("Keine Verbindung zum Server");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || `Fehler ${res.status}`);
    t = data.token;
  }
  storeToken(t);
  f.password.value = ""; f.token.value = "";
  await start();
}

async function loadMe() {
  state.me = await api("GET", "/api/me");
  state.users = await api("GET", "/api/users");   // Nicht-Admins bekommen nur die Namen
  $("#tab-users").hidden = !isAdmin();
}

async function start() {
  try { await loadMe(); } catch (e) { if (!$("#dlg-login").open) toast(e.message, null, null, true); return; }
  applyHash();
  if (state.me.news_seen !== NEWS.id) showNews();
}

// ---------- Was ist neu ----------
function showNews() {
  const dlg = $("#dlg-news");
  if (dlg.open) return;
  $("#news-body").innerHTML = NEWS.sections.filter((s) => !s.admin || isAdmin()).map((s) => `
    <h3>${s.title}</h3>${s.html ? s.html() : `<ul>${s.items.map((i) => `<li>${i}</li>`).join("")}</ul>`}`).join("");
  dlg.returnValue = "";
  dlg.showModal();
  $("#dlg-news-title").focus();   // nicht den Button – sonst schließt ein versehentliches Enter sofort
}

$("#dlg-news").addEventListener("close", () => {
  if (state.me && state.me.news_seen !== NEWS.id) {
    state.me.news_seen = NEWS.id;
    api("POST", "/api/me/news", { id: NEWS.id }).catch(() => { state.me.news_seen = ""; });   // ohne Netz: nächstes Mal wieder
  }
});
$("#account-news").addEventListener("click", showNews);

async function logout() {
  if (!confirm("Auf diesem Gerät abmelden?")) return;
  try { await api("POST", "/api/logout"); } catch { /* auch ohne Netz lokal abmelden */ }
  storeToken("");
  // nichts vom bisherigen Konto stehen lassen (z. B. ein gerade erzeugter Token)
  $("#token-new").hidden = true; $("#token-new-value").textContent = "";
  $("#form-password").reset(); $("#token-list").innerHTML = "";
  Object.assign(state, { me: null, users: [], viewUser: "", customers: [], timer: null, week: [], entries: [] });
  showLogin();
}

// Auswahl, wessen Zeiten angezeigt werden (für alle, sobald es mehrere Benutzer gibt)
function fillUserSelect(sel) {
  sel.hidden = state.users.length < 2;
  if (sel.hidden) return;
  sel.innerHTML = `<option value="">Meine Zeiten</option><option value="all">Alle Benutzer</option>` +
    state.users.filter((u) => u.id !== state.me.id).map((u) => `<option value="${u.id}">${esc(u.display_name)}${u.active ? "" : " (inaktiv)"}</option>`).join("");
  sel.value = state.viewUser;
}

function setViewUser(v) {
  state.viewUser = String(v) === String(state.me.id) ? "" : v;   // eigener Name = „Meine Zeiten“
  run(state.view === "customer" ? loadDetail : loadTimes);
}

// ---------- Mein Konto ----------
function ago(ts) { return ts ? new Date(ts * 1000).toLocaleDateString("de-DE", { day: "numeric", month: "short", year: "numeric" }) : "nie"; }

async function loadAccount() {
  const me = state.me;
  if (!me) return;
  $("#account-name").textContent = me.display_name;
  $("#account-sub").textContent = `${me.username} · ${me.is_admin ? "Admin" : "Benutzer"}` +
    (me.auth === "legacy" ? " · angemeldet mit altem gemeinsamen Token" : me.auth === "api_token" ? " · angemeldet mit API-Token" : "");
  $("#account-users").hidden = $("#account-settings").hidden = !isAdmin();
  $("#form-password").username.value = me.username;
  state.tokens = await api("GET", "/api/me/tokens");
  $("#token-list").hidden = !state.tokens.length;
  $("#token-list").innerHTML = state.tokens.map((t) => `
    <div><div class="grow">${esc(t.name)}<div class="muted">${esc(t.hint)} · erstellt ${ago(t.created)} · zuletzt benutzt ${ago(t.last_used)}</div></div>
      <button class="danger" data-revoke="${t.id}">Widerrufen</button></div>`).join("");
}

async function changePassword(ev) {
  ev.preventDefault();
  const f = ev.target, err = f.querySelector(".form-error"), btn = f.querySelector("button");
  err.hidden = true; btn.disabled = true;
  try {
    const r = await api("POST", "/api/me/password", { current: f.current.value, new: f.new.value });
    f.current.value = f.new.value = "";
    toast(r.message);
  } catch (e) { err.textContent = e.message; err.hidden = false; }
  finally { btn.disabled = false; }
}

async function createToken(ev) {
  ev.preventDefault();
  const f = ev.target;
  await once("token", async () => {
    const t = await api("POST", "/api/me/tokens", { name: f.name.value.trim() });
    f.name.value = "";
    $("#token-new-value").textContent = t.header;   // „Bearer zt_…“ – so kommt es in den Kurzbefehl
    $("#token-new").hidden = false;
    await loadAccount();
  }, f.querySelector("button"));
}

async function revokeToken(id) {
  const t = state.tokens.find((x) => x.id === id);
  if (!t || !confirm(`Token „${t.name}“ widerrufen? Kurzbefehle mit diesem Token funktionieren danach nicht mehr.`)) return;
  await run(async () => { await api("DELETE", `/api/me/tokens/${id}`); toast("Token widerrufen"); await loadAccount(); });
}

// ---------- Server-Einstellungen (Admins) ----------
async function loadSettings() {
  const s = await api("GET", "/api/settings");
  if (state.view !== "settings") return;
  fillSettings(s, state.settingsFresh);
  state.settingsFresh = false;
}

function when(ts) {
  return ts ? new Date(ts * 1000).toLocaleString("de-DE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
}

// forms = false: nur Statuszeilen aktualisieren (regelmäßiges Neuladen soll Eingaben nicht überschreiben)
function fillSettings(s, forms) {
  const fd = $("#form-domain"), fy = $("#form-dyndns"), fs = $("#form-smb"), fi = $("#form-image");
  if (forms) {
    fi.enabled.checked = s.image.enabled; fi.keep.value = s.image.keep;
    fd.domain.value = s.domain;
    fy.name.value = s.dyndns.name; fy.proxied.checked = s.dyndns.proxied; fy.remove_token.checked = false;
    fs.share.value = s.smb.share; fs.dir.value = s.smb.dir; fs.user.value = s.smb.user;
    fs.workgroup.value = s.smb.workgroup; fs.days.value = s.smb.days;
    fy.token.value = fs.password.value = "";
  }
  $("#domain-note").textContent = s.lan_only
    ? `Dieser Server steht auf „nur Heimnetz“ (ZEITAPP_LAN_ONLY) – eine Domain wirkt hier nicht. Erreichbar über Port ${s.lan_port}.`
    : `Ohne Domain nutzt Caddy ein eigenes Zertifikat. Im Heimnetz bleibt Port ${s.lan_port} immer erreichbar.`;
  fy.token.placeholder = s.dyndns.token_set ? "gespeichert – leer lassen = unverändert" : "noch keiner gespeichert";
  $("#dyndns-remove-line").hidden = !s.dyndns.token_set;
  fs.password.placeholder = s.smb.password_set ? "gespeichert – leer lassen = unverändert" : "";
  $("#smb-missing").hidden = s.smb.available;
  const b = s.backup;
  $("#backup-local").textContent = b.local_count
    ? `Auf dem Server: ${plural(b.local_count, "Sicherung", "Sicherungen")}, die neueste vom ${when(b.local_last_ts)} (aufbewahrt ${b.keep_days} Tage)`
    : "Auf dem Server liegt noch keine Sicherung";
  const st = s.smb.status, line = $("#backup-smb-status");
  line.hidden = !s.smb.share || !st;
  if (st) {
    line.textContent = `Netzlaufwerk, ${when(st.ts)}: ${st.ok ? "✓" : "✗"} ${st.message}`;
    line.className = `muted settings-note ${st.ok ? "ok" : "bad"}`;
  }
  const im = s.image, ist = im.status, iline = $("#image-status");
  $("#image-missing").hidden = im.installed;
  $("#image-now").disabled = !im.installed || im.requested || ist?.state === "running";
  iline.hidden = !(im.requested || ist);
  if (im.requested && ist?.state !== "running") { iline.textContent = "Angefordert – startet gleich …"; iline.className = "muted settings-note"; }
  else if (ist) {
    iline.textContent = ist.state === "running" ? `Läuft seit ${when(ist.ts)} …` : `Letztes Image, ${when(ist.ts)}: ${ist.ok ? "✓" : "✗"} ${ist.message}`;
    iline.className = `muted settings-note ${ist.state === "running" ? "" : ist.ok ? "ok" : "bad"}`;
  }
}

async function settingsSubmit(ev, kind, body, after) {
  ev.preventDefault();
  const f = ev.target, err = f.querySelector(".form-error"), btn = f.querySelector("button:not([type=button])");
  err.hidden = true; btn.disabled = true;
  try {
    const r = await api("PUT", `/api/settings/${kind}`, body(f));
    fillSettings(r.settings, true);
    if (after && r.settings[kind]?.share) await after(f);
    else toast(r.message);
  } catch (e) { err.textContent = e.message; err.hidden = false; }
  finally { btn.disabled = false; }
}

async function testSmb(f) {
  const err = f.querySelector(".form-error");
  toast("Gespeichert – teste die Verbindung …");
  try {
    const r = await api("POST", "/api/settings/smb/test");
    err.hidden = true; toast(r.message);
  } catch (e) { err.textContent = `Gespeichert, aber: ${e.message}`; err.hidden = false; }
}

// ---------- Benutzerverwaltung (Admins) ----------
async function loadUsers() {
  state.users = await api("GET", "/api/users");
  $("#user-list").innerHTML = state.users.map((u) => `
    <div class="user-row${u.active ? "" : " inactive"}" data-user="${u.id}" tabindex="0" role="button">
      <div class="grow">${esc(u.display_name)}${u.is_admin ? '<span class="badge admin">Admin</span>' : ""}${u.active ? "" : '<span class="badge">inaktiv</span>'}
        <div class="muted">${esc(u.username)}${u.id === state.me.id ? " · das bist du" : ""} · ${plural(u.entry_count, "Eintrag", "Einträge")}</div></div>
      <span class="chev">›</span></div>`).join("");
}

function openUser(u) {
  const dlg = $("#dlg-user"), f = dlg.querySelector("form");
  state.editing = u;
  f.username.value = u?.username || ""; f.display_name.value = u?.display_name || "";
  f.password.value = ""; f.password.required = !u;
  $("#user-password-label").textContent = u ? "Neues Passwort (leer = unverändert)" : "Passwort (mind. 8 Zeichen)";
  f.is_admin.checked = !!u?.is_admin; f.active.checked = u ? u.active : true;
  $("#user-active-line").hidden = !u;
  $("#dlg-user-title").textContent = u ? "Benutzer bearbeiten" : "Neuer Benutzer";
  dlg.returnValue = "";
  dlg.showModal();
  if (u) $("#dlg-user-title").focus(); else f.username.focus();
}

async function saveUser() {
  const f = $("#dlg-user form"), u = state.editing;
  const body = { username: f.username.value.trim(), display_name: f.display_name.value.trim(), is_admin: f.is_admin.checked };
  const pw = f.password.value;
  if (u) {
    body.active = f.active.checked;
    await api("PATCH", `/api/users/${u.id}`, body);
    if (pw) await api("POST", `/api/users/${u.id}/password`, { password: pw });
    toast(pw ? "Gespeichert – Passwort neu gesetzt" : "Gespeichert");
    if (u.id === state.me.id) await loadMe();
  } else {
    const n = await api("POST", "/api/users", { ...body, password: pw });
    toast(`„${n.display_name}“ angelegt`);
  }
  refresh();
}

// ---------- Ereignisse ----------
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
$("#btn-action").addEventListener("click", () => (state.view === "customers" ? openCustomer(null)
  : state.view === "users" ? openUser(null) : openEntry(null)));
$("#btn-settings").addEventListener("click", () => show("account"));
$("#account-users").addEventListener("click", () => show("users"));
$("#account-settings").addEventListener("click", () => show("settings"));
$("#settings-back").addEventListener("click", () => goBack("#konto", () => show("account")));
$("#form-domain").addEventListener("submit", (ev) => settingsSubmit(ev, "domain", (f) => ({ domain: f.domain.value.trim() })));
$("#form-dyndns").addEventListener("submit", (ev) => settingsSubmit(ev, "dyndns", (f) => ({
  name: f.name.value.trim(), token: f.token.value.trim(), proxied: f.proxied.checked, remove_token: f.remove_token.checked })));
$("#form-smb").addEventListener("submit", (ev) => settingsSubmit(ev, "smb", (f) => ({
  share: f.share.value.trim(), dir: f.dir.value.trim(), user: f.user.value.trim(), password: f.password.value,
  workgroup: f.workgroup.value.trim(), days: f.days.value === "" ? 90 : Number(f.days.value) }), testSmb));
$("#dyndns-check").addEventListener("click", (ev) => once("dyndns-check", async () => {
  const out = $("#dyndns-out");
  out.hidden = false; out.textContent = "Frage Cloudflare …";
  try { out.textContent = (await api("POST", "/api/settings/dyndns/check")).message; }
  catch (e) { out.textContent = e.message; }
}, ev.currentTarget));
$("#form-image").addEventListener("submit", (ev) => settingsSubmit(ev, "image", (f) => ({
  enabled: f.enabled.checked, keep: f.keep.value === "" ? 4 : Number(f.keep.value) })));
$("#image-now").addEventListener("click", (ev) => once("image-now", async () => {
  const f = $("#form-image"), err = f.querySelector(".form-error");
  try {
    const r = await api("POST", "/api/settings/image/now");
    err.hidden = true; fillSettings(r.settings, false); toast(r.message);
  } catch (e) { err.textContent = e.message; err.hidden = false; }
}, ev.currentTarget));
$("#backup-now").addEventListener("click", (ev) => once("backup-now", async () => {
  try {
    const r = await api("POST", "/api/settings/backup");
    fillSettings(r.settings, false); toast(r.message);
  } catch (e) { await loadSettings(); throw e; }
}, ev.currentTarget));
$("#form-password").addEventListener("submit", changePassword);
$("#form-token").addEventListener("submit", createToken);
$("#token-list").addEventListener("click", (ev) => { const b = ev.target.closest("[data-revoke]"); if (b) revokeToken(Number(b.dataset.revoke)); });
$("#token-copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("#token-new-value").textContent); toast("Kopiert"); }
  catch { toast("Kopieren nicht möglich – Token antippen und markieren"); }
});
$("#token-done").addEventListener("click", () => { $("#token-new").hidden = true; $("#token-new-value").textContent = ""; });
$("#btn-logout").addEventListener("click", logout);
$("#user-list").addEventListener("click", (ev) => { const r = ev.target.closest("[data-user]"); if (r) openUser(state.users.find((u) => u.id === Number(r.dataset.user))); });
$("#times-user").addEventListener("change", (ev) => setViewUser(ev.target.value));
$("#detail-user").addEventListener("change", (ev) => setViewUser(ev.target.value));
$("#summary-users").addEventListener("click", (ev) => { const r = ev.target.closest("[data-user]"); if (r) setViewUser(r.dataset.user); });
for (const g of ["#customer-grid", "#recent-grid"])
  $(g).addEventListener("click", (ev) => { const t = ev.target.closest(".tile"); if (t) startCustomer(Number(t.dataset.id)); });
$("#grid-empty").addEventListener("click", (ev) => { if (ev.target.id === "grid-new") openCustomer(null); });
// Timer-Karten: Knöpfe und Notizfeld je Karte
$("#timers").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-act]"), card = ev.target.closest("[data-timer]");
  if (!b || !card) return;
  const id = Number(card.dataset.timer), e = runningEntries().find((x) => x.id === id);
  if (!e) return;
  if (b.dataset.act === "stop") stopTimer(id);
  else if (b.dataset.act === "discard") discardTimer(id);
  else openEntry(e, b.dataset.act === "forgot");
});
// kurz warten: Wer nach dem Tippen direkt „Stopp“ drückt, löst erst „change“ aus – Stopp nimmt die Notiz dann mit
$("#timers").addEventListener("change", (ev) => {
  const card = ev.target.closest("[data-timer]");
  if (card && ev.target.matches("[data-note]")) setTimeout(() => saveTimerNote(Number(card.dataset.timer)), 300);
});
$("#timers").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && ev.target.matches("[data-note]")) ev.target.blur(); });

for (const [input, render] of [["#grid-search", renderGrid], ["#customer-search", renderCustomers]]) {
  $(input).addEventListener("input", (ev) => { state.search = ev.target.value.trim(); render(); });
  $(input).addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && ev.target.value) { ev.preventDefault(); ev.target.value = ""; state.search = ""; render(); return; }
    if (ev.key !== "Enter") return;
    const hits = searched();
    if (hits.length === 1) input === "#grid-search" ? startCustomer(hits[0].id) : openDetail(hits[0].id);
  });
}

$("#month-prev").addEventListener("click", () => shiftMonth(-1));
$("#month-next").addEventListener("click", () => shiftMonth(1));
$("#month-today").addEventListener("click", () => { state.month = monthKey(new Date()); run(loadTimes); });
$("#times-customer").addEventListener("change", (ev) => setFilter(Number(ev.target.value) || null));
$("#times-back").addEventListener("click", () => goBack("#zeiten", () => setFilter(null)));
$("#times-booked").addEventListener("click", (ev) => { const b = ev.target.closest("[data-f]"); if (b) { state.booked = b.dataset.f; run(loadTimes); } });
$("#summary").addEventListener("click", (ev) => { const r = ev.target.closest("[data-filter]"); if (r) setFilter(Number(r.dataset.filter)); });
$("#entries").addEventListener("click", (ev) => {
  const chk = ev.target.closest("[data-book]");
  if (chk) return toggleBooked(state.entries, Number(chk.dataset.book));
  const r = ev.target.closest("[data-entry]");
  if (r) openIfAllowed(state.entries.find((e) => e.id === Number(r.dataset.entry)));
});
$("#btn-export").addEventListener("click", exportTimes);

$("#customer-list").addEventListener("click", (ev) => { const r = ev.target.closest("[data-customer]"); if (r) openDetail(Number(r.dataset.customer)); });
$("#detail-back").addEventListener("click", () => goBack("#kunden", () => show("customers")));
$("#detail-edit").addEventListener("click", () => openCustomer(customer(state.detail)));
$("#detail-export").addEventListener("click", exportDetail);
$("#detail-start").addEventListener("click", () => startCustomer(state.detail));
$("#btn-book-all").addEventListener("click", bookAll);
$("#detail-filter").addEventListener("click", (ev) => { const b = ev.target.closest("[data-f]"); if (b) { state.detailFilter = b.dataset.f; run(loadDetail); } });
$("#detail-entries").addEventListener("click", (ev) => {
  const chk = ev.target.closest("[data-book]");
  if (chk) return toggleBooked(state.detailEntries, Number(chk.dataset.book));
  const r = ev.target.closest("[data-entry]");
  if (r) openIfAllowed(state.detailEntries.find((e) => e.id === Number(r.dataset.entry)));
});
// Zeilen mit role="button" auch per Tastatur bedienbar
document.addEventListener("keydown", (ev) => {
  if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches?.('[role="button"]')) { ev.preventDefault(); ev.target.click(); }
});

$("#swatches").addEventListener("click", (ev) => { const b = ev.target.closest("[data-color]"); if (b) { state.color = Number(b.dataset.color); renderSwatches(); } });
$("#customer-delete").addEventListener("click", deleteCustomer);
$("#dlg-entry form").addEventListener("input", updateDuration);
$("#dlg-entry form").day.addEventListener("change", loadDayEntries);
$("#dlg-entry").querySelectorAll("[data-adj]").forEach((b) => b.addEventListener("click", () => adjust(b.dataset.adj)));
$("#entry-delete").addEventListener("click", deleteEntry);
$("#dlg-entry form").user_id.addEventListener("change", loadDayEntries);
// Ohne Anmeldung lässt sich der Anmeldedialog nicht wegklicken (Esc)
$("#dlg-login").addEventListener("cancel", (ev) => ev.preventDefault());

// Enter / Absenden eines Dialogs = „Sichern“, außer es kam ausdrücklich von „Abbrechen“
// (unabhängig davon, welchen Button der Browser beim Enter als Auslöser meldet). Der Dialog schließt
// erst, wenn das Speichern geklappt hat – bei einem Fehler bleibt er mit allen Eingaben offen und
// zeigt die Meldung (ein Toast läge hinter dem Dialog).
const SAVE = { "dlg-customer": saveCustomer, "dlg-entry": saveEntry, "dlg-login": doLogin, "dlg-user": saveUser };
document.querySelectorAll("dialog form:not([data-plain])").forEach((form) => form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const dlg = form.closest("dialog"), cancel = ev.submitter?.value === "cancel";
  if (cancel) return dlg.close("cancel");
  const btn = form.querySelector('[value="save"]'), err = form.querySelector(".form-error");
  if (btn.disabled) return;
  btn.disabled = true; err.hidden = true;
  try {
    await SAVE[dlg.id]?.();
    dlg.close("save");
  } catch (e) {
    err.textContent = e.message || "Speichern fehlgeschlagen"; err.hidden = false;
  } finally { btn.disabled = false; }
}));
// Fehlermeldung verschwindet beim Weitertippen und beim nächsten Öffnen
document.querySelectorAll("dialog").forEach((dlg) => {
  const hideErr = () => { const e = dlg.querySelector(".form-error"); if (e) e.hidden = true; };
  dlg.addEventListener("input", hideErr);
  dlg.addEventListener("close", hideErr);
});
// Klick auf den abgedunkelten Hintergrund schließt einen Dialog ohne zu speichern
document.querySelectorAll("dialog").forEach((dlg) => dlg.addEventListener("click", (ev) => {
  if (ev.target !== dlg || dlg.id === "dlg-login") return;
  const r = dlg.getBoundingClientRect();
  if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dlg.close("cancel");
}));

// Beim Zurückkehren in die App (z. B. nach Start/Stopp auf der Uhr) neu laden, sonst alle 30 s
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
// Ohne Netz nicht alle 30 s eine Fehlermeldung zeigen – sobald es wieder da ist, sofort neu laden
setInterval(() => { if (navigator.onLine && !document.hidden && !dialogOpen() && token() && document.activeElement?.tagName !== "INPUT") refresh(); }, 30000);
window.addEventListener("online", () => { if (token()) { toast("Wieder verbunden"); refresh(); } });

window.addEventListener("popstate", applyHash);
if (!location.hash) history.replaceState(null, "", "#timer");
if (!token()) showLogin(); else start();

// Service Worker: lädt immer zuerst frisch vom Server und hält nur für den Fall ohne Netz eine Kopie
// der Oberfläche bereit – so öffnet die App auch im Funkloch und meldet „Keine Verbindung“.
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
