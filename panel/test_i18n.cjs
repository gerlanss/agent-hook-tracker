"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const read = name => readFileSync(path.join(__dirname, name), "utf8");
const markup = read("index.html");
const dataScript = read("i18n.js");
const uiScript = read("ui.js");
const key = "agent-hook-tracker.language";

function node(dataset = {}) {
  return {
    dataset, children: [], listeners: {}, attributes: {}, textContent: "",
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(name, handler) { this.listeners[name] = handler; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; }
  };
}

const timestamp = "2026-12-14T15:01:05Z";
const metrics = {events: 1, failures: 1, unknown_outcomes: 0,
  duration_ms_total: 1234, duration_count: 1, duration_sources: {hook_interval: 1}};
const snapshot = {
  format: 1, log_state: "ready", modes: {real: {post_tool_use: 1}},
  session: {state: "off"},
  operations: {
    summary: metrics, task_count: 1, duplicate_deliveries: 0,
    tasks: [{...metrics, task_id: "abc", last_at: timestamp, categories: {patch: 1}}],
    categories: [{...metrics, tool_category: "patch"}],
    recent: [{timestamp, task_id: "abc", tool_category: "patch", outcome: "error",
      duration_ms: 1234, duration_source: "hook_interval"}]
  }
};

async function boot({storage = new Map(), storageBlocked = false, online = true, data = snapshot} = {}) {
  const textNodes = Array.from(markup.matchAll(/data-text="([^"]+)"/g), ([, text]) => node({text}));
  const labelNodes = Array.from(markup.matchAll(/data-label="([^"]+)"/g), ([, label]) => node({label}));
  const ids = Object.fromEntries(Array.from(markup.matchAll(/id="([^"]+)"/g),
    ([, id]) => [id, node()]));
  const tables = Object.fromEntries(["task-table", "category-table", "recent-table"]
    .map(id => ["#" + id + " tbody", node()]));
  const root = {};
  let refresh;
  let requests = 0;
  const context = vm.createContext({
    document: {
      documentElement: root,
      getElementById: id => ids[id],
      querySelectorAll: selector => selector === "[data-text]" ? textNodes : labelNodes,
      querySelector: selector => tables[selector],
      createElement: () => node()
    },
    localStorage: {
      getItem(name) {
        if (storageBlocked) throw Error("Storage disabled");
        return storage.get(name);
      },
      setItem(name, value) {
        if (storageBlocked) throw Error("Storage disabled");
        storage.set(name, value);
      }
    },
    fetch: async url => {
      assert.equal(url, "/api/status");
      requests++;
      return {ok: online, json: async () => data};
    },
    setInterval(handler, ms) {
      assert.equal(ms, 2000);
      refresh = handler;
    }
  });
  vm.runInContext(dataScript, context, {filename: "i18n.js"});
  vm.runInContext(uiScript, context, {filename: "ui.js"});
  await new Promise(setImmediate);
  const picker = ids.language;
  return {
    picker, root, ids, tables, requests: () => requests,
    translate: name => textNodes.find(n => n.dataset.text === name).textContent,
    aria: name => labelNodes.find(n => n.dataset.label === name).attributes["aria-label"],
    choose(value) {
      picker.value = value;
      picker.listeners.change();
    },
    async refresh(next, nextData = data) {
      online = next;
      data = nextData;
      await refresh();
    }
  };
}

test("HTML defaults to English and asset order matches runtime dependencies", () => {
  assert.match(markup, /<html lang="en">/);
  assert.match(markup, /<h1 data-text="heading">Hook dashboard<\/h1>/);
  assert.ok(markup.indexOf('/i18n.js') < markup.indexOf('/ui.js'));
  assert.deepEqual([...markup.matchAll(/<option value="([^"]+)"/g)].map(m => m[1]),
    ["en", "pt-BR", "es"]);
});

test("fresh preference renders English, including data and accessible labels", async () => {
  const ui = await boot();
  assert.equal(ui.root.lang, "en");
  assert.equal(ui.picker.value, "en");
  assert.equal(ui.aria("callsByTask"), "Calls by task");
  assert.equal(ui.ids["diagnostic-title"].textContent, "Real PostToolUse recorded");
  assert.equal(ui.tables["#recent-table tbody"].children[0].children[3].textContent, "Reported failure");
});

test("switching translates live rows and number formatting without a fetch", async () => {
  const ui = await boot();
  ui.choose("pt-BR");
  assert.equal(ui.translate("heading"), "Painel do hook");
  assert.equal(ui.aria("callsByTask"), "Chamadas por tarefa");
  assert.equal(ui.tables["#recent-table tbody"].children[0].children[2].textContent, "Edição de código");
  assert.match(ui.tables["#recent-table tbody"].children[0].children[4].textContent, /1,23 s/);
  ui.choose("es");
  assert.equal(ui.translate("byCategory"), "Por categoría");
  assert.equal(ui.tables["#recent-table tbody"].children[0].children[3].textContent, "Fallo informado");
  assert.equal(ui.requests(), 1);
});

test("the chosen language is restored in a fresh page and can be reset", async () => {
  const storage = new Map();
  const before = await boot({storage});
  before.choose("es");
  const after = await boot({storage});
  assert.equal(storage.get(key), "es");
  assert.equal(after.root.lang, "es");
  assert.equal(after.picker.value, "es");
  assert.equal(after.translate("heading"), "Panel del hook");
  after.choose("en");
  assert.equal((await boot({storage})).root.lang, "en");
});

test("invalid saved values and blocked storage are safe", async () => {
  assert.equal((await boot({storage: new Map([[key, "__proto__"]])})).root.lang, "en");
  const blocked = await boot({storageBlocked: true});
  blocked.choose("pt-BR");
  assert.equal(blocked.translate("heading"), "Painel do hook");
});

test("offline messages and recovering polls use the selected language", async () => {
  const ui = await boot({online: false, storage: new Map([[key, "es"]])});
  assert.match(ui.ids["diagnostic-title"].textContent, /No se puede conectar/);
  ui.choose("pt-BR");
  assert.match(ui.ids["diagnostic-title"].textContent, /Sem conexão/);
  await ui.refresh(true);
  assert.equal(ui.ids["diagnostic-title"].textContent, "PostToolUse real registrado");
  await ui.refresh(false);
  ui.choose("es");
  assert.match(ui.ids["diagnostic-title"].textContent, /No se puede conectar/);
  assert.equal(ui.tables["#recent-table tbody"].children[0].children[3].textContent, "Fallo informado");
});
