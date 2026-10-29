/* Прогон клиента мини-приложения в CI: настоящий app.js, без браузера и без npm.
 *
 * Зачем: однажды карточка объявления отдала `cities` названиями, а форма правки
 * продолжала брать именно их — город не снимался, а сохранение падало на
 * `int('Варениковская')`. CI был зелёным, потому что клиентский код в нём просто
 * не выполнялся. Здесь app.js грузится в `vm` с минимальными заглушками DOM и
 * проверяются решения формы (что попадает в выбор и как работает нажатие).
 *
 * Запуск: node --test tests/js
 * Крючок в app.js включается флагом window.__MINIAPP_HARNESS__, в приложении его нет.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../miniapp/app.js", import.meta.url), "utf8");

function makeElement() {
  const classes = new Set();
  return {
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    hidden: false,
    disabled: false,
    style: {},
    dataset: {},
    children: [],
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name),
      toggle: (name) => (classes.has(name) ? classes.delete(name) : classes.add(name)),
    },
    addEventListener() {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    removeChild() {},
    remove() {},
    querySelectorAll() {
      return [];
    },
  };
}

function loadApp() {
  const noop = () => {};
  const elements = new Map();
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, makeElement());
      return elements.get(id);
    },
    createElement: () => makeElement(),
    querySelectorAll: () => [],
    addEventListener: noop,
  };
  const store = new Map();
  const localStorage = {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
    removeItem: (key) => store.delete(key),
  };
  const window = { document, localStorage, __MINIAPP_HARNESS__: true };
  const context = vm.createContext({
    window,
    document,
    localStorage,
    console,
    setTimeout,
    clearTimeout,
    setInterval: () => 0,
    clearInterval: noop,
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    WebApp: undefined,
  });
  vm.runInContext(SOURCE, context, { filename: "miniapp/app.js" });
  assert.ok(window.__miniapp, "app.js должен отдать тестовый крючок");
  return window.__miniapp;
}

test("выбор городов для правки берёт id каналов, а не названия", () => {
  const app = loadApp();

  // Ровно тот ответ, который отдаёт карточка объявления
  const selected = app.citiesForEdit({
    cities: ["Варениковская", "Анапа"],
    city_ids: [-100, -200],
  });

  assert.deepEqual(Array.from(selected), [-100, -200]);
  assert.ok(
    selected.every((id) => typeof id === "number"),
    "в состоянии должны быть числа, иначе чип не совпадёт с id",
  );
});

test("без city_ids форма не ломается", () => {
  const app = loadApp();

  assert.deepEqual(Array.from(app.citiesForEdit({ cities: ["Анапа"] })), []);
  assert.deepEqual(Array.from(app.citiesForEdit({})), []);
});

test("название города в качестве id не попадает в выбор", () => {
  const app = loadApp();
  app.state.selectedCities = [-100];

  const result = app.toggleCity("Варениковская", 5);

  assert.equal(result, "invalid");
  assert.deepEqual(Array.from(app.state.selectedCities), [-100]);
});

test("повторное нажатие снимает город", () => {
  const app = loadApp();
  app.state.selectedCities = [-100, -200];

  assert.equal(app.toggleCity(-100, 5), "removed");
  assert.deepEqual(Array.from(app.state.selectedCities), [-200]);
});

test("последний город снять нельзя", () => {
  const app = loadApp();
  app.state.selectedCities = [-200];

  assert.equal(app.toggleCity(-200, 5), "last");
  assert.deepEqual(Array.from(app.state.selectedCities), [-200]);
});

test("новый город добавляется, а лимит работает", () => {
  const app = loadApp();
  app.state.selectedCities = [-100];

  assert.equal(app.toggleCity(-200, 5), "added");
  assert.deepEqual(Array.from(app.state.selectedCities), [-100, -200]);

  app.state.selectedCities = [-1, -2, -3, -4, -5];
  assert.equal(app.toggleCity(-6, 5), "limit");
  assert.equal(app.state.selectedCities.length, 5);
});

test("подпись города берётся из названия, а сравнивается по id", () => {
  const app = loadApp();
  app.state.selectedCities = app.citiesForEdit({
    cities: ["Варениковская", "Анапа"],
    city_ids: [-100, -200],
  });

  // Снятие конкретного города — сценарий из отчёта: нажали четвёртый, он не снялся
  assert.equal(app.toggleCity(-200, 5), "removed");
  assert.deepEqual(Array.from(app.state.selectedCities), [-100]);
});
