"""Run the vanilla UI in Node's VM; no browser or npm dependencies required."""
from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

SCRIPT = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const app = fs.readFileSync("app/static/app.js", "utf8").replace(/\nboot\(\);\s*$/, "");
const messages = fs.readFileSync("app/static/i18n.js", "utf8");
const nodes = new Map();
const requests = [];
const store = new Map();
function element(selector) {
  if (!nodes.has(selector)) nodes.set(selector, {
    innerHTML: "", textContent: "", value: "hockey/khl", dataset: {}, hidden: false,
    classList: { toggle() {}, add() {}, remove() {} }, setAttribute(key, value) { this[key] = value; },
    addEventListener(event, callback) { this[event] = callback; },
    closest() { return this; },
    querySelector(child) { return element(selector + " " + child); },
    querySelectorAll() { return []; }
  });
  return nodes.get(selector);
}
const document = {
  documentElement: { attrs: {}, setAttribute(name, value) { this.attrs[name] = value; } },
  querySelector: element, querySelectorAll() { return []; },
  addEventListener() {}
};
const env = {
  enabled_providers: ["espn"], scheduler_enabled: true,
  live_poll_seconds: 60, scheduled_poll_seconds: 1800, history_poll_seconds: 21600,
  provider_call_interval_seconds: 5, provider_block_seconds: 3600,
  max_response_bytes: 4000000, http_timeout_seconds: 20
};
const scope = {collect_games:true, collect_standings:true, collect_clubs:true, collect_transfers:true, frontend_only:false};
// stage 33: EventSource mock — records instances so the test can fire
// fake progress events at the collect view's live panel
const esInstances = [];
class EventSource {
  constructor(url) { this.url = url; this.listeners = {}; esInstances.push(this); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  close() { this.closed = true; }
  fire(type, data) { for (const fn of (this.listeners[type] || [])) fn({ data: JSON.stringify(data) }); }
}
const context = vm.createContext({
  document, AbortController, DOMException, console, setTimeout, clearTimeout, EventSource,
  localStorage: {
    getItem: key => store.get(key),
    setItem: (key, value) => store.set(key, value),
    removeItem: key => store.delete(key)
  },
  fetch: async (path, options = {}) => {
    requests.push({path, options});
    const ru = path.includes("lang=ru");
    let payload;
    if (path.startsWith("/leagues/standings")) payload = [
      {position:1, club_name: ru ? "ЦСКА" : "CSKA", season:"2026/2027",
       conference: ru ? "Западная Конференция" : "Western Conference",
       division: ru ? "Дивизион Тарасова" : "Tarasov Division", division_rank:1,
       played:2, won:2, lost:0, points:4, goals_for:6, goals_against:2},
      {position:2, club_name: ru ? "Спартак" : "Spartak", season:"2026/2027",
       conference: ru ? "Западная Конференция" : "Western Conference",
       division: ru ? "Дивизион Боброва" : "Bobrov Division", division_rank:1,
       played:2, won:1, lost:1, points:3, goals_for:5, goals_against:4},
    ];
    else if (path.startsWith("/leagues")) payload = [
      {id:"hockey/khl", name:ru ? "КХЛ" : "KHL", sport:"hockey", group:"Hockey"},
      {id:"soccer/rus.1", name:ru ? "РПЛ" : "RPL", sport:"soccer", group:"Football"}
    ];
    else if (path.startsWith("/games/day")) payload = [];
    else if (path.startsWith("/transfers")) payload = [
      {id:"sportsru:football:1", type:"TRANSFER", date_ms:Date.UTC(2026, 11, 21),
       player_name: ru ? "Давид Нунеш" : "David Nunes", age:22,
       team_from_name: ru ? "Гранада Б" : "Granada CF B", team_to_name: ru ? "Академика" : "Académico",
       value_amount:700000, value_currency:"EUR", league_id:"soccer/rus.1"},
      {id:"sportsru:football:2", type:"LOAN", date_ms:Date.UTC(2026, 11, 22),
       player_name: ru ? "Эшли Кларк" : "Ashley Clarke", age:21,
       team_from_name:null, team_to_name: ru ? "Уокинг" : "Woking",
       value_amount:null, value_currency:null, league_id:null}
    ];
    else if (path.startsWith("/admin/collect")) payload = {
      day:"2026-12-21", games_written:2, games_supplemented:0, standings_written:4,
      transfers_written:5, leagues:["hockey/khl"], warnings:["diagnostic"]
    };
    else if (path.startsWith("/admin/settings")) payload = {
      scope, defaults:scope, providers:{espn:true}, retention_days:14,
      auto_collect:true, intervals:{live:60, scheduled:1800, history:21600}, env
    };
    else payload = {
      status:"ok", db_ok:true, games:1, clubs:2, standings_rows:1, league_count:1,
      providers:[{name:"espn", enabled:true}], settings:env
    };
    return {ok:true, json:async () => payload};
  }
});
vm.runInContext(messages + "\n" + app, context);
const run = code => vm.runInContext(code, context);
async function main() {
  // Every static message reference has an English entry, including HTML attributes.
  for (const match of app.matchAll(/(?<![\w$])t\(("(?:\\.|[^"\\])*")\)/g)) {
    assert.equal(run("Object.hasOwn(UI_EN, " + match[1] + ")"), true, match[1]);
  }
  assert.equal(run("lang"), "en");
  for (const language of ["en", "ru", "en"]) {
    run("lang = " + JSON.stringify(language) + "; state.leagues = null; syncLangButtons()");
    for (const view of ["overview", "collect", "games", "tables", "transfers", "settings", "api"]) {
      nodes.clear();
      await run("render(" + JSON.stringify(view) + ")");
      const html = [...nodes.values()].map(n => n.innerHTML).join("\n");
      if (language === "en") assert.doesNotMatch(html, /[А-Яа-яЁё]/, view);
      else assert.match(html, /[А-Яа-яЁё]/, view);
      assert.equal(document.documentElement.lang, language);
    }
    assert.match(run('fullDate("2026-12-21")'), language === "ru" ? /декабря/ : /December/);
    assert.equal(run("fmtDur(3600)"), language === "ru" ? "1 ч" : "1 h");
    assert.equal(run("fmtAgo(0)"), language === "ru" ? "ни разу" : "never");
    const count = run('fmtCount("providers", 21)');
    assert.equal(count, language === "ru" ? "21 источник" : "21 providers");
  }
  // CLDR plural rules: zero, teens, compound integers and fractions.
  for (const [language, cases] of [
    ["ru", [[0,"0 игр"],[1,"1 игра"],[2,"2 игры"],[5,"5 игр"],[11,"11 игр"],
            [21,"21 игра"],[101,"101 игра"],[111,"111 игр"],[1.5,"1,5 игры"]]],
    ["en", [[0,"0 games"],[1,"1 game"],[2,"2 games"],[5,"5 games"],[11,"11 games"],
            [21,"21 games"],[101,"101 games"],[1.5,"1.5 games"]]]
  ]) {
    run("lang = " + JSON.stringify(language));
    for (const [value, expected] of cases)
      assert.equal(run('fmtCount("games", ' + value + ')'), expected);
  }
  run('lang = "ru"');
  assert.equal(run('fmtCount("savedGames", 1)'), "1 игра записана");
  assert.equal(run('fmtCount("savedGames", 2)'), "2 игры записаны");
  assert.equal(run('fmtCount("savedGames", 5)'), "5 игр записано");
  assert.equal(run('fmtCount("days", 21)'), "21 день");
  assert.equal(run('fmtCount("warnings", 1)'), "1 предупреждение");
  assert.equal(run('fmtCount("standingRows", 2)'), "2 строки таблиц");
  run('lang = "en"');
  assert.equal(run('fmtCount("standingRows", 1)'), "1 standings row");
  assert.equal(run('countLabel("storedGames", 1)'), "game in database");
  assert.ok(requests.filter(r => r.path.includes("?")).every(r => /[?&]lang=(en|ru)/.test(r.path)));

  // Exercise translated mutation results, warnings and failure messages offline.
  for (const language of ["en", "ru"]) {
    run("lang = " + JSON.stringify(language));
    nodes.clear();
    await run('render("collect")');
    await element("#collect-btn").click();
    const result = element("#collect-result").innerHTML;
    assert.match(result, language === "ru" ? /Результат/ : /Result/);
    // stage 30: warnings live in a collapsible <details> summary — the label
    // is a lowercase plural count, not the old per-row "Предупреждение" pill
    assert.match(result, language === "ru" ? /предупреждени/i : /warning/i);
    // stage 30: after the POST the view re-fetches /admin/status for the
    // provider tiles, so check the collect call itself, not the last request
    const collectCall = requests.filter((r) => r.path.startsWith("/admin/collect")).at(-1);
    assert.equal(collectCall.options.method, "POST");
    assert.equal(element("#collect-btn").disabled, false);
    const fetch = context.fetch;
    context.fetch = async () => ({ok:false, status:500});
    await element("#collect-btn").click();
    assert.match(element("#collect-result").innerHTML, language === "ru" ? /Сбор не удался/ : /Collection failed/);
    assert.equal(element("#collect-btn").disabled, false);
    context.fetch = fetch;
    await run('render("settings")');
    await element("#scope-rows").change({target:{closest:()=>({
      dataset:{key:"collect_games"}, checked:false
    })}});
    // Event delegation starts an async save; allow its response to settle.
    await new Promise(resolve => setImmediate(resolve));
    assert.match(element("#toast").textContent, language === "ru" ? /сохранено/ : /saved/);
    // stage 34: the schedule card wires the same way — auto switch and the
    // per-pass interval inputs each send their own PUT payload
    await element("#auto-rows").change({target:{closest:()=>({
      dataset:{key:"auto_collect"}, checked:false
    })}});
    await new Promise(resolve => setImmediate(resolve));
    let put = requests.filter(r => r.path === "/admin/settings" && r.options.method === "PUT").at(-1);
    assert.deepEqual(JSON.parse(put.options.body), {auto_collect: false});
    await element("#interval-rows").change({target:{closest:()=>({
      dataset:{interval:"live"}, value:"5"
    })}});
    await new Promise(resolve => setImmediate(resolve));
    put = requests.filter(r => r.path === "/admin/settings" && r.options.method === "PUT").at(-1);
    assert.ok("intervals" in JSON.parse(put.options.body));
    // the schedule card renders its labels in both languages
    const settingsHtml = element("#view").innerHTML;
    assert.match(settingsHtml, language === "ru" ? /Расписание сбора/ : /Collection schedule/);
    assert.match(settingsHtml, language === "ru" ? /Автосбор данных/ : /Automatic collection/);
  }
  // stage 33: the SSE progress panel — a scheduler pass lights it up and a
  // done event hides it again (and toasts, since the POST handler is silent
  // for background passes); renderCollect attaches one stream per render.
  clearTimeout(run("toast._timer")); // the settings toast from the loop above
  run('lang = "en"');
  nodes.clear();
  await run('render("collect")');
  const es = esInstances.at(-1);
  assert.equal(es.url, "/admin/collect/stream");
  es.fire("state", {type:"state", active:false, recent:[]});
  assert.equal(element("#collect-live").hidden, true);
  es.fire("begin", {type:"begin", pass_id:"p1", label:"scheduled", day:"2026-12-24",
                    standings:true, total:2, step:0, current:null});
  assert.equal(element("#collect-live").hidden, false);
  assert.match(element("#cp-title").textContent, /scheduled/);
  // stage 35: the meta line notes the providers run in parallel (the mock
  // status has a single enabled provider: espn → "1 provider in parallel")
  assert.match(element("#cp-meta").textContent, /in parallel/);
  // stage 33.1: the provider tiles follow the same pass — before any source
  // starts they wait; a phase flips that provider to running, source_done to
  // done
  assert.match(element("#provider-tiles").innerHTML, /waiting/);
  es.fire("phase", {type:"phase", pass_id:"p1", current:"espn"});
  assert.match(element("#provider-tiles").innerHTML, /running/);
  // stage 35: a second phase lands before the first source_done — two
  // providers are in flight at once, and the reducer must not flinch
  es.fire("phase", {type:"phase", pass_id:"p1", current:"sportsru"});
  es.fire("source_done", {type:"source_done", pass_id:"p1", name:"sportsru",
                          ms:1240, warnings:1, step:1, total:2});
  es.fire("warning", {type:"warning", pass_id:"p1", text:"slow provider"});
  assert.match(element("#cp-meta").textContent, /Step 1 of 2/);
  assert.match(element("#cp-meta").textContent, /sportsru/);
  assert.match(element("#cp-warns").innerHTML, /slow provider/);
  es.fire("phase", {type:"phase", pass_id:"p1", current:"espn"});
  es.fire("source_done", {type:"source_done", pass_id:"p1", name:"espn",
                          ms:900, warnings:0, step:2, total:2});
  assert.match(element("#provider-tiles").innerHTML, /done/);
  es.fire("done", {type:"done", pass_id:"p1", label:"scheduled",
                   summary:{games_written:1, standings_written:2, transfers_written:0, warnings:[]},
                   error:null});
  assert.equal(element("#collect-live").hidden, true);
  assert.match(element("#toast").textContent, /scheduled/);
  // …and back to the static view when the pass ends
  assert.match(element("#provider-tiles").innerHTML, /not run yet/);
  // switching views closes the stream so a background tab holds nothing open
  await run('render("overview")');
  assert.equal(es.closed, true);
  clearTimeout(run("toast._timer"));

  // stage 31: theme toggle — the manual pick persists, and auto-follow only
  // kicks in with the opt-in setting (default: dark, auto off).
  assert.equal(run("theme"), "dark");
  assert.equal(run("themeAuto"), false);
  run("applyTheme()");
  assert.equal(document.documentElement.attrs["data-theme"], "dark");
  run("setTheme('light')");
  assert.equal(document.documentElement.attrs["data-theme"], "light");
  assert.equal(store.get("sports-theme"), "light");
  assert.equal(element("#theme-btn").title, run('t("Тёмная тема")'));
  run("setTheme('dark')");
  // auto off: the manual pick wins even when the system prefers light
  context.matchMedia = () => ({matches: true, addEventListener() {}});
  run("setThemeAuto(true)");
  assert.equal(document.documentElement.attrs["data-theme"], "light");
  assert.equal(store.get("sports-theme-auto"), "1");
  run("setThemeAuto(false)");
  assert.equal(store.has("sports-theme-auto"), false);
  assert.equal(document.documentElement.attrs["data-theme"], "dark");


  // Source data is escaped without going through the UI dictionary.
  assert.match(run('gameCard({state:"pre", start_ms:0, source:"espn", league_name:"КХЛ", home:{name:"ЦСКА <script>"}})'),
    /ЦСКА &lt;script&gt;/);

  // Standings grouping (stage 19): conference → division nesting. Division
  // sub-rows keep the payload first-appearance order, teams sort by
  // division_rank inside a division, and the rank tag stays on the team row.
  run('lang = "ru"');
  const base = {season:"2026/2027", played:10, won:5, drawn:0, lost:5, points:10, goals_for:30, goals_against:25};
  const khlRows = [
    {position:1, club_name:"Спартак", conference:"Западная Конференция", division:"Дивизион Тарасова", division_rank:2, ...base},
    {position:2, club_name:"ЦСКА", conference:"Западная Конференция", division:"Дивизион Боброва", division_rank:2, ...base},
    {position:3, club_name:"Металлург", conference:"Восточная Конференция", division:"Дивизион Чернышёва", division_rank:1, ...base},
    {position:4, club_name:"Локомотив", conference:"Западная Конференция", division:"Дивизион Боброва", division_rank:1, ...base},
    {position:5, club_name:"Трактор", conference:"Восточная Конференция", division:"Дивизион Чернышёва", division_rank:2, ...base},
  ];
  const khl = run("standingsTable(" + JSON.stringify(khlRows) + ', "hockey")');
  const at = (s) => khl.indexOf(s);
  assert.match(khl, /[А-Яа-яЁё]/);
  assert.ok(at("Западная Конференция") < at("Восточная Конференция"), "conference payload order");
  assert.ok(at("Западная Конференция") < at("Дивизион Тарасова"), "divisions nest inside the conference");
  assert.ok(at("Дивизион Тарасова") < at("Дивизион Боброва"), "division payload order, not alphabetical");
  assert.ok(at(">Локомотив<") < at(">ЦСКА<"), "teams sort by division_rank inside a division");
  assert.ok(khl.includes('<td class="pos stick-l">4</td>'), "overall position stays on the team row");
  assert.ok(khl.includes('<span class="tag">1</span>'), "rank tag on the team row");
  assert.equal(khl.split("Дивизион Боброва").length - 1, 1, "division name only in the sub-row");
  assert.equal(khl.split("group-row").length - 1, 5, "2 conference + 3 division rows");
  assert.equal(khl.split("group-sub").length - 1, 3);

  // English payload renders the same structure without any Cyrillic leakage.
  run('lang = "en"');
  const nhlRows = [
    {position:1, club_name:"Panthers", conference:"Eastern Conference", division:"Metropolitan Division", division_rank:2, ...base},
    {position:2, club_name:"Capitals", conference:"Eastern Conference", division:"Atlantic Division", division_rank:2, ...base},
    {position:3, club_name:"Devils", conference:"Western Conference", division:"Central Division", division_rank:1, ...base},
    {position:4, club_name:"Avalanche", conference:"Eastern Conference", division:"Metropolitan Division", division_rank:1, ...base},
    {position:5, club_name:"Stars", conference:"Western Conference", division:"Central Division", division_rank:2, ...base},
  ];
  const nhl = run("standingsTable(" + JSON.stringify(nhlRows) + ', "hockey")');
  assert.doesNotMatch(nhl, /[А-Яа-яЁё]/, "no Cyrillic leaks into the English table");
  assert.ok(nhl.indexOf("Eastern Conference") < nhl.indexOf("Western Conference"));
  assert.ok(nhl.indexOf("Metropolitan Division") < nhl.indexOf("Atlantic Division"));
  assert.ok(nhl.indexOf(">Avalanche<") < nhl.indexOf(">Panthers<"), "rank order inside a division");
  assert.equal(nhl.split("group-sub").length - 1, 3);

  // Regression: plain tables (no conference/division) stay flat, and a
  // division without a conference keeps the legacy inline "name · rank" tag.
  const flatRows = [
    {position:1, club_name:"Zenit", played:2, won:2, drawn:0, lost:0, points:6, goals_for:5, goals_against:1},
    {position:2, club_name:"CSKA", played:2, won:1, drawn:1, lost:0, points:4, goals_for:3, goals_against:2},
  ];
  const flat = run("standingsTable(" + JSON.stringify(flatRows) + ', "soccer")');
  assert.ok(!flat.includes("group-row"), "plain table has no group rows");
  assert.ok(flat.indexOf(">Zenit<") < flat.indexOf(">CSKA<"));
  assert.ok(flat.includes('<td class="num points">6</td>'));

  const inlineRows = [{position:1, club_name:"Спартак", division:"Дивизион Боброва", division_rank:1, ...base}];
  const inline = run("standingsTable(" + JSON.stringify(inlineRows) + ', "hockey")');
  assert.ok(!inline.includes("group-row"));
  assert.ok(inline.includes(">Боброва · 1</span>"), "legacy inline division tag kept");

  // MHL: conference labels carry a tier after an em dash ("—"). Rendering must
  // survive any dash placement — single-level until divisions arrive, two-level
  // once the championat split fills division.
  run('lang = "ru"');
  const mhlRows = [
    {position:1, club_name:"Локо", conference:"Западная Конференция — Золотой", ...base},
    {position:2, club_name:"Алмаз", conference:"Западная Конференция — Серебряный", ...base},
    {position:3, club_name:"Динамо", conference:"Западная Конференция — Золотой", ...base},
  ];
  const mhl = run("standingsTable(" + JSON.stringify(mhlRows) + ', "hockey")');
  assert.ok(mhl.includes("Западная Конференция — Золотой"), "em dash renders as-is");
  assert.ok(mhl.includes("Западная Конференция — Серебряный"));
  assert.equal(mhl.split("group-row").length - 1, 2, "conference rows only");
  assert.ok(!mhl.includes("group-sub"), "no division sub-rows without division data");
  assert.ok(!mhl.includes("undefined"));

  const mhlFixed = [
    {position:1, club_name:"Локо", conference:"Западная Конференция — Золотой", division:"Тир 1", division_rank:1, ...base},
    {position:2, club_name:"Динамо", conference:"Западная Конференция — Золотой", division:"Тир 1", division_rank:2, ...base},
    {position:3, club_name:"Алмаз", conference:"Западная Конференция — Золотой", division:"Тир 2", division_rank:1, ...base},
  ];
  const mhl2 = run("standingsTable(" + JSON.stringify(mhlFixed) + ', "hockey")');
  assert.ok(mhl2.includes("Западная Конференция — Золотой"));
  assert.ok(mhl2.includes(">Тир 1<") && mhl2.includes(">Тир 2<"), "tier sub-rows render");
  assert.equal(mhl2.split("group-sub").length - 1, 2);
  assert.ok(mhl2.indexOf(">Локо<") < mhl2.indexOf(">Динамо<"), "rank order inside a tier");

  // Language switching saves the choice and keeps the selected calendar filters.
  run('lang = "en"');
  run('state.view = "api"; state.gamesDay = "2026-12-21"; state.sport = "hockey"; state.calLeague = "hockey/khl"; setLang("ru")');
  assert.equal(store.get("sports-lang"), "ru");
  assert.equal(run("state.gamesDay"), "2026-12-21");
  assert.equal(run("state.sport"), "hockey");
  run('setLang("invalid")');
  assert.equal(run("lang"), "ru");
  const saved = {...context.localStorage};
  context.localStorage.setItem = () => { throw new Error("storage disabled"); };
  run('setLang("en")');
  assert.equal(run("lang"), "en");
  Object.assign(context.localStorage, saved);

  // A slow response from an earlier language cannot repopulate the league cache.
  let finish;
  const oldFetch = context.fetch;
  context.fetch = () => new Promise(resolve => {finish = resolve;});
  run("state.leagues = null");
  const pending = run("ensureLeagues()");
  run('state.view = "api"; setLang("ru")');
  finish({ok:true, json:async () => [{id:"old-language"}]});
  await assert.rejects(pending, {name:"AbortError"});
  assert.equal(run("state.leagues"), null);
  context.fetch = oldFetch;

  // Persisted language is read on a new page load, even if storage is unavailable.
  const second = vm.createContext({...context, localStorage:{getItem:()=> "ru"}});
  vm.runInContext(messages + "\n" + app, second);
  assert.equal(vm.runInContext("lang", second), "ru");
  const blocked = vm.createContext({...context, localStorage:{getItem:()=> {throw new Error("blocked");}}});
  vm.runInContext(messages + "\n" + app, blocked);
  assert.equal(vm.runInContext("lang", blocked), "en");
  console.log("Bilingual views, messages, persistence and stale-response checks passed");
}
main().catch(error => {console.error(error); process.exitCode = 1;});
"""


def test_bilingual_ui_behavior():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the vanilla JavaScript UI")
    result = subprocess.run(
        [node, "-e", SCRIPT], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
