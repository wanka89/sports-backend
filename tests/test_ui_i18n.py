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
    classList: { toggle() {} }, setAttribute(key, value) { this[key] = value; },
    addEventListener(event, callback) { this[event] = callback; },
    closest() { return this; },
    querySelector(child) { return element(selector + " " + child); },
    querySelectorAll() { return []; }
  });
  return nodes.get(selector);
}
const document = {
  documentElement: {}, querySelector: element, querySelectorAll() { return []; },
  addEventListener() {}
};
const env = {
  enabled_providers: ["espn"], scheduler_enabled: true,
  live_poll_seconds: 60, scheduled_poll_seconds: 1800, history_poll_seconds: 21600,
  provider_call_interval_seconds: 5, provider_block_seconds: 3600,
  max_response_bytes: 4000000, http_timeout_seconds: 20
};
const scope = {collect_games:true, collect_standings:true, collect_clubs:true, frontend_only:false};
const context = vm.createContext({
  document, AbortController, DOMException, console, setTimeout, clearTimeout,
  localStorage: {getItem: key => store.get(key), setItem: (key, value) => store.set(key, value)},
  fetch: async (path, options = {}) => {
    requests.push({path, options});
    const ru = path.includes("lang=ru");
    let payload;
    if (path.startsWith("/leagues/standings")) payload = [{
      position:1, club_name: ru ? "ЦСКА" : "CSKA", season:"2026/2027", conference:"",
      played:2, won:2, lost:0, points:4, goals_for:6, goals_against:2
    }];
    else if (path.startsWith("/leagues")) payload = [
      {id:"hockey/khl", name:ru ? "КХЛ" : "KHL", sport:"hockey", group:"Hockey"}
    ];
    else if (path.startsWith("/games/day")) payload = [];
    else if (path.startsWith("/admin/collect")) payload = {
      day:"2026-12-21", games_written:2, standings_written:4, leagues:["hockey/khl"],
      warnings:["diagnostic"]
    };
    else if (path.startsWith("/admin/settings")) payload = {
      scope, defaults:scope, providers:{espn:true}, retention_days:14, env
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
    for (const view of ["overview", "collect", "games", "tables", "settings", "api"]) {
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
    assert.match(result, language === "ru" ? /Предупреждение/ : /Warning/);
    assert.equal(requests.at(-1).options.method, "POST");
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
  }
  clearTimeout(run("toast._timer"));


  // Source data is escaped without going through the UI dictionary.
  assert.match(run('gameCard({state:"pre", start_ms:0, source:"espn", league_name:"КХЛ", home:{name:"ЦСКА <script>"}})'),
    /ЦСКА &lt;script&gt;/);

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
