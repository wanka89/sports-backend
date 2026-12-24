/* Sports Backend console — vanilla SPA over the JSON API.
   Views: overview / collect / games (month popover calendar) / tables / settings / api.
   No build step on purpose. */
"use strict";

// ---------------------------------------------------------------- helpers

const $ = (sel, root = document) => root.querySelector(sel);

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

// ---------------------------------------------------------------- UI and data language

// Interface and API language: default "en"; the choice is sticky in localStorage
// and the switcher lives in the topbar. The API rule: only "ru" is Russian,
// anything else is English. Admin endpoints ignore the param — harmless.
const LANG_KEY = "sports-lang";
let lang = "en";
try { lang = localStorage.getItem(LANG_KEY) === "ru" ? "ru" : "en"; } catch { /* Use default. */ }
const locale = () => lang === "ru" ? "ru-RU" : "en-GB";
let viewRequest = new AbortController();
// stage 33: the collect view's live progress stream (SSE); closed on every
// view switch so a background tab does not hold the connection open
let collectES = null;

function stopCollectStream() {
  if (collectES) { collectES.close(); collectES = null; }
}

function recover(error, value) {
  if (error.name === "AbortError") throw error;
  return value;
}

function syncLangButtons() {
  for (const btn of document.querySelectorAll("#lang-switch .lang-btn")) {
    btn.classList.toggle("is-active", btn.dataset.lang === lang);
    btn.setAttribute("aria-pressed", String(btn.dataset.lang === lang));
  }
  document.documentElement.lang = lang;
  document.title = "Sports Backend — " + t("Панель сервера");
  $(".brand-sub").textContent = t("Панель сервера");
  for (const btn of document.querySelectorAll("#nav .nav-btn")) {
    $("span", btn).textContent = viewMeta()[btn.dataset.view][0];
  }
  $("#refresh-btn span").textContent = t("Обновить");
  $("#refresh-btn").title = t("Обновить данные");
  $("#lang-switch").setAttribute("aria-label", t("Язык интерфейса"));
  syncConnection();
}

function setLang(next) {
  if (!["ru", "en"].includes(next) || next === lang) return;
  lang = next;
  try { localStorage.setItem(LANG_KEY, lang); } catch { /* Storage may be disabled. */ }
  $("#toast").hidden = true;
  state.leagues = null; // league names come from /leagues — language-dependent cache
  syncLangButtons();
  syncThemeBtn(); // the theme button's title is localized too
  render(state.view);   // re-fetch the current view in the new language
}

// ---------------------------------------------------------------- theme (stage 31)

// Dark is the brand default. The manual pick is sticky in localStorage; the
// topbar button flips dark<->light. Auto-follow of the OS theme
// (prefers-color-scheme) is an opt-in setting in the settings view
// (sports-theme-auto, default off); the head script in index.html applies
// the same rule before first paint so there is no flash.
const THEME_KEY = "sports-theme";
const THEME_AUTO_KEY = "sports-theme-auto";
let theme = "dark";
let themeAuto = false;
try {
  theme = localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
  themeAuto = localStorage.getItem(THEME_AUTO_KEY) === "1";
} catch { /* Use defaults. */ }
const sysLight = () =>
  typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: light)").matches;
const effectiveTheme = () => (themeAuto ? (sysLight() ? "light" : "dark") : theme);

function syncThemeBtn() {
  const btn = $("#theme-btn");
  if (!btn) return;
  const label = effectiveTheme() === "light" ? t("Тёмная тема") : t("Светлая тема");
  btn.title = label;
  btn.setAttribute("aria-label", label);
}

function applyTheme() {
  document.documentElement.setAttribute("data-theme", effectiveTheme());
  syncThemeBtn();
}

function setTheme(next) {
  theme = next === "light" ? "light" : "dark";
  try { localStorage.setItem(THEME_KEY, theme); } catch { /* Storage may be disabled. */ }
  applyTheme();
  if (state.view === "settings") renderSettings(); // keep the pills honest
}

function setThemeAuto(on) {
  themeAuto = !!on;
  try {
    if (themeAuto) localStorage.setItem(THEME_AUTO_KEY, "1");
    else localStorage.removeItem(THEME_AUTO_KEY);
  } catch { /* Storage may be disabled. */ }
  applyTheme();
  if (state.view === "settings") renderSettings(); // keep the pills honest
}

// follow live OS-level theme changes while auto is on
if (typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: light)").addEventListener) {
  matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
    if (themeAuto) applyTheme();
  });
}

async function api(path) {
  const signal = viewRequest.signal;
  const sep = path.includes("?") ? "&" : "?";
  const r = await fetch(`${path}${sep}lang=${lang}`, { signal });
  if (!r.ok) throw new Error(`${path} -> ${r.status}`);
  const data = await r.json();
  signal.throwIfAborted();
  return data;
}

const fmtTime = (ms) => new Date(ms).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
const fmtDay = (ms) => new Date(ms).toLocaleDateString(locale(), { day: "2-digit", month: "short" });

function fmtAgo(ms) {
  if (!ms) return t("ни разу");
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return `${s} ${t("с назад")}`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} ${t("мин назад")}`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h} ${t("ч назад")}`;
  return `${Math.round(h / 24)} ${t("дн назад")}`;
}

// 60 -> "60 с", 1800 -> "30 мин", 21600 -> "6 ч".
const fmtDur = (sec) =>
  sec >= 3600 && sec % 3600 === 0 ? `${sec / 3600} ${t("ч")}`
  : sec >= 60 && sec % 60 === 0 ? `${sec / 60} ${t("мин")}`
  : `${sec} ${t("с")}`;

// Day keys are UTC days — the same boundaries the backend filters on.
function todayISO(offset = 0) {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + offset);
  return d.toISOString().slice(0, 10);
}

function shiftISO(iso, days) {
  const d = new Date(iso + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

const fullDate = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString(locale(), { timeZone: "UTC", weekday: "long", day: "numeric", month: "long", year: "numeric" });
const shortDate = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString(locale(), { timeZone: "UTC", day: "numeric", month: "long" });
const utcDate = (iso) => new Date(iso + "T00:00:00Z");
const monthName = (iso) => {
  const s = utcDate(iso.slice(0, 8) + "01").toLocaleDateString(locale(), { timeZone: "UTC", month: "long", year: "numeric" });
  return s.charAt(0).toUpperCase() + s.slice(1);
};
const shiftMonth = (iso, months) => {
  const d = utcDate(iso.slice(0, 8) + "01");
  d.setUTCMonth(d.getUTCMonth() + months);
  return d.toISOString().slice(0, 10);
};
const monthOf = (iso) => iso.slice(0, 8) + "01";

const ICON = {
  search: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>',
  trophy: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2h12v6a6 6 0 0 1-12 0Z"/><path d="M12 8v6"/><path d="M8 14h8v3a5 5 0 0 1-8 0Z" transform="translate(0 0)"/><path d="M6 20h12"/></svg>',
  server: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="8" rx="2"/><rect x="3" y="13" width="18" height="8" rx="2"/><circle cx="7" cy="7" r="1"/><circle cx="7" cy="17" r="1"/></svg>',
  chevL: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>',
  chevR: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
  pause: '<svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5" y="4" width="5" height="16" rx="1.5"/><rect x="14" y="4" width="5" height="16" rx="1.5"/></svg>',
  play: '<svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4.8v14.4a1 1 0 0 0 1.54.84l11.3-7.2a1 1 0 0 0 0-1.68L8.54 3.96A1 1 0 0 0 7 4.8Z"/></svg>',
  check:    '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>',
  x:        '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
  database: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3"/></svg>',
  users:    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 4 4"/></svg>',
  list:     '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M8 6h13"/><path d="M8 12h13"/><path d="M8 18h13"/><path d="M3 6h.01"/><path d="M3 12h.01"/><path d="M3 18h.01"/></svg>',
  globe:    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>',
};

function skeleton(n) {
  return `<div class="skeleton">${'<div class="sk-row"></div>'.repeat(n)}</div>`;
}

function empty(title, hint, icon = "search") {
  return `<div class="empty">${ICON[icon]}<div class="empty-title">${esc(title)}</div><div class="empty-hint">${esc(hint)}</div></div>`;
}

function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  t.classList.toggle("is-bad", bad);
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { t.hidden = true; }, bad ? 6000 : 3000);
}

// ---------------------------------------------------------------- state

const state = {
  view: "overview",
  leagues: null,        // cached /leagues
  status: null,         // cached /admin/status
  gamesDay: null,       // selected day in the calendar
  sport: "all",         // sport filter in the calendar
  calLeague: "all",     // league filter in the calendar ("all" = every league)
  dayGames: [],         // last loaded day's games
  collectDay: null,
  collectStandings: true,
  tablesLeague: null,   // last selected league in the tables view
  transfersLeague: "all", // transfers view: "all" = every league (global feed)
  transfersType: "all",   // transfers view: "all" = every move type
};

// ---------------------------------------------------------------- shared date picker
//
// Every place that picks a date uses the same month popover (stage 28, the
// note on the plan: «выезжающий календарь везде, где можно выбирать дату»):
// markup from datePickerHTML(id, dayISO), state via mountDatePicker, day
// changes via setPickerDay/shiftPickerDay. The document-level listeners at
// the bottom of this section are registered once and dispatch to whichever
// picker is mounted — render() clears Pickers on every view change.

const Pickers = {};

function datePickerHTML(id, dayISO) {
  return `<div class="date-picker">
    <button class="date-btn" id="${id}-btn" aria-expanded="false">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18"/><path d="M8 4v-2"/><path d="M16 4v-2"/></svg>
      <span id="${id}-label">${esc(fullDate(dayISO))}</span>
      <svg class="caret" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>
    </button>
    <div class="cal-pop" id="${id}-pop" hidden></div>
  </div>`;
}

function mountDatePicker(id, dayISO, onPick) {
  Pickers[id] = { month: monthOf(dayISO), selected: dayISO, onPick };
}

function renderPicker(id) {
  const p = Pickers[id];
  const pop = $("#" + id + "-pop");
  if (p && pop) pop.innerHTML = calHTML(p.month, p.selected);
}

function openPicker(id) {
  closeAllPickers();
  const pop = $("#" + id + "-pop");
  if (!pop) return;
  renderPicker(id);
  pop.hidden = false;
  $("#" + id + "-btn")?.setAttribute("aria-expanded", "true");
}

function closePicker(id) {
  const pop = $("#" + id + "-pop");
  if (!pop) return;
  pop.hidden = true;
  $("#" + id + "-btn")?.setAttribute("aria-expanded", "false");
}

function closeAllPickers() {
  for (const id of Object.keys(Pickers)) closePicker(id);
}

// Single entry point for day changes (popup pick, arrows, hotkeys, «Сегодня»):
// updates label + popup and calls the view's onPick.
function setPickerDay(id, iso) {
  const p = Pickers[id];
  if (!p) return;
  p.selected = iso;
  p.month = monthOf(iso);
  const label = $("#" + id + "-label");
  if (label) label.textContent = fullDate(iso);
  renderPicker(id);
  p.onPick(iso);
}

const shiftPickerDay = (id, days) => {
  const p = Pickers[id];
  if (p) setPickerDay(id, shiftISO(p.selected, days));
};

// Delegated popover wiring — one set of document listeners for every picker
// (the old per-view listeners leaked on each re-render).
document.addEventListener("click", (e) => {
  const btn = e.target.closest(".date-btn");
  if (btn) {
    const id = btn.id.replace(/-btn$/, "");
    const pop = $("#" + id + "-pop");
    if (pop) (pop.hidden ? openPicker : closePicker)(id);
    return;
  }
  const pop = e.target.closest(".cal-pop");
  if (pop) {
    const id = pop.id.replace(/-pop$/, "");
    const arrow = e.target.closest(".cal-arrow");
    if (arrow) {
      const p = Pickers[id];
      if (p) {
        p.month = shiftMonth(p.month, arrow.classList.contains("cal-prev") ? -1 : 1);
        renderPicker(id);
      }
      return;
    }
    const cell = e.target.closest(".cal-cell");
    if (!cell) return;
    setPickerDay(id, cell.dataset.day);
    closePicker(id);
    return;
  }
  if (!e.target.closest(".date-picker")) closeAllPickers();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { closeAllPickers(); return; }
  // [ / ] shift the games-view day (stage 28); never while typing/selecting.
  if (state.view !== "games" || !Pickers["date"] || e.target.closest?.("input, select, textarea")) return;
  if (e.key === "[") shiftPickerDay("date", -1);
  else if (e.key === "]") shiftPickerDay("date", 1);
});

// ---------------------------------------------------------------- live ticker
//
// While the open view shows a day that still has live games, it re-fetches
// silently every 60 s (stage 28). One timer app-wide; render() stops it on
// every view change. The indicator pill (#live-ind) pauses/resumes it; a
// hidden tab does not tick, and returning to the tab refreshes once.

const LIVE_TICK_MS = 60_000;
let liveTick = null; // { fetchNow, paused, timer }

function startLiveTicker(fetchNow) {
  stopLiveTicker();
  liveTick = {
    fetchNow,
    paused: false,
    timer: setInterval(() => {
      if (!liveTick || liveTick.paused || document.visibilityState !== "visible") return;
      liveTick.fetchNow();
    }, LIVE_TICK_MS),
  };
}

function stopLiveTicker() {
  if (liveTick) clearInterval(liveTick.timer);
  liveTick = null;
}

function liveIndicatorHTML() {
  if (!liveTick) return "";
  const title = liveTick.paused ? t("Возобновить автообновление") : t("Пауза автообновления");
  const cls = liveTick.paused ? "pill pill-mute" : "pill pill-live";
  return `<span class="${cls}">${esc(t("авто"))} · 60 ${t("с")}<button class="pill-live-btn" data-live-toggle title="${esc(title)}" aria-label="${esc(title)}">${liveTick.paused ? ICON.play : ICON.pause}</button></span>`;
}

function syncLiveIndicator() {
  const el = $("#live-ind");
  if (el) el.innerHTML = liveIndicatorHTML();
}

document.addEventListener("click", (e) => {
  const tog = e.target.closest("[data-live-toggle]");
  if (!tog || !liveTick) return;
  liveTick.paused = !liveTick.paused;
  if (!liveTick.paused) liveTick.fetchNow();
  syncLiveIndicator();
});

document.addEventListener("visibilitychange", () => {
  if (liveTick && !liveTick.paused && document.visibilityState === "visible") liveTick.fetchNow();
});

const viewMeta = () => ({
  overview: [t("Обзор"), t("Здоровье сервера, источники и сегодняшние игры")],
  collect:  [t("Сбор данных"), t("Запуск коллекции вручную и состояние провайдеров")],
  games:    [t("Календарь игр"), t("Выберите день в календаре — игры сгруппированы по видам спорта, live и ближайшие сверху")],
  tables:   [t("Таблицы"), t("Турнирные таблицы сезонов")],
  transfers: [t("Трансферы"), t("Лента футбольных трансферов sports.ru: переходы, аренды, свободные агенты — новые сверху")],
  settings: [t("Настройки"), t("Что именно собирает бэкенд — и темп опроса источников")],
  api:      ["API", t("Как фронтенду подключаться к данным: эндпоинты, примеры, сценарии")],
});

const sportLabels = () => ({
  soccer: t("Футбол"), hockey: t("Хоккей"), basketball: t("Баскетбол"),
  tennis: t("Теннис"), mma: t("ММА"), volleyball: t("Волейбол"),
  football: t("Амер. футбол"), baseball: t("Бейсбол"), racing: t("Автоспорт"), cricket: t("Крикет"),
  other: t("Разное"),
});
const sportLabel = (s) => sportLabels()[s] ?? s;

// Catalog groups (optgroup labels in league pickers).
const groupLabels = () => ({
  Football: t("Футбол"), Hockey: t("Хоккей"), Basketball: t("Баскетбол"), Cricket: t("Крикет"),
  "US sports": t("Спорты США"), Motorsport: t("Автоспорт"), Fighting: t("Единоборства"), Tennis: t("Теннис"),
});
const groupLabel = (g) => groupLabels()[g] ?? g;

// ---------------------------------------------------------------- league picker

function leagueOptions(selected) {
  const groups = {};
  for (const lg of state.leagues) {
    (groups[lg.group || t("Разное")] ??= []).push(lg);
  }
  const order = ["Football", "Hockey", "Basketball", "Cricket", "US sports", "Motorsport", "Fighting", "Tennis"];
  const names = Object.keys(groups).sort((a, b) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99));
  return names.map((g) =>
    `<optgroup label="${esc(groupLabel(g))}">` +
    groups[g].map((lg) =>
      `<option value="${esc(lg.id)}"${lg.id === selected ? " selected" : ""}>${esc(lg.name)}</option>`
    ).join("") + "</optgroup>"
  ).join("");
}

async function ensureLeagues() {
  if (!state.leagues) state.leagues = await api("/leagues");
}

// ---------------------------------------------------------------- game card

// live → pre (by start time, so games about to start sit on top) → post.
const STATE_RANK = { live: 0, pre: 1, post: 2 };
const sortGames = (list) =>
  [...list].sort((a, b) => (STATE_RANK[a.state] - STATE_RANK[b.state]) || (a.start_ms - b.start_ms));

// Game card. The league label travels with the card as a header strip (stage
// 30: the old footer read flat on wide screens) — lists are grouped by sport,
// not by league.
function gameCard(g) {
  const logo = (s) => s.logo_url ? `<img class="side-logo" src="${esc(s.logo_url)}" alt="" loading="lazy">` : "";
  const side = (s, isWinner) => s
    ? `<div class="side${isWinner ? " is-winner" : ""}">${logo(s)}<span class="side-name">${esc(s.name ?? "—")}</span></div>`
    : "";
  // compact live badge — a wide pill would squeeze the club names, so the
  // period/minute travels below the score as a small wrappable line
  const badge = g.state === "live" ? `<span class="pill pill-live">${t("В ЭФИРЕ")}</span>` : "";
  const status = g.state === "live" && g.status_text ? `<div class="game-status">${esc(g.status_text)}</div>` : "";
  const score = (g.home?.score != null && g.away?.score != null)
    ? `<div class="score">${esc(g.home.score)} : ${esc(g.away.score)}</div>` : "";
  const showDay = fmtDay(g.start_ms) !== fmtDay(Date.now());
  // starting within the hour: highlight the time so "about to start" games stand out
  const soon = g.state === "pre" && g.start_ms - Date.now() < 3_600_000;
  return `<div class="game-card${g.state === "live" ? " is-live" : ""}">
    <div class="game-league">
      <span class="game-league-name">${esc(g.league_name)}</span>
      <span class="game-league-src">${esc(g.source)}</span>
    </div>
    <div class="game-time"><span${soon ? ' class="is-soon"' : ""}>${fmtTime(g.start_ms)}</span>${showDay ? `<span class="day">${esc(fmtDay(g.start_ms))}</span>` : ""}</div>
    <div class="game-sides">${side(g.home, g.winner === "home")}${side(g.away, g.winner === "away")}</div>
    <div class="game-meta">${badge}<div class="game-score">${score}</div>${status}</div>
  </div>`;
}

// ---------------------------------------------------------------- standings table

// stage 24: labels for the multiple-table selector — a league may carry
// several tables (tennis singles today; doubles/race keys reserved).
const TABLE_LABELS = { singles: () => t("Сингл"), doubles: () => t("Пары"), race: () => t("Гонка сезона") };

// Grouping: conferences render as group rows; when the rows also carry
// divisions (KHL/NHL/NBA conference × division, MHL conference + tier, soccer
// groups), divisions nest as sub-rows inside the conference and the team row
// keeps only the rank tag. Conference-only tables stay single-level, and
// tables without conferences render flat with the old inline division tag.
function standingsTable(rows, sport) {
  // stage 24: tennis has no И/В/П/goals columns — a ranking table shows the
  // position, the movement vs the previous ranking (previous_position) and
  // the points total.
  if (sport === "tennis") {
    const move = (r) => {
      if (r.previous_position == null) return '<td class="num"></td>';
      const d = r.previous_position - r.position;
      if (d > 0) return `<td class="num" style="color:var(--ok)">▲${d}</td>`;
      if (d < 0) return `<td class="num" style="color:var(--bad)">▼${-d}</td>`;
      return '<td class="num" style="color:var(--text-3)">—</td>';
    };
    const body = rows
      .slice().sort((a, b) => a.position - b.position)
      .map((r) =>
        `<tr><td class="pos stick-l">${r.position}</td>${move(r)}` +
        `<td class="club-stick stick-l"><div class="club-cell">${r.logo_url ? `<img src="${esc(r.logo_url)}" alt="" loading="lazy">` : ""}<span class="name">${esc(r.club_name)}</span></div></td>` +
        `<td class="num points">${r.points}</td></tr>`)
      .join("");
    return `<div class="table-wrap"><div class="table-scroll"><table class="standings"><thead><tr>` +
      `<th class="stick-l">№</th><th class="th-num">±</th><th class="club-stick stick-l">${t("Игрок")}</th><th class="th-num">${t("Очки рейтинга")}</th></tr></thead><tbody>${body}</tbody></table></div></div>`;
  }

  const goalsLabel = sport === "basketball" ? t("Очки") : sport === "hockey" ? t("Шайбы") : t("Голы");
  const hasDraws = sport === "soccer";
  const byConference = rows.some((r) => r.conference);
  const byDivision = byConference && rows.some((r) => r.division);

  let html = '<div class="table-wrap"><div class="table-scroll"><table class="standings"><thead><tr>' +
    `<th class="stick-l">№</th><th class="club-stick stick-l">${t("Клуб")}</th><th class="th-num">${t("И")}</th>` + (hasDraws ? `<th class="th-num">${t("Н")}</th>` : "") +
    `<th class="th-num">${t("В")}</th><th class="th-num">${t("П")}</th><th class="th-num">${goalsLabel}</th><th class="th-num">${t("О")}</th></tr></thead><tbody>`;

  const groupRow = (label) => `<tr class="group-row"><td colspan="8">${esc(label)}</td></tr>`;
  // nested division sub-row: same group styling, indented and lighter
  const subRow = (label) =>
    `<tr class="group-row group-sub"><td colspan="8" style="padding-left:30px;color:var(--text-3);font-weight:500">${esc(label)}</td></tr>`;
  // teams sort inside a division by division_rank, falling back to the overall position
  const byRank = (a, b) => (a.division_rank ?? a.position) - (b.division_rank ?? b.position);

  if (byConference) {
    for (const conf of [...new Set(rows.map((r) => r.conference))]) {
      const part = rows.filter((r) => r.conference === conf).sort((a, b) => a.position - b.position);
      html += groupRow(conf);
      if (!byDivision) {
        for (const r of part) html += standingsRow(r, hasDraws, false);
        continue;
      }
      // divisions keep their first-appearance order in the payload; rows
      // without a division inside a conference fall to its end
      const divs = [...new Set(rows.filter((r) => r.conference === conf).map((r) => r.division).filter(Boolean))];
      for (const div of divs) {
        html += subRow(div);
        for (const r of part.filter((x) => x.division === div).sort(byRank)) html += standingsRow(r, hasDraws, true);
      }
      for (const r of part.filter((x) => !x.division)) html += standingsRow(r, hasDraws, false);
    }
  } else {
    for (const r of rows) html += standingsRow(r, hasDraws, false);
  }
  return html + "</tbody></table></div></div>";

  function standingsRow(r, hasDraws, nested) {
    const goals = r.goals_for != null && r.goals_against != null ? `${r.goals_for}:${r.goals_against}` : "—";
    // nested mode moves the division name into the sub-row, so the inline tag
    // only repeats the rank; flat mode keeps the old "division · rank" tag
    let divTag = "";
    if (nested) {
      if (r.division_rank != null) divTag = `<span class="tag">${r.division_rank}</span>`;
    } else if (r.division) {
      divTag = `<span class="tag">${esc(r.division.replace(/^(?:\u0414\u0438\u0432\u0438\u0437\u0438\u043e\u043d|Division)\s*/i, ""))}${r.division_rank ? ` · ${r.division_rank}` : ""}</span>`;
    }
    const logo = r.logo_url ? `<img src="${esc(r.logo_url)}" alt="" loading="lazy">` : "";
    return `<tr>
      <td class="pos stick-l">${r.position}</td>
      <td class="club-stick stick-l"><div class="club-cell">${logo}<span class="name">${esc(r.club_name)}</span>${divTag}</div></td>
      <td class="num">${r.played}</td>${hasDraws ? `<td class="num">${r.drawn}</td>` : ""}
      <td class="num">${r.won}</td><td class="num">${r.lost}</td>
      <td class="num">${esc(goals)}</td>
      <td class="num points">${r.points}</td>
    </tr>`;
  }
}

// ---------------------------------------------------------------- providers block (shared)

function providerRows(providers) {
  const rows = providers.map((p) => {
    const pill = p.blocked ? `<span class="pill pill-bad">${t("блок")}</span>`
      : p.enabled ? (p.last_ok_ms ? `<span class="pill pill-ok">${t("онлайн")}</span>` : `<span class="pill pill-mute">${t("ещё не запускался")}</span>`)
      : `<span class="pill pill-mute">${t("выключен")}</span>`;
    const meta = p.last_error
      ? `<span class="err">${esc(p.last_error)}</span>`
      : `${fmtAgo(p.last_ok_ms)}`;
    return `<div class="provider-row">
      <span class="provider-name">${esc(p.name)}</span>${pill}
      <span class="provider-meta">${meta}</span>
    </div>`;
  });
  return rows.join("");
}

// stage 30: small per-provider tiles (overview + collect). `pass` tracks one
// manual collection run — { startedAt, running }: while running, active tiles
// spin; afterwards last_ok_ms >= startedAt earns the green check (the backend
// bumps last_ok_ms only on a clean pass), blocks/disables/skips are marked too.
function providerTiles(providers, pass = null) {
  const tileState = (p) => {
    // stage 33.1: a live pass (from the SSE stream, manual or scheduled) —
    // sources flip one by one as their events arrive, not all at once
    if (pass?.live) {
      if (p.blocked) return { cls: "is-bad", label: t("блок"), icon: ICON.x };
      if (!p.enabled) return { cls: "is-mute", label: t("выключен"), icon: "" };
      if (pass.done.has(p.name)) return { cls: "is-ok", label: t("завершён"), icon: ICON.check };
      if (pass.current === p.name) return { cls: "is-run", label: t("идёт"), icon: `<span class="spinner" aria-hidden="true"></span>` };
      return { cls: "is-mute", label: t("ожидание"), icon: "" };
    }
    if (pass?.running) {
      if (p.blocked) return { cls: "is-bad", label: t("блок"), icon: ICON.x };
      if (!p.enabled) return { cls: "is-mute", label: t("выключен"), icon: "" };
      return { cls: "is-run", label: t("идёт"), icon: `<span class="spinner" aria-hidden="true"></span>` };
    }
    if (pass?.startedAt) {
      if (p.blocked) return { cls: "is-bad", label: t("блок"), icon: ICON.x };
      if (!p.enabled) return { cls: "is-mute", label: t("выключен"), icon: "" };
      if (p.last_ok_ms >= pass.startedAt) return { cls: "is-ok", label: t("завершён"), icon: ICON.check };
      if (p.last_error) return { cls: "is-warn", label: t("с ошибками"), icon: ICON.x };
      return { cls: "is-mute", label: t("пропущен"), icon: "" };
    }
    if (p.blocked) return { cls: "is-bad", label: t("блок"), icon: ICON.x };
    if (!p.enabled) return { cls: "is-mute", label: t("выключен"), icon: "" };
    if (p.last_ok_ms) return { cls: "is-ok", label: t("онлайн"), icon: "" };
    return { cls: "is-mute", label: t("ещё не запускался"), icon: "" };
  };
  return `<div class="provider-grid">` + providers.map((p) => {
    const s = tileState(p);
    return `<div class="ptile ${s.cls}">
      <div class="ptile-top"><span class="ptile-name">${esc(p.name)}</span><span class="ptile-badge">${s.icon}${esc(s.label)}</span></div>
      <div class="ptile-meta">${fmtAgo(p.last_ok_ms)}</div>
      ${p.last_error ? `<div class="ptile-err" title="${esc(p.last_error)}">${esc(p.last_error)}</div>` : ""}
    </div>`;
  }).join("") + `</div>`;
}

// ---------------------------------------------------------------- views: overview

async function renderOverview() {
  await ensureLeagues();
  const st = await api("/admin/status");
  state.status = st;

  const todayGames = await api(`/games/day?date=${todayISO()}`).catch((e) => recover(e, []));

  let ovGames = todayGames;
  const paintToday = () => {
    const el = $("#ov-today");
    if (el) el.innerHTML = ovGames.length
      ? sportSections(sortGames(ovGames).slice(0, 8))
      : empty(t("На сегодня игр пока нет"), t("Запустите сбор во вкладке «Сбор данных» — или подождите планировщика."), "trophy");
  };

  $("#view").innerHTML = `
    <div class="grid grid-gap">
      <div class="card span-3 stat-card"><span class="stat-icon">${ICON.database}</span><div class="stat"><span class="stat-value">${st.games}</span><span class="stat-label">${countLabel("storedGames", st.games)}</span></div></div>
      <div class="card span-3 stat-card"><span class="stat-icon">${ICON.users}</span><div class="stat"><span class="stat-value">${st.clubs}</span><span class="stat-label">${countLabel("clubs", st.clubs)}</span></div></div>
      <div class="card span-3 stat-card"><span class="stat-icon">${ICON.list}</span><div class="stat"><span class="stat-value">${st.standings_rows}</span><span class="stat-label">${countLabel("standingRows", st.standings_rows)}</span></div></div>
      <div class="card span-3 stat-card"><span class="stat-icon">${ICON.globe}</span><div class="stat"><span class="stat-value">${st.league_count}</span><span class="stat-label">${countLabel("catalogLeagues", st.league_count)}</span></div></div>
    </div>
    <div class="grid">
      <div class="card span-7">
        <h3>${t("Источники")} <span class="setting-note">${st.providers.filter((p) => p.enabled).length} ${t("из")} ${st.providers.length} ${t("включено")}</span></h3>
        ${providerTiles(st.providers)}
      </div>
      <div class="card span-5">
        <h3>${t("Планировщик")}</h3>
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">${t("Состояние")}</span><span class="kv-val">${st.settings.scheduler_enabled ? t("включён") : t("выключен")}</span></div>
          <div class="kv-row"><span class="kv-key">${t("Live-счёт")}</span><span class="kv-val">${fmtDur(st.settings.live_poll_seconds)}</span></div>
          <div class="kv-row"><span class="kv-key">${t("Календарь")}</span><span class="kv-val">${fmtDur(st.settings.scheduled_poll_seconds)}</span></div>
          <div class="kv-row"><span class="kv-key">${t("Итоги")}</span><span class="kv-val">${fmtDur(st.settings.history_poll_seconds)}</span></div>
          <div class="kv-row"><span class="kv-key">${t("Пауза между запросами")}</span><span class="kv-val">${st.settings.provider_call_interval_seconds} ${t("с")}</span></div>
          <div class="kv-row"><span class="kv-key">${t("Блок 403/429")}</span><span class="kv-val">${st.settings.provider_block_seconds / 60} ${t("мин")}</span></div>
          <div class="kv-row"><span class="kv-key">${t("Лимит ответа")}</span><span class="kv-val">${Math.round(st.settings.max_response_bytes / 1_000_000 * 10) / 10} ${t("МБ")}</span></div>
        </div>
      </div>
      <div class="card span-12">
        <h3>${t("Сегодня в игре")} <span id="live-ind"></span></h3>
        <div class="game-list" id="ov-today"></div>
      </div>
    </div>`;

  paintToday();
  // while something is still in play, the preview re-fetches every 60 s
  // (stage 28); with nothing live the ticker never starts and the indicator
  // stays empty.
  if (ovGames.some((g) => g.state === "live")) {
    startLiveTicker(async () => {
      const games = await api(`/games/day?date=${todayISO()}`).catch(() => null);
      if (!games) return;
      ovGames = games;
      paintToday();
    });
    syncLiveIndicator();
  }
}

// ---------------------------------------------------------------- views: collect

async function renderCollect() {
  const st = await api("/admin/status");
  $("#view").innerHTML = `
    <div class="toolbar card card-tight">
      <div class="field"><label>${t("День")}</label>${datePickerHTML("collect-day", state.collectDay ?? todayISO())}</div>
      <label class="checkbox toggle"><input type="checkbox" id="collect-standings" ${state.collectStandings ? "checked" : ""}> <span>${t("обновить таблицы")}</span></label>
      <button class="btn btn-primary" id="collect-btn">${t("Запустить сбор")}</button>
      <span class="pill pill-mute" id="collect-hint">${t("займёт ~")}${Math.round(st.providers.length * (st.settings.provider_call_interval_seconds * 3 + 10))} ${t("с")}</span>
    </div>
    <div class="card card-gap collect-live" id="collect-live" hidden>
      <div class="cp-head">
        <span class="spinner"></span>
        <strong id="cp-title"></strong>
        <span class="pill pill-mute" id="cp-meta"></span>
      </div>
      <div class="cp-bar"><div class="cp-fill" id="cp-fill"></div></div>
      <div class="cp-warns" id="cp-warns"></div>
    </div>
    <div id="collect-result"></div>
    <div class="card card-gap">
      <h3>${t("Состояние источников")} <span class="setting-note" id="provider-note"></span></h3>
      <div id="provider-tiles"></div>
    </div>`;

  mountDatePicker("collect-day", state.collectDay ?? todayISO(), (iso) => { state.collectDay = iso; });
  $("#collect-standings").addEventListener("change", (e) => { state.collectStandings = e.target.checked; });

  // stage 30: one manual pass drives the provider tiles — while it runs the
  // active ones spin; afterwards a fresh last_ok_ms (bumped by the backend
  // only on a clean pass) earns the green check. Stage 33.1: with no manual
  // pass the SSE stream drives them instead — paintTiles() falls back to the
  // closure ``pass``, callers may pass an explicit live/done state.
  let pass = null;
  const paintTiles = (p) => {
    $("#provider-tiles").innerHTML = providerTiles(st.providers, p === undefined ? pass : p);
    const enabled = st.providers.filter((p2) => p2.enabled).length;
    $("#provider-note").textContent = `${enabled} ${t("из")} ${st.providers.length} ${t("включено")}`;
  };
  paintTiles();

  $("#collect-btn").addEventListener("click", async () => {
    const signal = viewRequest.signal;
    const btn = $("#collect-btn");
    const day = Pickers["collect-day"]?.selected ?? todayISO();
    const standings = $("#collect-standings").checked;
    btn.disabled = true;
    btn.classList.add("is-busy");
    btn.textContent = t("Идёт сбор…"); // plain button text: querying a child <span> here threw TypeError and froze the button (stage-18a UI test)
    // stage 30.1: a bare skeleton read as an empty broken panel while the (long)
    // POST runs — show an intentional progress line with the ETA instead
    const eta = Math.round(st.providers.filter((p) => p.enabled).length * (st.settings.provider_call_interval_seconds * 3 + 10));
    $("#collect-result").innerHTML = `
      <div class="card card-gap collect-progress">
        <div class="progress-line"><span class="spinner"></span><span><strong>${t("Идёт сбор данных…")}</strong> ${t("займёт ~")}${eta} ${t("с")}</span></div>
      </div>`;
    pass = { startedAt: Date.now(), running: true };
    paintTiles();
    try {
      // POST — the endpoint is @router.post; a method-less fetch was a GET -> 405
      const r = await fetch(`/admin/collect?day=${encodeURIComponent(day)}&standings=${standings}`, { method: "POST" });
      if (!r.ok) throw new Error(`collect -> ${r.status}`);
      const s = await r.json();
      if (signal.aborted) return;
      const num = (n) => new Intl.NumberFormat(locale()).format(n);
      $("#collect-result").innerHTML = `
        <div class="card card-gap">
          <h3>${t("Результат —")} ${esc(s.day)}</h3>
          <div class="result-grid">
            <div class="stat"><span class="stat-value">${num(s.games_written)}</span><span class="stat-label">${countLabel("savedGames", s.games_written)}</span></div>
            <div class="stat"><span class="stat-value">${num(s.games_supplemented)}</span><span class="stat-label">${t("дополнено")}</span></div>
            <div class="stat"><span class="stat-value">${num(s.standings_written)}</span><span class="stat-label">${countLabel("standingRows", s.standings_written)}</span></div>
            <div class="stat"><span class="stat-value">${num(s.transfers_written ?? 0)}</span><span class="stat-label">${countLabel("transfers", s.transfers_written ?? 0)}</span></div>
            <div class="stat${s.warnings.length ? " is-bad" : ""}"><span class="stat-value">${num(s.warnings.length)}</span><span class="stat-label">${countLabel("warnings", s.warnings.length)}</span></div>
          </div>
          <div class="result-leagues">${t("лиг:")} ${esc(s.leagues.join(", ")) || "—"}</div>
          ${s.warnings.length
            ? `<details class="warn-details"><summary>${fmtCount("warnings", s.warnings.length)}</summary>` +
              s.warnings.map((w) => `<div class="warn-item">${esc(w)}</div>`).join("") + `</details>`
            : ""}
        </div>`;
      toast(`${t("Сбор завершён:")} ${fmtCount("games", s.games_written)}, ${fmtCount("standingRows", s.standings_written)}`);
    } catch (e) {
      if (signal.aborted) return;
      $("#collect-result").innerHTML = empty(t("Сбор не удался"), String(e.message), "search");
      toast(String(e.message), true);
    } finally {
      // refresh tiles with fresh provider state (checkmarks for clean passes)
      try {
        const fresh = await api("/admin/status");
        if (!signal.aborted) st.providers = fresh.providers;
      } catch { /* keep the last known provider state */ }
      if (!signal.aborted) {
        pass.running = false;
        paintTiles();
      }
      btn.disabled = false;
      btn.classList.remove("is-busy");
      btn.textContent = t("Запустить сбор");
    }
  });

  // stage 33: live progress over SSE. The stream carries every pass — the
  // manual one and the scheduler's — so the panel lights up on its own when
  // a background pass runs while this view is open. The POST handler above
  // stays the owner of the result card; the stream only drives this panel.
  const cpState = {
    active: false, passId: null, label: "", day: "",
    total: 0, step: 0, current: null, warns: [], done: new Set(),
  };
  // stage 35: providers run concurrently inside a pass — the meta line says
  // so, because a plain step counter reads like a sequential queue
  const parallelN = st.providers.filter((p) => p.enabled).length;
  const cpRender = () => {
    const el = $("#collect-live");
    if (!el) return; // the view switched away mid-event
    el.hidden = !cpState.active;
    // stage 33.1: the provider tiles follow the same pass — per-source as its
    // events land; back to the static view when no pass owns the stream
    if (!cpState.active) { paintTiles(); return; }
    const who = cpState.label && cpState.label !== "manual" ? " · " + cpState.label : "";
    $("#cp-title").textContent = t("Идёт сбор данных…") + who;
    $("#cp-meta").textContent = `${t("Шаг")} ${cpState.step} ${t("из")} ${cpState.total}` +
      (cpState.current ? " · " + t("Источник:") + " " + cpState.current : "") +
      (parallelN ? ` · ${fmtCount("providers", parallelN)} ${t("параллельно")}` : "");
    const pct = cpState.total ? Math.min(100, Math.round((cpState.step / cpState.total) * 100)) : 0;
    $("#cp-fill").setAttribute("style", `width:${pct}%`);
    $("#cp-warns").innerHTML = cpState.warns
      .map((w) => `<div class="warn-item">${esc(w)}</div>`).join("");
    paintTiles({ live: true, done: cpState.done, current: cpState.current });
  };
  const cpApply = (ev) => {
    switch (ev.type) {
      case "state": // snapshot on (re)connect: repaint from the hub's state
        cpState.active = !!ev.active;
        cpState.passId = ev.pass_id ?? null;
        cpState.label = ev.label ?? "";
        cpState.day = ev.day ?? "";
        cpState.total = ev.total ?? 0;
        cpState.step = ev.step ?? 0;
        cpState.current = ev.current ?? null;
        cpState.warns = [];
        // the hub tracks which sources this pass already finished, so a
        // mid-pass return repaints the tiles correctly without relying on
        // the (bounded) recent-event tail
        cpState.done = new Set(ev.done ?? []);
        break;
      case "begin": // a new pass takes over the display slot
        cpState.active = true;
        cpState.passId = ev.pass_id;
        cpState.label = ev.label;
        cpState.day = ev.day;
        cpState.total = ev.total;
        cpState.step = 0;
        cpState.current = null;
        cpState.warns = [];
        cpState.done = new Set();
        break;
      case "phase":
        if (ev.pass_id === cpState.passId) cpState.current = ev.current;
        break;
      case "source_done":
        if (ev.pass_id === cpState.passId) {
          cpState.step = ev.step ?? cpState.step + 1;
          cpState.done.add(ev.name);
          // ``current`` stays until the next phase, mirroring the hub's
          // snapshot so a reconnect shows the same thing
        }
        break;
      case "warning":
        if (ev.pass_id === cpState.passId) cpState.warns.push(ev.text);
        break;
      case "done":
      case "error":
        if (ev.pass_id !== cpState.passId) break; // a stale overlapping pass
        cpState.active = false;
        if (ev.type === "error") {
          toast(String(ev.error ?? ""), true);
        } else if (cpState.label !== "manual" && ev.summary) {
          // the manual pass toasts from its POST handler; a scheduler pass
          // has no other voice, so the stream toasts for it
          const s = ev.summary;
          toast(`${t("Сбор завершён:")} ${fmtCount("games", s.games_written ?? 0)}, ` +
            `${fmtCount("standingRows", s.standings_written ?? 0)} · ${cpState.label}`);
        }
        break;
    }
    cpRender();
  };
  if (typeof EventSource !== "undefined") {
    collectES = new EventSource("/admin/collect/stream");
    for (const type of ["state", "begin", "phase", "source_done", "warning", "done", "error"]) {
      collectES.addEventListener(type, (e) => {
        let ev;
        try { ev = JSON.parse(e.data); } catch { return; }
        cpApply(ev);
      });
    }
  }
  cpRender();
}

// ---------------------------------------------------------------- views: games (calendar)

const weekDays = () => [t("Пн"), t("Вт"), t("Ср"), t("Чт"), t("Пт"), t("Сб"), t("Вс")];

// Square month grid: 6 weeks × 7 days, Monday-first. Days from neighboring
// months are rendered muted but stay clickable. `selectedISO` marks the
// active day; the popover is shared by every date-picking view (stage 28),
// so neither the month nor the selection may come from global state.
function calHTML(monthISO, selectedISO) {
  const today = todayISO();
  const first = monthISO.slice(0, 8) + "01";
  const lead = (utcDate(first).getUTCDay() + 6) % 7; // Monday-first offset
  const gridStart = shiftISO(first, -lead);

  let cells = "";
  for (let i = 0; i < 42; i++) {
    const iso = shiftISO(gridStart, i);
    const cls = "cal-cell"
      + (iso.slice(0, 7) === monthISO.slice(0, 7) ? "" : " is-out")
      + (iso === selectedISO ? " is-active" : "")
      + (iso === today ? " is-today" : "");
    cells += `<button class="${cls}" data-day="${iso}">${utcDate(iso).getUTCDate()}</button>`;
  }

  return `<div class="cal-head">
    <button class="cal-arrow cal-prev" title="${t("Предыдущий месяц")}" aria-label="${t("Предыдущий месяц")}">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>
    </button>
    <span class="cal-title">${esc(monthName(monthISO))}</span>
    <button class="cal-arrow cal-next" title="${t("Следующий месяц")}" aria-label="${t("Следующий месяц")}">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>
    </button>
  </div>
  <div class="cal-dow">${weekDays().map((d) => `<span>${d}</span>`).join("")}</div>
  <div class="cal-grid">${cells}</div>`;
}

function sportOf(leagueId) {
  const lg = state.leagues?.find((l) => l.id === leagueId);
  return lg?.sport ?? "other";
}

function renderGamesList() {
  const games = state.dayGames.filter(
    (g) =>
      (state.sport === "all" || sportOf(g.league_id) === state.sport) &&
      (state.calLeague === "all" || g.league_id === state.calLeague)
  );

  const liveCount = games.filter((g) => g.state === "live").length;
  $("#day-head").innerHTML = `
    <div class="day-head-main">
      <span class="day-head-date">${esc(fullDate(state.gamesDay))}</span>
      <span class="pill pill-mute">${fmtCount("games", games.length)}${liveCount ? ` · <span class="pill-live-inline">${liveCount} ${t("в эфире")}</span>` : ""}</span>
      <span id="live-ind"></span>
    </div>`;

  // Sport filter chips — only sports present in the loaded day within the
  // selected league (a league belongs to one sport, so the bar collapses to
  // a single chip when a league is picked).
  const inLeague = (g) => state.calLeague === "all" || g.league_id === state.calLeague;
  const sports = [...new Set(state.dayGames.filter(inLeague).map((g) => sportOf(g.league_id)))];
  const chips = ["all", ...sports].map((s) =>
    `<button class="sport-chip${state.sport === s ? " is-active" : ""}" data-sport="${esc(s)}">${s === "all" ? t("Все") : esc(sportLabel(s))}</button>`
  ).join("");
  $("#sport-bar").innerHTML = chips;

  $("#games-result").innerHTML = games.length
    ? sportSections(games)
    : empty(
      t("Нет игр за этот день"),
      t("В базе пусто на эту дату. Попробуйте соседний день в календаре или запустите сбор во вкладке «Сбор данных»."),
      "trophy"
    );

  // day-head was just rebuilt with an empty #live-ind slot — restore the
  // auto-refresh pill (filter clicks re-render without going through reload)
  syncLiveIndicator();
}

// Group games by sport (catalog sport order); each section gets a header and
// a two-column grid of cards.
const SPORT_ORDER = ["hockey", "basketball", "baseball", "soccer", "mma", "tennis", "racing", "cricket", "football", "volleyball", "other"];

function sportSections(games) {
  const groups = {};
  for (const g of games) (groups[sportOf(g.league_id)] ??= []).push(g);
  const sports = Object.keys(groups).sort(
    (a, b) => (SPORT_ORDER.indexOf(a) + 1 || 99) - (SPORT_ORDER.indexOf(b) + 1 || 99)
  );
  return sports.map((sp) => {
    const list = sortGames(groups[sp]);
    const head = `<div class="league-head">
      <span class="league-head-name">${esc(sportLabel(sp))}</span>
      <span class="league-head-count">${list.length}</span>
    </div>`;
    return `<div class="sport-group">${head}<div class="game-grid">${list.map(gameCard).join("")}</div></div>`;
  }).join("");
}

async function renderGames(pick = {}) {
  await ensureLeagues();
  state.gamesDay = pick.day ?? state.gamesDay ?? todayISO();
  state.sport = pick.sport ?? state.sport;
  state.calLeague = pick.league ?? state.calLeague;
  state.dayGames = [];

  const leagueSelect =
    `<option value="all"${state.calLeague === "all" ? " selected" : ""}>${t("Все лиги")}</option>` +
    leagueOptions(state.calLeague === "all" ? null : state.calLeague);

  $("#view").innerHTML = `
    <div class="cal-toolbar">
      <div class="day-stepper">
        <button class="cal-arrow" id="day-prev" title="${esc(t("Предыдущий день"))}" aria-label="${esc(t("Предыдущий день"))}">${ICON.chevL}</button>
        ${datePickerHTML("date", state.gamesDay)}
        <button class="cal-arrow" id="day-next" title="${esc(t("Следующий день"))}" aria-label="${esc(t("Следующий день"))}">${ICON.chevR}</button>
      </div>
      <button class="btn day-today" id="day-today" hidden>${t("Сегодня")}</button>
      <div class="field cal-league"><label>${t("Лига")}</label><select class="select" id="games-league">${leagueSelect}</select></div>
    </div>
    <div class="day-head" id="day-head"></div>
    <div class="toolbar sport-bar" id="sport-bar"></div>
    <div id="games-result">${skeleton(4)}</div>`;

  let loadId = 0;
  const reload = async () => {
    const requestId = ++loadId;
    const signal = viewRequest.signal;
    const games = await api(`/games/day?date=${encodeURIComponent(state.gamesDay)}`).catch(() => null);
    if (signal.aborted || requestId !== loadId) return;
    state.dayGames = games ?? [];
    renderGamesList();
    syncDayTicker();
  };

  // The day list re-fetches silently every 60 s while it shows today with
  // live games (stage 28); the ticker stops itself once the day changes or
  // nothing is in play anymore.
  const syncDayTicker = () => {
    const shouldTick = state.gamesDay === todayISO() && state.dayGames.some((g) => g.state === "live");
    if (!shouldTick) stopLiveTicker();
    else if (!liveTick) startLiveTicker(reload);
    syncLiveIndicator();
  };

  const syncTodayBtn = () => { $("#day-today").hidden = state.gamesDay === todayISO(); };

  mountDatePicker("date", state.gamesDay, (iso) => {
    state.gamesDay = iso;
    syncTodayBtn();
    reload();
  });
  syncTodayBtn();

  // day arrows and «Сегодня» all funnel through the picker's onPick
  $("#day-prev").addEventListener("click", () => shiftPickerDay("date", -1));
  $("#day-next").addEventListener("click", () => shiftPickerDay("date", 1));
  $("#day-today").addEventListener("click", () => setPickerDay("date", todayISO()));

  $("#sport-bar").addEventListener("click", (e) => {
    const chip = e.target.closest(".sport-chip");
    if (!chip) return;
    state.sport = chip.dataset.sport;
    renderGamesList();
  });

  // league dropdown narrows the loaded day to one competition; the sport
  // chips are meaningless then, so reset that filter to "all".
  $("#games-league").addEventListener("change", (e) => {
    state.calLeague = e.target.value;
    state.sport = "all";
    renderGamesList();
  });

  await reload();
}

// ---------------------------------------------------------------- views: tables

async function renderTables(pick = {}) {
  await ensureLeagues();
  const league = pick.league ?? state.tablesLeague ?? "hockey/khl";

  $("#view").innerHTML = `
    <div class="toolbar card card-tight">
      <div class="field"><label>${t("Лига")}</label><select class="select" id="tables-league">${leagueOptions(league)}</select></div>
      <div class="field" id="tables-table-field" hidden><label>${t("Таблица")}</label><select class="select" id="tables-table"></select></div>
      <span class="pill pill-mute" id="tables-season">${t("сезон…")}</span>
    </div>
    <div id="tables-result">${skeleton(6)}</div>`;

  let loadId = 0;
  let tablesCache = [];   // stage 24: all tables of the league, filtered client-side
  let activeTable = "";
  let renderedKey = null; // table-key list the <select> currently shows
  const renderBody = () => {
    const lg = state.leagues.find((l) => l.id === $("#tables-league").value);
    const tables = [...new Set(tablesCache.map((r) => r.table || ""))];
    const sel = $("#tables-table");
    const field = $("#tables-table-field");
    if (tables.length > 1) {
      field.hidden = false;
      const key = tables.join("|");
      if (renderedKey !== key) {
        sel.innerHTML = tables
          .map((tk) => `<option value="${esc(tk)}">${esc(TABLE_LABELS[tk] ? TABLE_LABELS[tk]() : tk)}</option>`)
          .join("");
        renderedKey = key;
      }
      if (!tables.includes(activeTable)) activeTable = tables[0];
      sel.value = activeTable;
    } else {
      field.hidden = true;
    }
    const rows = tables.length > 1 ? tablesCache.filter((r) => (r.table || "") === activeTable) : tablesCache;
    $("#tables-result").innerHTML = rows.length
      ? standingsTable(rows, lg?.sport ?? "")
      : empty(t("Таблица пуста"), `${t("Для «")}${lg?.name ?? ""}${t("» ещё не собрано ни одной строки — запустите сбор с включёнными таблицами.")}`, "trophy");
  };

  const reload = async () => {
    const requestId = ++loadId;
    const signal = viewRequest.signal;
    const lid = $("#tables-league").value;
    state.tablesLeague = lid;
    activeTable = "";
    renderedKey = null;
    const rows = await api(`/leagues/standings?league_id=${encodeURIComponent(lid)}`).catch(() => null);
    if (signal.aborted || requestId !== loadId) return;
    if (rows == null) {
      tablesCache = [];
      $("#tables-result").innerHTML = empty(t("Ошибка загрузки"), t("API не ответил — попробуйте обновить."), "search");
      return;
    }
    tablesCache = rows;
    $("#tables-season").textContent = rows.length ? `${t("сезон")} ${rows[0].season}` : t("нет данных");
    renderBody();
  };

  $("#tables-league").addEventListener("change", reload);
  $("#tables-table").addEventListener("change", () => { activeTable = $("#tables-table").value; renderBody(); });
  await reload();
}

// ---------------------------------------------------------------- views: transfers

// stage 32: football transfers feed (sports.ru). Rows are news-style: the
// provider writes club and player names as-is, and the global stream carries
// no league — league_id stays null for those rows.
const TRANSFER_TYPES = ["TRANSFER", "LOAN", "FREE_TRANSFER", "BACK_FROM_LOAN", "FREE_AGENT", "TRIAL"];
const transferTypeLabel = (type) => {
  const labels = {
    TRANSFER: t("Переход"),
    LOAN: t("Аренда"),
    FREE_TRANSFER: t("Свободный трансфер"),
    BACK_FROM_LOAN: t("Возврат с аренды"),
    FREE_AGENT: t("Свободный агент"),
    TRIAL: t("Просмотр"),
  };
  return labels[type] ?? type;
};

// Pill tone per move kind: a paid move is the accent, free moves read green,
// the loan machinery stays quiet.
const TRANSFER_TONES = { TRANSFER: "accent", FREE_TRANSFER: "ok", FREE_AGENT: "ok", TRIAL: "ok" };
const transferTone = (type) => TRANSFER_TONES[type] ?? "mute";

// 700000/EUR -> "€700 тыс", 25000000/EUR -> "€25 млн". Unknown currencies
// fall back to the ISO code as a prefix.
function fmtTransferValue(amount, currency) {
  if (amount == null) return "";
  const sym = { EUR: "€", USD: "$", GBP: "£" }[currency] ?? (currency ? `${currency} ` : "");
  const n = new Intl.NumberFormat(locale(), { maximumFractionDigits: 1 });
  if (amount >= 1_000_000) return `${sym}${n.format(amount / 1_000_000)} ${t("млн")}`;
  if (amount >= 1_000) return `${sym}${n.format(amount / 1_000)} ${t("тыс")}`;
  return sym + n.format(amount);
}

// Transfers span years, so the year only shows up when it is not the current
// one — otherwise every row would repeat it.
const fmtTransferDay = (ms) => {
  const d = new Date(ms);
  const opts = { day: "2-digit", month: "short" };
  if (d.getFullYear() !== new Date().getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString(locale(), opts);
};

function transferRow(r) {
  const move = r.team_from_name || r.team_to_name
    ? `${r.team_from_name ? `<span>${esc(r.team_from_name)}</span>` : ""}` +
      `${r.team_from_name && r.team_to_name ? `<span class="tr-arrow">→</span>` : ""}` +
      `${r.team_to_name ? `<span>${esc(r.team_to_name)}</span>` : ""}`
    : "—";
  const league = r.league_id
    ? `<span class="pill pill-mute">${esc(state.leagues?.find((l) => l.id === r.league_id)?.name ?? r.league_id)}</span>`
    : "";
  const value = r.value_amount != null
    ? `<span class="tr-value">${esc(fmtTransferValue(r.value_amount, r.value_currency))}</span>`
    : "";
  return `<div class="transfer-row">
    <span class="pill tr-type tt-${transferTone(r.type)}">${esc(transferTypeLabel(r.type))}</span>
    <div class="tr-main">
      <div class="tr-player">${esc(r.player_name || "—")}${r.age ? `<span class="tr-age">${r.age}</span>` : ""}</div>
      <div class="tr-move">${move}</div>
    </div>
    <span class="tr-meta">${esc(fmtTransferDay(r.date_ms))}</span>
    ${league}${value}
  </div>`;
}

async function renderTransfers() {
  await ensureLeagues();
  const leagueSel =
    `<option value="all"${state.transfersLeague === "all" ? " selected" : ""}>${t("Все лиги")}</option>` +
    leagueOptions(state.transfersLeague === "all" ? null : state.transfersLeague);
  const typeSel =
    `<option value="all"${state.transfersType === "all" ? " selected" : ""}>${t("Все типы")}</option>` +
    TRANSFER_TYPES.map((tk) =>
      `<option value="${tk}"${state.transfersType === tk ? " selected" : ""}>${esc(transferTypeLabel(tk))}</option>`
    ).join("");

  $("#view").innerHTML = `
    <div class="toolbar card card-tight">
      <div class="field"><label>${t("Лига")}</label><select class="select" id="transfers-league">${leagueSel}</select></div>
      <div class="field"><label>${t("Тип")}</label><select class="select" id="transfers-type">${typeSel}</select></div>
      <span class="pill pill-mute" id="transfers-count">${t("загрузка…")}</span>
    </div>
    <div id="transfers-result">${skeleton(6)}</div>`;

  let loadId = 0;
  const reload = async () => {
    const requestId = ++loadId;
    const signal = viewRequest.signal;
    const league = $("#transfers-league").value;
    const type = $("#transfers-type").value;
    state.transfersLeague = league;
    state.transfersType = type;
    const qs = ["limit=200"];
    if (league !== "all") qs.push(`league_id=${encodeURIComponent(league)}`);
    if (type !== "all") qs.push(`type=${encodeURIComponent(type)}`);
    const rows = await api(`/transfers?${qs.join("&")}`).catch(() => null);
    if (signal.aborted || requestId !== loadId) return;
    if (rows == null) {
      $("#transfers-count").textContent = t("нет данных");
      $("#transfers-result").innerHTML = empty(t("Ошибка загрузки"), t("API не ответил — попробуйте обновить."), "search");
      return;
    }
    $("#transfers-count").textContent = fmtCount("transfers", rows.length);
    $("#transfers-result").innerHTML = rows.length
      ? `<div class="card card-gap transfers-feed">${rows.map(transferRow).join("")}</div>`
      : empty(t("Трансферов пока нет"), t("Запустите сбор с включёнными трансферами — лента обновится автоматически."), "list");
  };

  $("#transfers-league").addEventListener("change", reload);
  $("#transfers-type").addEventListener("change", reload);
  await reload();
}

// ---------------------------------------------------------------- views: settings

const scopeConfig = () => [
  {
    key: "collect_games",
    title: t("Игры и календарь"),
    desc: t("Матчи всех лиг за день: расписание, live-счёт идущих, итоговые результаты."),
  },
  {
    key: "collect_standings",
    title: t("Турнирные таблицы"),
    desc: t("Таблицы сезонов по всем лигам. Планировщик обновляет их раз в 30 минут вместе с календарём."),
  },
  {
    key: "collect_clubs",
    title: t("Каталог клубов"),
    desc: t("Отдельные карточки клубов с эмблемами — помимо клубов, которые встречаются в матчах и таблицах."),
  },
  {
    key: "collect_transfers",
    title: t("Трансферы"),
    desc: t("Лента трансферов sports.ru: переходы, аренды, свободные агенты. Глобальная лента + лиги каталога."),
  },
  {
    key: "frontend_only",
    title: t("Только по заявкам фронтенда"),
    desc: t("Собирать лишь лиги, зарегистрированные фронтендом (PUT /frontend/subscriptions). Пустой список — не собирать ничего."),
  },
];

// stage 34: runtime cadences for the scheduler passes (minutes in the UI)
const intervalConfig = () => [
  {
    key: "live",
    title: t("Интервал live-счёта"),
    desc: t("Как часто обновлять live-счёт сегодняшних игр."),
  },
  {
    key: "scheduled",
    title: t("Интервал расписания"),
    desc: t("Как часто обновлять календарь (сегодня и завтра) и таблицы."),
  },
  {
    key: "history",
    title: t("Интервал истории"),
    desc: t("Как часто подтягивать итоги вчерашних игр, чистить старое и ремонтировать зависшие live-матчи."),
  },
];

const providerConfig = () => [
  {
    key: "provider_sportsru",
    name: "sportsru",
    title: "Sports.ru",
    desc: t("Календарь и таблицы российских лиг; резервный источник в цепочке сбора."),
  },
  {
    key: "provider_championat",
    name: "championat",
    title: "Championat.com",
    desc: t("Календарь и таблицы российских и зарубежных лиг; при блоке его подхватывает ESPN."),
  },
  {
    key: "provider_matchtv",
    name: "matchtv",
    title: "MatchTV",
    desc: t("ВХЛ, ЖХЛ, Экстракласс — календарь и live-счёт, таблицы не отдаёт."),
  },
  {
    key: "provider_espn",
    name: "espn",
    title: "ESPN",
    desc: t("Зарубежные лиги и автоматический fallback при блоке/выключении основных."),
  },
  {
    key: "provider_premierleague",
    name: "premierleague",
    title: "Premier League (FA Cup)",
    desc: t("Кубок Англии: полная сетка по раундам, счёт и пенальти; при блоке подхватывает ESPN."),
  },
];

function toggleRow(key, title, desc, on, changed) {
  const pill = on
    ? `<span class="pill pill-ok">${t("включён")}</span>`
    : `<span class="pill pill-bad">${t("выключено")}</span>`;
  return `<div class="setting-row">
    <label class="checkbox setting-toggle">
      <input type="checkbox" data-key="${key}" ${on ? "checked" : ""}>
      <span class="setting-title">${esc(title)}</span>
    </label>
    <span class="setting-status">${pill}${changed ? `<span class="tag">${t("изменено")}</span>` : ""}</span>
    <span class="setting-desc">${esc(desc)}</span>
  </div>`;
}

async function renderSettings() {
  const data = await api("/admin/settings");
  const { scope, defaults, providers, retention_days, auto_collect, intervals, env } = data;

  const scopeRows = scopeConfig().map((row) => toggleRow(row.key, row.title, row.desc, scope[row.key], scope[row.key] !== defaults[row.key])).join("");
  const providerRows = providerConfig().map((row) => {
    const on = providers[row.name] ?? true;
    return toggleRow(row.key, row.title, row.desc, on, !on); // off = changed from default
  }).join("");
  // stage 34: the schedule card — auto switch + per-pass cadences in minutes
  const minute = (sec) => Math.max(1, Math.round(sec / 60));
  const envMin = {
    live: minute(env.live_poll_seconds),
    scheduled: minute(env.scheduled_poll_seconds),
    history: minute(env.history_poll_seconds),
  };
  const autoRow = toggleRow(
    "auto_collect", t("Автосбор данных"),
    t("Планировщик выполняет проходы по расписанию; выключение останавливает только автоматический сбор — ручная кнопка «Запустить сбор» работает всегда."),
    auto_collect, !auto_collect,
  );
  const intervalRows = intervalConfig().map((row) => {
    const cur = minute(intervals[row.key] ?? envMin[row.key] * 60);
    return `<div class="setting-row">
      <label class="setting-title" for="interval-${row.key}">${esc(row.title)}</label>
      <input type="number" id="interval-${row.key}" data-interval="${row.key}" min="1" max="1440" step="1" value="${cur}">
      <span class="setting-desc">${esc(row.desc)} ${t("По умолчанию")}: ${fmtDur(envMin[row.key] * 60)}.${cur !== envMin[row.key] ? ` <span class="tag">${t("изменено")}</span>` : ""}</span>
    </div>`;
  }).join("");

  $("#view").innerHTML = `
    <div class="card">
      <h3>${t("Объём сбора")} <span class="setting-note">${t("переключатели работают сразу — планировщик и ручной сбор их учитывают")}</span></h3>
      <div id="scope-rows">${scopeRows}</div>
      <div class="setting-row retention-row">
        <label class="setting-title" for="retention-input">${t("Хранить историю")}</label>
        <input type="number" id="retention-input" data-retention min="1" max="365" step="1" value="${retention_days}">
        <span class="setting-desc">${t("Итоговые матчи младше этого окна (по умолчанию 14 дней) не удаляются; старше — вычищаются планировщиком.")} ${retention_days !== 14 ? `<span class="tag">${t("изменено")}</span>` : ""}</span>
      </div>
    </div>
    <div class="card card-gap">
      <h3>${t("Расписание сбора")} <span class="setting-note">${t("применяется сразу — планировщик перечитывает настройки каждый тик")}</span></h3>
      <div id="auto-rows">${autoRow}</div>
      <div id="interval-rows">${intervalRows}</div>
    </div>
    <div class="card card-gap">
      <h3>${t("Источники")} <span class="setting-note">${t("выключение источника останавливает его сбор; его лиги уходят следующему в цепочке")}</span></h3>
      <div id="provider-rows">${providerRows}</div>
    </div>
    <div class="card card-gap">
      <h3>${t("Темп и вежливость")} <span class="setting-note">${t("задаётся в .env, изменение — только с рестартом")}</span></h3>
      <div class="provider-row"><span class="provider-name">${t("Планировщик")}</span>
        <span class="provider-meta">${env.scheduler_enabled ? t("включён") : t("выключен")} · ${t("автосбор")}: ${auto_collect ? t("включён") : t("выключен")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Интервал вызова провайдера")}</span>
        <span class="provider-meta">${env.provider_call_interval_seconds} ${t("с")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Блок после 403/429")}</span>
        <span class="provider-meta">${env.provider_block_seconds / 60} ${t("мин")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Таймаут HTTP / лимит ответа")}</span>
        <span class="provider-meta">${env.http_timeout_seconds} ${t("с")} / ${Math.round(env.max_response_bytes / 1_000_000 * 10) / 10} ${t("МБ")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Активные провайдеры")}</span>
        <span class="provider-meta">${esc(env.enabled_providers.join(", "))}</span></div>
    </div>
    <div class="card card-gap">
      <h3>${t("Оформление")} <span class="setting-note">${t("хранится в этом браузере")}</span></h3>
      <div class="setting-row">
        <label class="checkbox setting-toggle">
          <input type="checkbox" id="theme-auto-toggle" ${themeAuto ? "checked" : ""}>
          <span class="setting-title">${t("Следовать системной теме")}</span>
        </label>
        <span class="setting-status">
          <span class="pill ${themeAuto ? "pill-ok" : "pill-bad"}">${themeAuto ? t("включён") : t("выключено")}</span>
        </span>
        <span class="setting-desc">${t("автопереключение светлой и тёмной по настройке системы")}</span>
      </div>
    </div>`;

  const saveSetting = async (input, label) => {
    const signal = viewRequest.signal;
    let body;
    if (input.dataset.key) {
      body = { [input.dataset.key]: input.checked };
    } else if (input.dataset.interval) {
      // all three cadences travel together — the inputs are one setting
      body = { intervals: Object.fromEntries(
        [...document.querySelectorAll("input[data-interval]")]
          .map((i) => [i.dataset.interval, Math.max(1, Math.min(1440, Number(i.value) || 1))]),
      ) };
    } else {
      body = { retention_days: Math.max(1, Math.min(365, Number(input.value) || 14)) };
    }
    try {
      const r = await fetch("/admin/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) throw new Error(`settings -> ${r.status}`);
      if (signal.aborted) return;
      const tail = input.dataset.key
        ? (input.checked ? t("включено") : t("выключено"))
        : input.dataset.interval
          ? `${Math.max(1, Math.min(1440, Number(input.value) || 1))} ${t("мин")}`
          : `${t("хранить")} ${fmtCount("days", body.retention_days)}`;
      toast(`${label}: ${tail} ${t("— сохранено")}`);
      // re-render so pills/"изменено" tags stay honest
      await renderSettings();
    } catch (err) {
      if (signal.aborted) return;
      toast(String(err.message), true);
      await renderSettings(); // snap the control back to the server truth
    }
  };

  const wire = (el, labels) => {
    el.addEventListener("change", (e) => {
      const input = e.target.closest("input[data-key], input[data-retention], input[data-interval]");
      if (!input) return;
      const key = input.dataset.key || input.dataset.interval;
      const label = labels.find((l) => l.key === key)?.title ?? t("История");
      saveSetting(input, label);
    });
  };
  wire($("#scope-rows"), scopeConfig());
  wire($("#auto-rows"), [{ key: "auto_collect", title: t("Автосбор данных") }]);
  wire($("#interval-rows"), intervalConfig());
  wire($("#provider-rows"), providerConfig());
  wire($("#retention-input").closest(".setting-row"), [{ key: "retention_days" }]);
  // theme auto-switch is local to the browser — no backend round-trip
  $("#theme-auto-toggle").addEventListener("change", (e) => setThemeAuto(e.target.checked));
}

// ---------------------------------------------------------------- views: api (documentation)

const endpoints = () => [
  {
    method: "GET", path: "/health",
    desc: t("Жив ли сервер и база, какие провайдеры активны."),
    params: [],
    example: { status: "ok", db_ok: true, providers: ["sportsru", "championat"] },
  },
  {
    method: "GET", path: "/leagues",
    desc: t("Каталог лиг: id, название, вид спорта, страны, флаги отображения."),
    params: [],
    example: [{ id: "hockey/khl", name: t("КХЛ"), sport: "hockey", group: "Hockey", countries: ["ru", "by"], on_by_default: true }],
  },
  {
    method: "GET", path: "/leagues/games",
    desc: t("Игры одной лиги за один день. Параметры league_id и date обязательны."),
    params: [
      { name: "league_id", desc: t("id лиги из /leagues, напр. hockey/khl") },
      { name: "date", desc: t("день YYYY-MM-DD (UTC)") },
    ],
    example: [{
      id: "championat:hockey:4242", league_id: "hockey/khl", league_name: t("КХЛ"),
      source: "championat", start_ms: 1765918800000, state: "post",
      home: { name: t("ЦСКА"), score: "5", winner: true }, away: { name: t("Ак Барс"), score: "3" },
      winner: "home",
    }],
  },
  {
    method: "GET", path: "/games/day",
    desc: t("Все игры дня по всем лигам — источник для календаря."),
    params: [{ name: "date", desc: t("день YYYY-MM-DD (UTC)") }],
    example: t("— тот же формат списка игр, что и у /leagues/games, но без фильтра по лиге"),
  },
  {
    method: "GET", path: "/leagues/standings",
    desc: t("Турнирная таблица лиги. Без season — последний собранный сезон."),
    params: [
      { name: "league_id", desc: t("id лиги") },
      { name: "season", desc: t("необязательно, напр. 2026/2027; пусто = последний") },
    ],
    example: [{
      league_id: "hockey/khl", season: "2026/2027", position: 1, club_id: "club-111",
      club_name: t("ЦСКА"), logo_url: "https://…", played: 30, won: 22, drawn: 0, lost: 8,
      points: 62, goals_for: 150, goals_against: 120, conference: t("Западная конференция"),
    }],
  },
  {
    method: "GET", path: "/clubs",
    desc: t("Клубы с эмблемами (имена, сокращения, logo_url). Сортировка по имени."),
    params: [{ name: "limit", desc: t("сколько вернуть, по умолчанию 200, максимум 1000") }],
    example: [{ id: "club-111", name: t("ЦСКА"), short_name: t("ЦСКА"), logo_url: "https://…" }],
  },
  {
    method: "GET", path: "/clubs/{club_id}",
    desc: t("Один клуб по id. 404, если не найден."),
    params: [],
    example: { id: "club-111", name: t("ЦСКА"), short_name: t("ЦСКА"), logo_url: "https://…" },
  },
  {
    method: "GET", path: "/games/{game_id}",
    desc: t("Одна игра по id вида <provider>:<sport>:<id>."),
    params: [],
    example: { id: "championat:hockey:4242", league_id: "hockey/khl", state: "post", home: { name: t("ЦСКА"), score: "5" }, away: { name: t("Ак Барс"), score: "3" } },
  },
  {
    method: "GET", path: "/transfers",
    desc: t("Лента футбольных трансферов sports.ru — новые сверху. Имена клубов и игроков приходят как у источника и не локализируются."),
    params: [
      { name: "league_id", desc: t("id лиги из /leagues; пусто = все лиги") },
      { name: "type", desc: t("тип перехода; пусто = все типы") },
      { name: "limit", desc: t("сколько вернуть, по умолчанию 100, максимум 500") },
    ],
    example: [{
      id: "sportsru:football:222613691", type: "TRANSFER", date_ms: 1766275200000,
      player_name: "David Nunes", age: 22,
      team_from_name: "Granada CF B", team_to_name: "Académico de Viseu",
      value_amount: 700000, value_currency: "EUR", league_id: null,
    }],
  },
  {
    method: "POST", path: "/admin/collect",
    desc: t("Ручной запуск сбора. Провайдеры дёргаются только отсюда и от планировщика и внутри пасса выполняются параллельно; ошибка одного источника — warning, остальные продолжают."),
    params: [
      { name: "day", desc: t("необязательно YYYY-MM-DD; пусто = сегодня") },
      { name: "standings", desc: t("необязательно true/false; пусто = следовать настройке «Турнирные таблицы»") },
    ],
    example: { day: "2026-12-16", leagues: ["hockey/khl", "soccer/rus.1"], games_written: 26, games_supplemented: 0, standings_written: 536, transfers_written: 41, warnings: [] },
  },
  {
    method: "GET", path: "/admin/collect/progress",
    desc: t("Снимок прогресса сбора: идёт ли проход сейчас, шаг/итого и хвост последних событий."),
    params: [],
    example: { type: "state", active: true, pass_id: "ab12cd34ef56", label: "scheduled", day: "2026-12-24", total: 3, step: 1, current: "espn", recent: [] },
  },
  {
    method: "GET", path: "/admin/collect/stream",
    desc: t("SSE-поток прогресса сбора: begin / phase / source_done / warning / done / error в реальном времени, включая пассы планировщика."),
    params: [],
    example: "event: source_done\ndata: {\"pass_id\": \"ab12cd34ef56\", \"name\": \"espn\", \"ms\": 1240, \"warnings\": 0}",
  },
  {
    method: "GET", path: "/admin/status",
    desc: t("Снимок для дашборда: счётчики БД, состояние провайдеров, настройки."),
    params: [],
    example: { status: "ok", db_ok: true, games: 47, clubs: 517, standings_rows: 298, transfers: 2134, providers: ["…"], settings: { live_poll_seconds: 60 } },
  },
  {
    method: "GET", path: "/admin/settings",
    desc: t("Runtime-настройки: объём сбора, автосбор, интервалы проходов, вкл/выкл источников, окно хранения истории + read-only сводка из .env."),
    params: [],
    example: { scope: { collect_games: true, collect_standings: true, collect_clubs: true, collect_transfers: true, frontend_only: false }, providers: { sportsru: true, espn: true }, retention_days: 14, auto_collect: true, intervals: { live: 60, scheduled: 1800, history: 21600 }, defaults: { "…": true }, env: { "…": "…" } },
  },
  {
    method: "PUT", path: "/admin/settings",
    desc: t("Переключить объём сбора, автосбор (auto_collect), интервалы проходов в минутах (intervals), источники (provider_sportsru и т.п.), frontend_only и retention_days. Пустые поля не трогаются."),
    params: [],
    example: { collect_standings: false, provider_matchtv: true, retention_days: 30, auto_collect: true, intervals: { live: 1, scheduled: 30 } },
  },
  {
    method: "GET", path: "/frontend/subscriptions",
    desc: t("Какие лиги зарегистрировал фронтенд и включён ли режим «только по заявкам». Для фронтенда: собираются только эти лиги."),
    params: [],
    example: { league_ids: ["soccer/eng.1", "hockey/khl"], frontend_only: true },
  },
  {
    method: "PUT", path: "/frontend/subscriptions",
    desc: t("Зарегистрировать список нужных фронтенду лиг (полная замена). Неизвестные id — 400."),
    params: [],
    example: { league_ids: ["soccer/eng.1", "hockey/khl"] },
  },
];

function renderApi() {
  const cards = endpoints().map((e) => {
    const params = e.params.length
      ? `<div class="api-params">${e.params.map((p) =>
          `<div class="api-param"><code>${esc(p.name)}</code><span>${esc(p.desc)}</span></div>`
        ).join("")}</div>`
      : "";
    const example = typeof e.example === "string"
      ? `<div class="api-example-note">${esc(e.example)}</div>`
      : `<pre class="code">${esc(JSON.stringify(e.example, null, 2))}</pre>`;
    return `<div class="api-card card">
      <div class="api-head">
        <span class="api-method m-${e.method.toLowerCase()}">${e.method}</span>
        <code class="api-path">${esc(e.path)}</code>
      </div>
      <p class="api-desc">${esc(e.desc)}</p>
      ${params}
      ${example}
    </div>`;
  }).join("");

  $("#view").innerHTML = `
    <div class="card">
      <h3>${t("Как подключить фронтенд")}</h3>
      <div class="api-steps">
        <div class="api-step"><span class="api-step-n">1</span><span>${t("Поднимите бэкенд:")} <code class="inline">uvicorn app.main:app --host 0.0.0.0 --port 8000</code>${t(". База и каталог лиг инициализируются сами.")}</span></div>
        <div class="api-step"><span class="api-step-n">2</span><span>${t("Все ответы — UTF-8 JSON. Авторизации нет,")} <b>${t("CORS открыт")}</b>${t(": любой origin может читать данные (см. настройку middleware в")} <code class="inline">app/main.py</code>).</span></div>
        <div class="api-step"><span class="api-step-n">3</span><span>${t("Фронтенд просто делает GET-запросы. Провайдеры на запросы не дёргаются: бэкенд сам обновляет базу по расписанию (live-счёт — раз в минуту), поэтому эндпоинты быстрые.")}</span></div>
        <div class="api-step"><span class="api-step-n">4</span><span>${t("Язык данных:")} <code class="inline">?lang=ru</code> ${t("— русские названия лиг, клубов и live-статусов. Без параметра или с любым другим значением (")}<code class="inline">en</code>, <code class="inline">de</code>, …${t(") — английский; он по умолчанию. Работает у всех читающих эндпоинтов.")}</span></div>
        <div class="api-step"><span class="api-step-n">5</span><span>${t("Интерактивная схема и «попробовать»:")} <code class="inline">/docs</code> (Swagger UI), <code class="inline">/redoc</code>, <code class="inline">/openapi.json</code>.</span></div>
      </div>
      <pre class="code">${esc(`// ${t("сегодняшние игры для календаря (английские названия по умолчанию)")}
const games = await fetch("http://<host>:8000/games/day?date=" + todayISO()).then(r => r.json());

// ${t("то же самое по-русски")}
const gamesRu = await fetch("http://<host>:8000/games/day?date=" + todayISO() + "&lang=ru").then(r => r.json());

// ${t("турнирная таблица КХЛ (последний сезон)")}
const table = await fetch("http://<host>:8000/leagues/standings?league_id=hockey%2Fkhl").then(r => r.json());`)}</pre>
    </div>
    <div class="card card-gap">
      <h3>${t("Рекомендуемый опрос")}</h3>
      <div class="provider-row"><span class="provider-name">${t("Игры дня (live-счёт)")}</span><span class="provider-meta">GET /games/day ${t("— раз в 1–5 минут")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Календарь на завтра")}</span><span class="provider-meta">GET /games/day?date=${t("завтра — раз в час")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Таблицы")}</span><span class="provider-meta">GET /leagues/standings ${t("— раз за сессию экрана")}</span></div>
      <div class="provider-row"><span class="provider-name">${t("Эмблемы клубов")}</span><span class="provider-meta">GET /clubs ${t("— закэшировать при старте приложения")}</span></div>
    </div>
    <div class="api-list">${cards}</div>`;
}

// ---------------------------------------------------------------- router & boot

const RENDERERS = {
  overview: renderOverview,
  collect: renderCollect,
  games: renderGames,
  tables: renderTables,
  transfers: renderTransfers,
  settings: renderSettings,
  api: renderApi,
};

async function render(view) {
  viewRequest.abort();
  viewRequest = new AbortController();
  // a fresh view owns the screen: stop any live ticker and drop the previous
  // view's date pickers before it re-mounts its own (stage 28)
  stopLiveTicker();
  stopCollectStream();
  for (const id of Object.keys(Pickers)) delete Pickers[id];
  const [title, sub] = viewMeta()[view];
  $("#view-title").textContent = title;
  $("#view-sub").textContent = sub;
  $("#view").innerHTML = skeleton(4);
  try {
    await RENDERERS[view]();
  } catch (e) {
    if (e.name === "AbortError") return;
    $("#view").innerHTML = empty(t("Страница не загрузилась"), String(e.message), "search");
    toast(String(e.message), true);
  }
}

function setView(view) {
  state.view = view;
  for (const btn of $("#nav").querySelectorAll(".nav-btn")) {
    btn.classList.toggle("is-active", btn.dataset.view === view);
  }
  render(view);
}


function syncConnection() {
  const st = state.connection;
  const ok = st?.status === "ok" && st.db_ok;
  $("#foot-dot").className = "foot-dot " + (st === undefined ? "" : ok ? "is-ok" : "is-bad");
  const n = st?.settings.enabled_providers.length ?? 0;
  $("#foot-status").textContent = st === undefined ? t("Проверка связи…")
    : st === null ? t("сервер недоступен")
    : ok ? `${fmtCount("providers", n)}`
    : t("проблемы с базой данных");
  $("#foot-status").title = st?.settings.enabled_providers.join(", ") ?? "";
}

async function refreshConnection() {
  try {
    const r = await fetch("/admin/status");
    if (!r.ok) throw new Error(String(r.status));
    state.connection = await r.json();
  } catch {
    state.connection = null;
  }
  syncConnection();
}

async function boot() {
  $("#nav").addEventListener("click", (e) => {
    const btn = e.target.closest(".nav-btn");
    if (btn) setView(btn.dataset.view);
  });
  $("#refresh-btn").addEventListener("click", () => render(state.view));
  $("#lang-switch").addEventListener("click", (e) => {
    const btn = e.target.closest(".lang-btn");
    if (btn) setLang(btn.dataset.lang);
  });
  syncLangButtons();
  $("#theme-btn").addEventListener("click", () => {
    // explicit click wins over auto-follow: turn auto off, then apply the
    // mode the button was offering (sun in dark, moon in light)
    const next = effectiveTheme() === "light" ? "dark" : "light";
    if (themeAuto) setThemeAuto(false);
    setTheme(next);
  });
  applyTheme();

  refreshConnection();
  setView("overview");
}

boot();