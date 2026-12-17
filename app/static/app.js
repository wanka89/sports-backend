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

// ---------------------------------------------------------------- language (stage 16)

// Language of API data: default "en"; the choice is sticky in localStorage
// and the switcher lives in the topbar. The API rule: only "ru" is Russian,
// anything else is English. Admin endpoints ignore the param — harmless.
const LANG_KEY = "sports-lang";
let lang = localStorage.getItem(LANG_KEY) === "ru" ? "ru" : "en";

function syncLangButtons() {
  for (const btn of document.querySelectorAll("#lang-switch .lang-btn")) {
    btn.classList.toggle("is-active", btn.dataset.lang === lang);
    btn.setAttribute("aria-pressed", String(btn.dataset.lang === lang));
  }
}

function setLang(next) {
  if (next === lang) return;
  lang = next;
  localStorage.setItem(LANG_KEY, lang);
  state.leagues = null; // league names come from /leagues — language-dependent cache
  syncLangButtons();
  render(state.view);   // re-fetch the current view in the new language
}

async function api(path) {
  const sep = path.includes("?") ? "&" : "?";
  const r = await fetch(`${path}${sep}lang=${lang}`);
  if (!r.ok) throw new Error(`${path} -> ${r.status}`);
  return r.json();
}

const fmtTime = (ms) => new Date(ms).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
const fmtDay = (ms) => new Date(ms).toLocaleDateString("ru-RU", { day: "2-digit", month: "short" });

function fmtAgo(ms) {
  if (!ms) return "ни разу";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return `${s} с назад`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} мин назад`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h} ч назад`;
  return `${Math.round(h / 24)} дн назад`;
}

// Russian pluralisation: plural(n, "день", "дня", "дней").
function plural(n, one, few, many) {
  const m10 = n % 10, m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
  return many;
}

// 60 -> "60 с", 1800 -> "30 мин", 21600 -> "6 ч".
const fmtDur = (sec) =>
  sec >= 3600 && sec % 3600 === 0 ? `${sec / 3600} ч`
  : sec >= 60 && sec % 60 === 0 ? `${sec / 60} мин`
  : `${sec} с`;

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

const fullDate = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
const shortDate = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString("ru-RU", { day: "numeric", month: "long" });
const utcDate = (iso) => new Date(iso + "T00:00:00Z");
const monthName = (iso) => {
  const s = utcDate(iso.slice(0, 8) + "01").toLocaleDateString("ru-RU", { month: "long", year: "numeric" });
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
  calMonth: null,       // month shown in the popover calendar (YYYY-MM-01)
  sport: "all",         // sport filter in the calendar
  calLeague: "all",     // league filter in the calendar ("all" = every league)
  dayGames: [],         // last loaded day's games
  tablesLeague: null,   // last selected league in the tables view
};

const VIEW_META = {
  overview: ["Обзор", "Здоровье сервера, источники и сегодняшние игры"],
  collect:  ["Сбор данных", "Запуск коллекции вручную и состояние провайдеров"],
  games:    ["Календарь игр", "Выберите день в календаре — игры сгруппированы по видам спорта, live и ближайшие сверху"],
  tables:   ["Таблицы", "Турнирные таблицы сезонов"],
  settings: ["Настройки", "Что именно собирает бэкенд — и темп опроса источников"],
  api:      ["API", "Как фронтенду подключаться к данным: эндпоинты, примеры, сценарии"],
};

const SPORT_LABELS = {
  soccer: "Футбол", hockey: "Хоккей", basketball: "Баскетбол",
  tennis: "Теннис", mma: "ММА", volleyball: "Волейбол",
  football: "Амер. футбол", baseball: "Бейсбол", racing: "Автоспорт", cricket: "Крикет",
  other: "Разное",
};
const sportLabel = (s) => SPORT_LABELS[s] ?? s;

// Catalog groups (optgroup labels in league pickers) in Russian.
const GROUP_LABELS = {
  Football: "Футбол", Hockey: "Хоккей", Basketball: "Баскетбол", Cricket: "Крикет",
  "US sports": "Спорты США", Motorsport: "Автоспорт", Fighting: "Единоборства", Tennis: "Теннис",
};
const groupLabel = (g) => GROUP_LABELS[g] ?? g;

// ---------------------------------------------------------------- league picker

function leagueOptions(selected) {
  const groups = {};
  for (const lg of state.leagues) {
    (groups[lg.group || "Other"] ??= []).push(lg);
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

// Game card. The league label always travels with the card — lists are grouped
// by sport, not by league.
function gameCard(g) {
  const logo = (s) => s.logo_url ? `<img class="side-logo" src="${esc(s.logo_url)}" alt="" loading="lazy">` : "";
  const side = (s, isWinner) => s
    ? `<div class="side${isWinner ? " is-winner" : ""}">${logo(s)}<span class="side-name">${esc(s.name ?? "—")}</span></div>`
    : "";
  // compact live badge — a wide pill would squeeze the club names, so the
  // period/minute travels below the score as a small wrappable line
  const badge = g.state === "live" ? '<span class="pill pill-live">LIVE</span>' : "";
  const status = g.state === "live" && g.status_text ? `<div class="game-status">${esc(g.status_text)}</div>` : "";
  const score = (g.home?.score != null && g.away?.score != null)
    ? `<div class="score">${esc(g.home.score)} : ${esc(g.away.score)}</div>` : "";
  const showDay = fmtDay(g.start_ms) !== fmtDay(Date.now());
  // starting within the hour: highlight the time so "about to start" games stand out
  const soon = g.state === "pre" && g.start_ms - Date.now() < 3_600_000;
  // league travels with the card as a footer strip — the name column stays wide
  const league = `${esc(g.league_name)} · ${esc(g.source)}`;
  return `<div class="game-card">
    <div class="game-time"><span${soon ? ' class="is-soon"' : ""}>${fmtTime(g.start_ms)}</span>${showDay ? `<span class="day">${esc(fmtDay(g.start_ms))}</span>` : ""}</div>
    <div class="game-sides">${side(g.home, g.winner === "home")}${side(g.away, g.winner === "away")}</div>
    <div class="game-meta">${badge}<div class="game-score">${score}</div>${status}</div>
    <div class="game-league">${league}</div>
  </div>`;
}

// ---------------------------------------------------------------- standings table

function standingsTable(rows, sport) {
  const goalsLabel = sport === "basketball" ? "Очки" : sport === "hockey" ? "Шайбы" : "Голы";
  const hasDraws = sport === "soccer";
  const byConference = rows.some((r) => r.conference);

  let html = '<div class="table-wrap"><div class="table-scroll"><table class="standings"><thead><tr>' +
    "<th>№</th><th>Клуб</th><th>И</th>" + (hasDraws ? "<th>Н</th>" : "") +
    "<th>В</th><th>П</th><th>" + goalsLabel + "</th><th>О</th></tr></thead><tbody>";

  if (byConference) {
    const confs = [...new Set(rows.map((r) => r.conference))];
    for (const conf of confs) {
      const part = rows.filter((r) => r.conference === conf).sort((a, b) => a.position - b.position);
      html += `<tr class="group-row"><td colspan="8">${esc(conf)}</td></tr>`;
      for (const r of part) html += standingsRow(r, hasDraws);
    }
  } else {
    for (const r of rows) html += standingsRow(r, hasDraws);
  }
  return html + "</tbody></table></div></div>";

  function standingsRow(r, hasDraws) {
    const goals = r.goals_for != null && r.goals_against != null ? `${r.goals_for}:${r.goals_against}` : "—";
    const divTag = r.division ? `<span class="tag">${esc(r.division.replace(/^Дивизион\s*/, ""))}${r.division_rank ? ` · ${r.division_rank}` : ""}</span>` : "";
    const logo = r.logo_url ? `<img src="${esc(r.logo_url)}" alt="" loading="lazy">` : "";
    return `<tr>
      <td class="pos">${r.position}</td>
      <td><div class="club-cell">${logo}<span class="name">${esc(r.club_name)}</span>${divTag}</div></td>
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
    const pill = p.blocked ? '<span class="pill pill-bad">блок</span>'
      : p.enabled ? (p.last_ok_ms ? '<span class="pill pill-ok">онлайн</span>' : '<span class="pill pill-mute">ещё не запускался</span>')
      : '<span class="pill pill-mute">выключен</span>';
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

// ---------------------------------------------------------------- views: overview

async function renderOverview() {
  await ensureLeagues();
  const st = await api("/admin/status");
  state.status = st;

  const todayGames = await api(`/games/day?date=${todayISO()}`).catch(() => []);

  const preview = todayGames.length
    ? sportSections(sortGames(todayGames).slice(0, 8))
    : empty("На сегодня игр пока нет", "Запустите сбор во вкладке «Сбор данных» — или подождите планировщика.", "trophy");

  $("#view").innerHTML = `
    <div class="grid grid-gap">
      <div class="card span-3"><div class="stat"><span class="stat-value">${st.games}</span><span class="stat-label">матчей в базе</span></div></div>
      <div class="card span-3"><div class="stat"><span class="stat-value">${st.clubs}</span><span class="stat-label">клубов</span></div></div>
      <div class="card span-3"><div class="stat"><span class="stat-value">${st.standings_rows}</span><span class="stat-label">строк таблиц</span></div></div>
      <div class="card span-3"><div class="stat"><span class="stat-value">${st.league_count}</span><span class="stat-label">лиг в каталоге</span></div></div>
    </div>
    <div class="grid">
      <div class="card span-7">
        <h3>Источники</h3>
        ${providerRows(st.providers)}
        <div class="provider-row">
          <span class="provider-name">Итого</span>
          <span class="provider-meta">${st.providers.filter((p) => p.enabled).length} из ${st.providers.length} включено</span>
        </div>
      </div>
      <div class="card span-5">
        <h3>Планировщик</h3>
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">Состояние</span><span class="kv-val">${st.settings.scheduler_enabled ? "включён" : "выключен"}</span></div>
          <div class="kv-row"><span class="kv-key">Live-счёт</span><span class="kv-val">${fmtDur(st.settings.live_poll_seconds)}</span></div>
          <div class="kv-row"><span class="kv-key">Календарь</span><span class="kv-val">${fmtDur(st.settings.scheduled_poll_seconds)}</span></div>
          <div class="kv-row"><span class="kv-key">Итоги</span><span class="kv-val">${fmtDur(st.settings.history_poll_seconds)}</span></div>
          <div class="kv-row"><span class="kv-key">Пауза между запросами</span><span class="kv-val">${st.settings.provider_call_interval_seconds} с</span></div>
          <div class="kv-row"><span class="kv-key">Блок 403/429</span><span class="kv-val">${st.settings.provider_block_seconds / 60} мин</span></div>
          <div class="kv-row"><span class="kv-key">Лимит ответа</span><span class="kv-val">${Math.round(st.settings.max_response_bytes / 1_000_000 * 10) / 10} МБ</span></div>
        </div>
      </div>
      <div class="card span-12">
        <h3>Сегодня в игре</h3>
        <div class="game-list">${preview}</div>
      </div>
    </div>`;
}

// ---------------------------------------------------------------- views: collect

async function renderCollect() {
  const st = await api("/admin/status");
  $("#view").innerHTML = `
    <div class="toolbar card card-tight">
      <div class="field"><label>День</label><input class="input" id="collect-day" type="date" value="${todayISO()}"></div>
      <label class="checkbox"><input type="checkbox" id="collect-standings" checked> обновить таблицы</label>
      <button class="btn btn-primary" id="collect-btn">Запустить сбор</button>
      <span class="pill pill-mute" id="collect-hint">займёт ~${Math.round(st.providers.length * (st.settings.provider_call_interval_seconds * 3 + 10))} с</span>
    </div>
    <div id="collect-result"></div>
    <div class="card card-gap">
      <h3>Состояние источников</h3>
      ${providerRows(st.providers)}
    </div>`;

  $("#collect-btn").addEventListener("click", async () => {
    const btn = $("#collect-btn");
    const day = $("#collect-day").value || todayISO();
    const standings = $("#collect-standings").checked;
    btn.disabled = true;
    btn.textContent = "Идёт сбор…"; // plain button text: querying a child <span> here threw TypeError and froze the button (stage-18a UI test)
    $("#collect-result").innerHTML = skeleton(3);
    try {
      // POST — the endpoint is @router.post; a method-less fetch was a GET -> 405
      const r = await fetch(`/admin/collect?day=${encodeURIComponent(day)}&standings=${standings}`, { method: "POST" });
      if (!r.ok) throw new Error(`collect -> ${r.status}`);
      const s = await r.json();
      $("#collect-result").innerHTML = `
        <div class="card card-gap">
          <h3>Результат — ${esc(s.day)}</h3>
          <div class="provider-row">
            <span class="provider-name">${s.games_written} игр записано</span>
            <span class="provider-meta">лиг: ${esc(s.leagues.join(", ")) || "—"}</span>
          </div>
          <div class="provider-row">
            <span class="provider-name">${s.standings_written} строк таблиц</span>
            <span class="provider-meta">${s.warnings.length ? `<span class="err">${s.warnings.length} предупреждений</span>` : "без ошибок"}</span>
          </div>
          ${s.warnings.length ? s.warnings.map((w) => `<div class="provider-row"><span class="provider-name">warning</span><span class="provider-meta"><span class="err">${esc(w)}</span></span></div>`).join("") : ""}
        </div>`;
      toast(`Сбор завершён: ${s.games_written} игр, ${s.standings_written} строк таблиц`);
    } catch (e) {
      $("#collect-result").innerHTML = empty("Сбор не удался", String(e.message), "search");
      toast(String(e.message), true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Запустить сбор";
    }
  });
}

// ---------------------------------------------------------------- views: games (calendar)

const DOW_HEAD = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];

// Square month grid: 6 weeks × 7 days, Monday-first. Days from neighboring
// months are rendered muted but stay clickable.
function calHTML(monthISO) {
  const today = todayISO();
  const first = monthISO.slice(0, 8) + "01";
  const lead = (utcDate(first).getUTCDay() + 6) % 7; // Monday-first offset
  const gridStart = shiftISO(first, -lead);

  let cells = "";
  for (let i = 0; i < 42; i++) {
    const iso = shiftISO(gridStart, i);
    const cls = "cal-cell"
      + (iso.slice(0, 7) === monthISO.slice(0, 7) ? "" : " is-out")
      + (iso === state.gamesDay ? " is-active" : "")
      + (iso === today ? " is-today" : "");
    cells += `<button class="${cls}" data-day="${iso}">${utcDate(iso).getUTCDate()}</button>`;
  }

  return `<div class="cal-head">
    <button class="cal-arrow" id="cal-prev" title="Предыдущий месяц" aria-label="Предыдущий месяц">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>
    </button>
    <span class="cal-title">${esc(monthName(monthISO))}</span>
    <button class="cal-arrow" id="cal-next" title="Следующий месяц" aria-label="Следующий месяц">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>
    </button>
  </div>
  <div class="cal-dow">${DOW_HEAD.map((d) => `<span>${d}</span>`).join("")}</div>
  <div class="cal-grid">${cells}</div>`;
}

function renderCal() {
  $("#cal-pop").innerHTML = calHTML(state.calMonth);
}

function openCal() {
  $("#cal-pop").hidden = false;
  $("#date-btn").setAttribute("aria-expanded", "true");
}

function closeCal() {
  $("#cal-pop").hidden = true;
  $("#date-btn").setAttribute("aria-expanded", "false");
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
      <span class="pill pill-mute">${games.length} игр${liveCount ? ` · <span class="pill-live-inline">${liveCount} live</span>` : ""}</span>
    </div>`;

  // Sport filter chips — only sports present in the loaded day within the
  // selected league (a league belongs to one sport, so the bar collapses to
  // a single chip when a league is picked).
  const inLeague = (g) => state.calLeague === "all" || g.league_id === state.calLeague;
  const sports = [...new Set(state.dayGames.filter(inLeague).map((g) => sportOf(g.league_id)))];
  const chips = ["all", ...sports].map((s) =>
    `<button class="sport-chip${state.sport === s ? " is-active" : ""}" data-sport="${esc(s)}">${s === "all" ? "Все" : esc(sportLabel(s))}</button>`
  ).join("");
  $("#sport-bar").innerHTML = chips;

  $("#games-result").innerHTML = games.length
    ? sportSections(games)
    : empty(
      "Нет игр за этот день",
      "В базе пусто на эту дату. Попробуйте соседний день в календаре или запустите сбор во вкладке «Сбор данных».",
      "trophy"
    );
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
  state.calMonth = monthOf(state.gamesDay);
  state.sport = pick.sport ?? "all";
  state.calLeague = pick.league ?? state.calLeague;
  state.dayGames = [];

  const leagueSelect =
    `<option value="all"${state.calLeague === "all" ? " selected" : ""}>Все лиги</option>` +
    leagueOptions(state.calLeague === "all" ? null : state.calLeague);

  $("#view").innerHTML = `
    <div class="cal-toolbar">
      <div class="date-picker">
        <button class="date-btn" id="date-btn" aria-expanded="false">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18"/><path d="M8 4v-2"/><path d="M16 4v-2"/></svg>
          <span id="date-label">${esc(fullDate(state.gamesDay))}</span>
          <svg class="caret" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>
        </button>
        <div class="cal-pop" id="cal-pop" hidden>${calHTML(state.calMonth)}</div>
      </div>
      <div class="field cal-league"><label>Лига</label><select class="select" id="games-league">${leagueSelect}</select></div>
    </div>
    <div class="day-head" id="day-head"></div>
    <div class="toolbar sport-bar" id="sport-bar"></div>
    <div id="games-result">${skeleton(4)}</div>`;

  const reload = async () => {
    const games = await api(`/games/day?date=${encodeURIComponent(state.gamesDay)}`).catch(() => null);
    state.dayGames = games ?? [];
    renderGamesList();
  };

  // open / close the month popover
  $("#date-btn").addEventListener("click", () => {
    $("#cal-pop").hidden ? openCal() : closeCal();
  });

  // month navigation + day pick inside the popover
  $("#cal-pop").addEventListener("click", (e) => {
    const arrow = e.target.closest(".cal-arrow");
    if (arrow) {
      state.calMonth = shiftMonth(state.calMonth, arrow.id === "cal-prev" ? -1 : 1);
      renderCal();
      return;
    }
    const cell = e.target.closest(".cal-cell");
    if (!cell) return;
    state.gamesDay = cell.dataset.day;
    state.calMonth = monthOf(state.gamesDay);
    $("#date-label").textContent = fullDate(state.gamesDay);
    renderCal();
    closeCal();
    reload();
  });

  // click outside the popover or Escape closes it
  document.addEventListener("click", (e) => {
    const pop = $("#cal-pop");
    if (!pop || pop.hidden) return;
    if (!e.target.closest(".date-picker")) closeCal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("#cal-pop") && !$("#cal-pop").hidden) closeCal();
  });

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
      <div class="field"><label>Лига</label><select class="select" id="tables-league">${leagueOptions(league)}</select></div>
      <span class="pill pill-mute" id="tables-season">сезон…</span>
    </div>
    <div id="tables-result">${skeleton(6)}</div>`;

  const reload = async () => {
    const lid = $("#tables-league").value;
    state.tablesLeague = lid;
    const lg = state.leagues.find((l) => l.id === lid);
    const rows = await api(`/leagues/standings?league_id=${encodeURIComponent(lid)}`).catch(() => null);
    if (rows == null) {
      $("#tables-result").innerHTML = empty("Ошибка загрузки", "API не ответил — попробуйте обновить.", "search");
      return;
    }
    $("#tables-season").textContent = rows.length ? `сезон ${rows[0].season}` : "нет данных";
    $("#tables-result").innerHTML = rows.length
      ? standingsTable(rows, lg?.sport ?? "")
      : empty("Таблица пуста", `Для «${lg?.name ?? lid}» ещё не собрано ни одной строки — запустите сбор с включёнными таблицами.`, "trophy");
  };

  $("#tables-league").addEventListener("change", reload);
  await reload();
}

// ---------------------------------------------------------------- views: settings

const SCOPE_ROWS = [
  {
    key: "collect_games",
    title: "Игры и календарь",
    desc: "Матчи всех лиг за день: расписание, live-счёт идущих, итоговые результаты.",
  },
  {
    key: "collect_standings",
    title: "Турнирные таблицы",
    desc: "Таблицы сезонов по всем лигам. Планировщик обновляет их раз в 30 минут вместе с календарём.",
  },
  {
    key: "collect_clubs",
    title: "Каталог клубов",
    desc: "Отдельные карточки клубов с эмблемами — помимо клубов, которые встречаются в матчах и таблицах.",
  },
  {
    key: "frontend_only",
    title: "Только по заявкам фронтенда",
    desc: "Собирать лишь лиги, зарегистрированные фронтендом (PUT /frontend/subscriptions). Пустой список — не собирать ничего.",
  },
];

const PROVIDER_ROWS = [
  {
    key: "provider_sportsru",
    name: "sportsru",
    title: "Sports.ru",
    desc: "Календарь и таблицы: РПЛ, КХЛ, F1, UFC, теннис — основной русский источник.",
  },
  {
    key: "provider_championat",
    name: "championat",
    title: "Championat.com",
    desc: "Российские лиги (футбол, хоккей, биатлон); при блоке его подхватывает ESPN.",
  },
  {
    key: "provider_matchtv",
    name: "matchtv",
    title: "MatchTV",
    desc: "ВХЛ, ЖХЛ, Экстракласс — календарь и live-счёт, таблицы не отдаёт.",
  },
  {
    key: "provider_espn",
    name: "espn",
    title: "ESPN",
    desc: "Зарубежные лиги и автоматический fallback при блоке/выключении основных.",
  },
  {
    key: "provider_premierleague",
    name: "premierleague",
    title: "Premier League (FA Cup)",
    desc: "Кубок Англии: полная сетка по раундам, счёт и пенальти; при блоке подхватывает ESPN.",
  },
];

function toggleRow(key, title, desc, on, changed) {
  const pill = on
    ? '<span class="pill pill-ok">включён</span>'
    : '<span class="pill pill-bad">выключено</span>';
  return `<div class="setting-row">
    <label class="checkbox setting-toggle">
      <input type="checkbox" data-key="${key}" ${on ? "checked" : ""}>
      <span class="setting-title">${esc(title)}</span>
    </label>
    <span class="setting-status">${pill}${changed ? '<span class="tag">изменено</span>' : ""}</span>
    <span class="setting-desc">${esc(desc)}</span>
  </div>`;
}

async function renderSettings() {
  const data = await api("/admin/settings");
  const { scope, defaults, providers, retention_days, env } = data;

  const scopeRows = SCOPE_ROWS.map((row) => toggleRow(row.key, row.title, row.desc, scope[row.key], scope[row.key] !== defaults[row.key])).join("");
  const providerRows = PROVIDER_ROWS.map((row) => {
    const on = providers[row.name] ?? true;
    return toggleRow(row.key, row.title, row.desc, on, !on); // off = changed from default
  }).join("");

  $("#view").innerHTML = `
    <div class="card">
      <h3>Объём сбора <span class="setting-note">переключатели работают сразу — планировщик и ручной сбор их учитывают</span></h3>
      <div id="scope-rows">${scopeRows}</div>
      <div class="setting-row retention-row">
        <label class="setting-title" for="retention-input">Хранить историю</label>
        <input type="number" id="retention-input" data-retention min="1" max="365" step="1" value="${retention_days}">
        <span class="setting-desc">Итоговые матчи младше этого окна (по умолчанию 14 дней) не удаляются; старше — вычищаются планировщиком. ${retention_days !== 14 ? '<span class="tag">изменено</span>' : ""}</span>
      </div>
    </div>
    <div class="card card-gap">
      <h3>Источники <span class="setting-note">выключение источника останавливает его сбор; его лиги уходят следующему в цепочке</span></h3>
      <div id="provider-rows">${providerRows}</div>
    </div>
    <div class="card card-gap">
      <h3>Темп и вежливость <span class="setting-note">задаётся в .env, изменение — только с рестартом</span></h3>
      <div class="provider-row"><span class="provider-name">Планировщик</span>
        <span class="provider-meta">${env.scheduler_enabled ? "включён" : "выключен"}</span></div>
      <div class="provider-row"><span class="provider-name">Cadence</span>
        <span class="provider-meta">live ${env.live_poll_seconds} c · scheduled ${env.scheduled_poll_seconds} c · history ${env.history_poll_seconds} c</span></div>
      <div class="provider-row"><span class="provider-name">Интервал вызова провайдера</span>
        <span class="provider-meta">${env.provider_call_interval_seconds} с</span></div>
      <div class="provider-row"><span class="provider-name">Блок после 403/429</span>
        <span class="provider-meta">${env.provider_block_seconds / 60} мин</span></div>
      <div class="provider-row"><span class="provider-name">Таймаут HTTP / лимит ответа</span>
        <span class="provider-meta">${env.http_timeout_seconds} с / ${Math.round(env.max_response_bytes / 1_000_000 * 10) / 10} МБ</span></div>
      <div class="provider-row"><span class="provider-name">Активные провайдеры</span>
        <span class="provider-meta">${esc(env.enabled_providers.join(", "))}</span></div>
    </div>`;

  const saveSetting = async (input, label) => {
    const body = input.dataset.key
      ? { [input.dataset.key]: input.checked }
      : { retention_days: Math.max(1, Math.min(365, Number(input.value) || 14)) };
    try {
      const r = await fetch("/admin/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) throw new Error(`settings -> ${r.status}`);
      const tail = input.dataset.key ? (input.checked ? "включено" : "выключено") : `хранить ${body.retention_days} дн.`;
      toast(`${label}: ${tail} — сохранено`);
      // re-render so pills/"изменено" tags stay honest
      await renderSettings();
    } catch (err) {
      toast(String(err.message), true);
      await renderSettings(); // snap the control back to the server truth
    }
  };

  const wire = (el, labels) => {
    el.addEventListener("change", (e) => {
      const input = e.target.closest("input[data-key], input[data-retention]");
      if (!input) return;
      const label = labels.find((l) => l.key === input.dataset.key)?.title ?? "История";
      saveSetting(input, label);
    });
  };
  wire($("#scope-rows"), SCOPE_ROWS);
  wire($("#provider-rows"), PROVIDER_ROWS);
  wire($("#retention-input").closest(".setting-row"), [{ key: "retention_days" }]);
}

// ---------------------------------------------------------------- views: api (documentation)

const ENDPOINTS = [
  {
    method: "GET", path: "/health",
    desc: "Жив ли сервер и база, какие провайдеры активны.",
    params: [],
    example: { status: "ok", db_ok: true, providers: ["sportsru", "championat"] },
  },
  {
    method: "GET", path: "/leagues",
    desc: "Каталог лиг: id, название, вид спорта, страны, флаги отображения.",
    params: [],
    example: [{ id: "hockey/khl", name: "КХЛ", sport: "hockey", group: "Hockey", countries: ["ru", "by"], on_by_default: true }],
  },
  {
    method: "GET", path: "/leagues/games",
    desc: "Игры одной лиги за один день. Обе даты обязательны.",
    params: [
      { name: "league_id", desc: "id лиги из /leagues, напр. hockey/khl" },
      { name: "date", desc: "день YYYY-MM-DD (UTC)" },
    ],
    example: [{
      id: "championat:hockey:4242", league_id: "hockey/khl", league_name: "КХЛ",
      source: "championat", start_ms: 1765918800000, state: "post",
      home: { name: "ЦСКА", score: "5", winner: true }, away: { name: "Ак Барс", score: "3" },
      winner: "home",
    }],
  },
  {
    method: "GET", path: "/games/day",
    desc: "Все игры дня по всем лигам — источник для календаря.",
    params: [{ name: "date", desc: "день YYYY-MM-DD (UTC)" }],
    example: "— тот же формат списка игр, что и у /leagues/games, но без фильтра по лиге",
  },
  {
    method: "GET", path: "/leagues/standings",
    desc: "Турнирная таблица лиги. Без season — последний собранный сезон.",
    params: [
      { name: "league_id", desc: "id лиги" },
      { name: "season", desc: "необязательно, напр. 2026/2027; пусто = последний" },
    ],
    example: [{
      league_id: "hockey/khl", season: "2026/2027", position: 1, club_id: "club-111",
      club_name: "ЦСКА", logo_url: "https://…", played: 30, won: 22, drawn: 0, lost: 8,
      points: 62, goals_for: 150, goals_against: 120, conference: "Западная конференция",
    }],
  },
  {
    method: "GET", path: "/clubs",
    desc: "Клубы с эмблемами (имена, сокращения, logo_url). Сортировка по имени.",
    params: [{ name: "limit", desc: "сколько вернуть, по умолчанию 200, максимум 1000" }],
    example: [{ id: "club-111", name: "ЦСКА", short_name: "ЦСКА", logo_url: "https://…" }],
  },
  {
    method: "GET", path: "/clubs/{club_id}",
    desc: "Один клуб по id. 404, если не найден.",
    params: [],
    example: { id: "club-111", name: "ЦСКА", short_name: "ЦСКА", logo_url: "https://…" },
  },
  {
    method: "GET", path: "/games/{game_id}",
    desc: "Одна игра по id вида <provider>:<sport>:<id>.",
    params: [],
    example: { id: "championat:hockey:4242", league_id: "hockey/khl", state: "post", home: { name: "ЦСКА", score: "5" }, away: { name: "Ак Барс", score: "3" } },
  },
  {
    method: "POST", path: "/admin/collect",
    desc: "Ручной запуск сбора. Провайдеры дёргаются только отсюда и от планировщика.",
    params: [
      { name: "day", desc: "необязательно YYYY-MM-DD; пусто = сегодня" },
      { name: "standings", desc: "необязательно true/false; пусто = следовать настройке «Турнирные таблицы»" },
    ],
    example: { day: "2026-12-16", leagues: ["hockey/khl", "soccer/rus.1"], games_written: 26, standings_written: 536, warnings: [] },
  },
  {
    method: "GET", path: "/admin/status",
    desc: "Снимок для дашборда: счётчики БД, состояние провайдеров, настройки.",
    params: [],
    example: { status: "ok", db_ok: true, games: 47, clubs: 517, standings_rows: 298, providers: ["…"], settings: { live_poll_seconds: 60 } },
  },
  {
    method: "GET", path: "/admin/settings",
    desc: "Runtime-настройки: объём сбора, вкл/выкл источников, окно хранения истории + read-only сводка из .env.",
    params: [],
    example: { scope: { collect_games: true, collect_standings: true, collect_clubs: true, frontend_only: false }, providers: { sportsru: true, espn: true }, retention_days: 14, defaults: { "…": true }, env: { "…": "…" } },
  },
  {
    method: "PUT", path: "/admin/settings",
    desc: "Переключить объём сбора, источники (provider_sportsru и т.п.), frontend_only и retention_days. Пустые поля не трогаются.",
    params: [],
    example: { collect_standings: false, provider_matchtv: true, retention_days: 30 },
  },
  {
    method: "GET", path: "/frontend/subscriptions",
    desc: "Какие лиги зарегистрировал фронтенд и включён ли режим «только по заявкам». Для фронтенда: собираются только эти лиги.",
    params: [],
    example: { league_ids: ["soccer/eng.1", "hockey/khl"], frontend_only: true },
  },
  {
    method: "PUT", path: "/frontend/subscriptions",
    desc: "Зарегистрировать список нужных фронтенду лиг (полная замена). Неизвестные id — 400.",
    params: [],
    example: { league_ids: ["soccer/eng.1", "hockey/khl"] },
  },
];

function renderApi() {
  const cards = ENDPOINTS.map((e) => {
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
      <h3>Как подключить фронтенд</h3>
      <div class="api-steps">
        <div class="api-step"><span class="api-step-n">1</span><span>Поднимите бэкенд: <code class="inline">uvicorn app.main:app --host 0.0.0.0 --port 8000</code>. База и каталог лиг инициализируются сами.</span></div>
        <div class="api-step"><span class="api-step-n">2</span><span>Все ответы — UTF-8 JSON. Авторизации нет, <b>CORS открыт</b>: любой origin может читать данные (см. настройку middleware в <code class="inline">app/main.py</code>).</span></div>
        <div class="api-step"><span class="api-step-n">3</span><span>Фронтенд просто делает GET-запросы. Провайдеры на запросы не дёргаются: бэкенд сам обновляет базу по расписанию (live-счёт — раз в минуту), поэтому эндпоинты быстрые.</span></div>
        <div class="api-step"><span class="api-step-n">4</span><span>Язык данных: <code class="inline">?lang=ru</code> — русские названия лиг, клубов и live-статусов. Без параметра или с любым другим значением (<code class="inline">en</code>, <code class="inline">de</code>, …) — английский; он по умолчанию. Работает у всех читающих эндпоинтов.</span></div>
        <div class="api-step"><span class="api-step-n">5</span><span>Интерактивная схема и «попробовать»: <code class="inline">/docs</code> (Swagger UI), <code class="inline">/redoc</code>, <code class="inline">/openapi.json</code>.</span></div>
      </div>
      <pre class="code">${esc(`// сегодняшние игры для календаря (английские названия по умолчанию)
const games = await fetch("http://<host>:8000/games/day?date=" + todayISO()).then(r => r.json());

// то же самое по-русски
const gamesRu = await fetch("http://<host>:8000/games/day?date=" + todayISO() + "&lang=ru").then(r => r.json());

// турнирная таблица КХЛ (последний сезон)
const table = await fetch("http://<host>:8000/leagues/standings?league_id=hockey%2Fkhl").then(r => r.json());`)}</pre>
    </div>
    <div class="card card-gap">
      <h3>Рекомендуемый опрос</h3>
      <div class="provider-row"><span class="provider-name">Игры дня (live-счёт)</span><span class="provider-meta">GET /games/day — раз в 1–5 минут</span></div>
      <div class="provider-row"><span class="provider-name">Календарь на завтра</span><span class="provider-meta">GET /games/day?date=завтра — раз в час</span></div>
      <div class="provider-row"><span class="provider-name">Таблицы</span><span class="provider-meta">GET /leagues/standings — раз за сессию экрана</span></div>
      <div class="provider-row"><span class="provider-name">Эмблемы клубов</span><span class="provider-meta">GET /clubs — закэшировать при старте приложения</span></div>
    </div>
    <div class="api-list">${cards}</div>`;
}

// ---------------------------------------------------------------- router & boot

const RENDERERS = {
  overview: renderOverview,
  collect: renderCollect,
  games: renderGames,
  tables: renderTables,
  settings: renderSettings,
  api: renderApi,
};

async function render(view) {
  const [title, sub] = VIEW_META[view];
  $("#view-title").textContent = title;
  $("#view-sub").textContent = sub;
  $("#view").innerHTML = skeleton(4);
  try {
    await RENDERERS[view]();
  } catch (e) {
    $("#view").innerHTML = empty("Страница не загрузилась", String(e.message), "search");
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

  try {
    const st = await api("/admin/status");
    const ok = st.status === "ok" && st.db_ok;
    $("#foot-dot").className = "foot-dot " + (ok ? "is-ok" : "is-bad");
    const n = st.settings.enabled_providers.length;
    // compact count — the full list lives in the tooltip
    $("#foot-status").textContent = ok
      ? `${n} ${plural(n, "источник", "источника", "источников")}`
      : "проблемы с базой данных";
    $("#foot-status").title = st.settings.enabled_providers.join(", ");
  } catch {
    $("#foot-dot").className = "foot-dot is-bad";
    $("#foot-status").textContent = "сервер недоступен";
  }
  setView("overview");
}

boot();