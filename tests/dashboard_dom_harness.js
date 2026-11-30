/* Test harness: run the built page's scripts against a minimal DOM that has only
 * the text-safe API. Any HTML-parsing sink throws. Prints the resulting tree, the
 * totals the page computed and (with a period) the overview figures, as JSON.
 * Run as: node harness.js DIR [PERIOD_JSON [PIVOTS_JSON]]
 * PERIOD_JSON is {"mode": ..., "anchor": ..., "from": ..., "to": ...}, or an array of
 * them: each is applied in turn through the page's own control path before the tree is
 * dumped (the tree is the last one's); "overviews" holds one result per period.
 * PIVOTS_JSON is an array of breakdown configurations: each is shown through the page's own
 * path (the tree is the last one's); "pivots" holds one {result, table, csv} per configuration,
 * and "downloads" what clicking the last table's download button made (the attributes of the
 * link it clicked, and the text it was built from). ACTIONS_JSON (argument 5) is a list of
 * operations on the page's controls, found by their data-ctl attribute, run after the above:
 * {"ctl": c, "set": v} (a select or text box: set the value, fire input and change),
 * {"ctl": c, "check": bool}, {"ctlPrefix": p, "nth": n, ...} (the n-th control whose name starts
 * with p, for any of the above), {"ctl": c, "click": true} (a native click: a check box toggles and
 * fires input and change first), {"ctl": c, "key": "Enter"} (a keydown), {"hash": "#..."} (the
 * address fragment changes and hashchange fires). "steps" holds, after each, the address fragment,
 * the focused control, and the breakdown the page last drew. ALR_HARNESS_HASH is the fragment the
 * page loads with. With ALR_HARNESS_BLOB=1 the page sees
 * Blob and URL.createObjectURL (a stand-in that keeps the text); otherwise it sees neither.
 * ALR_HARNESS_ENGINE, when set, is a JSON array of breakdown configurations given to the pivot
 * engine itself (ALR_DASH.breakdown, which draws nothing), after everything above: "engine" holds
 * one {result, table, csv} per configuration. ALR_HARNESS_CALLS, when set, is a JSON array of
 * {fn, arg}: each calls ALR_DASH[fn](arg) (the session list, the drill, the drill fragment decoder), which
 * draw nothing; "calls" holds the results. "sessions" and "drill" are what the page last drew. */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const dir = process.argv[2];

const downloads = [];
let focused = null;
const blobs = {};

class TextNode {
  constructor(text) { this.text = String(text); }
}

class Element {
  constructor(tag, ns) {
    this.tag = tag;
    this.ns = ns || null;
    this.children = [];
    this.attrs = {};
    this.className = "";
    this.value = "";
    this.hidden = false;
    this.listeners = {};
    this.checked = false;
  }
  focus() { focused = this; }
  fire(name, event) {
    const e = { target: this, key: "", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...(event || {}) };
    (this.listeners[name] || []).forEach((fn) => fn(e));
    return e;
  }
  click() {
    if (this.tag === "a") { downloads.push({ attrs: { ...this.attrs } }); }
    if (this.tag === "input" && this.attrs.type === "checkbox") {
      this.checked = !this.checked;
      this.fire("input");
      this.fire("change");
    }
    this.fire("click");
  }
  removeChild(child) {
    const at = this.children.indexOf(child);
    if (at < 0) { throw new Error("removeChild: not a child"); }
    this.children.splice(at, 1);
    return child;
  }
  addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  set textContent(value) { this.children = value === "" ? [] : [new TextNode(value)]; }
  get textContent() {
    return this.children.map((c) => (c instanceof TextNode ? c.text : c.textContent)).join("");
  }
}
for (const sink of ["innerHTML", "outerHTML"]) {
  Object.defineProperty(Element.prototype, sink, {
    set() { throw new Error("HTML sink used: " + sink); },
    get() { throw new Error("HTML sink read: " + sink); },
  });
}
for (const sink of ["insertAdjacentHTML", "insertAdjacentElement"]) {
  Element.prototype[sink] = function () { throw new Error("HTML sink used: " + sink); };
}

const app = new Element("main");
/* The page's own shell (index.html): the logo's holder, as the template writes it (its SVG is
 * static markup the script only moves), and the root element the theme is set on. Each of the
 * shims below can be made to throw or to be missing, to show the page is drawn without it:
 * ALR_HARNESS_LOGO=absent|throw, ALR_HARNESS_ROOT=throw, ALR_HARNESS_STORAGE=throw|absent|<JSON
 * object of stored items>, ALR_HARNESS_SCHEME=light|dark|absent|throw (the system setting),
 * ALR_HARNESS_PHONE=true|false|throw (the phone-width query; unset, it is refused). */
const shim = (name) => process.env["ALR_HARNESS_" + name] || "";
const logo = new Element("span");
logo.className = "logo";
logo.attrs = { id: "alr-logo", "aria-hidden": "true" };
const root = new Element("html");
const document = {
  getElementById(id) {
    if (id === "alr-logo") {
      if (shim("LOGO") === "throw") { throw new Error("getElementById unavailable"); }
      return shim("LOGO") === "absent" ? null : logo;
    }
    if (id !== "app") { throw new Error("unexpected id " + id); }
    return app;
  },
  createElement(tag) { return new Element(tag); },
  createElementNS(ns, tag) { return new Element(tag, ns); },
  createTextNode(text) { return new TextNode(text); },
  write() { throw new Error("document.write used"); },
};
Object.defineProperty(document, "documentElement", {
  get() { if (shim("ROOT") === "throw") { throw new Error("documentElement unavailable"); } return root; },
});
const stored = {};
if (shim("STORAGE") && !["throw", "absent"].includes(shim("STORAGE"))) {
  Object.assign(stored, JSON.parse(shim("STORAGE")));
}
const storage = {
  getItem(key) {
    if (shim("STORAGE") === "throw") { throw new Error("storage unavailable"); }
    return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null;
  },
  setItem(key, value) {
    if (shim("STORAGE") === "throw") { throw new Error("storage unavailable"); }
    stored[key] = String(value);
  },
};
let systemScheme = shim("SCHEME") || "light";
const mediaListeners = [];
/* The phone-width query (the stylesheet's 40rem): answered only when ALR_HARNESS_PHONE is "true" or
 * "false" (the screen's width); "throw", or no setting, refuses it as any other query is refused. */
let phoneWidth = shim("PHONE") === "true";
const phoneListeners = [];
function matchMedia(query) {
  if (shim("SCHEME") === "throw") { throw new Error("matchMedia unavailable"); }
  if (query === "(max-width: 40rem)" && ["true", "false"].includes(shim("PHONE"))) {
    return {
      get matches() { return phoneWidth; },
      addEventListener(name, fn) { if (name === "change") { phoneListeners.push(fn); } },
    };
  }
  if (query === "(max-width: 40rem)" && shim("PHONE") === "throw") { throw new Error("phone query unavailable"); }
  if (query !== "(prefers-color-scheme: dark)") { throw new Error("unexpected media query " + query); }
  return {
    get matches() { return systemScheme === "dark"; },
    addEventListener(name, fn) { if (name === "change") { mediaListeners.push(fn); } },
  };
}
const windowListeners = {};
const replaced = [];
const location = { hash: process.env.ALR_HARNESS_HASH || "" };
const sandbox = {
  document,
  location,
  history: { replaceState(_state, _title, url) { replaced.push(String(url)); location.hash = String(url); } },
  addEventListener(name, fn) { (windowListeners[name] = windowListeners[name] || []).push(fn); },
};
if (shim("STORAGE") !== "absent") { sandbox.localStorage = storage; }
if (shim("SCHEME") !== "absent") { sandbox.matchMedia = matchMedia; }
sandbox.window = sandbox;
if (process.env.ALR_HARNESS_BLOB === "1") {
  sandbox.Blob = class Blob { constructor(parts, options) { this.text = parts.join(""); this.type = options.type; } };
  sandbox.URL = { createObjectURL(blob) { const url = "blob:stand-in/" + Object.keys(blobs).length; blobs[url] = { text: blob.text, type: blob.type }; return url; } };
}
vm.createContext(sandbox);
for (const name of ["data.js", "dashboard.js"]) {
  vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), sandbox, { filename: name });
}

function dump(node) {
  if (node instanceof TextNode) { return { text: node.text }; }
  return {
    tag: node.tag, ns: node.ns, class: node.className, attrs: node.attrs, hidden: node.hidden === true,
    listens: Object.keys(node.listeners).sort(), children: node.children.map(dump),
  };
}

/* Where the logo's holder sits when the page is done: its ancestors from the root down to its parent,
 * each as {tag, class}. The shell (html, body) holds it until the page moves it into the drawn tree. */
function ancestorsOf(node, target, trail) {
  if (node instanceof TextNode) { return null; }
  const here = trail.concat([{ tag: node.tag, class: node.className }]);
  if (node.children.indexOf(target) >= 0) { return here; }
  for (const child of node.children) {
    const found = ancestorsOf(child, target, here);
    if (found) { return found; }
  }
  return null;
}

function logoAt() {
  const shell = [{ tag: "html", class: "" }, { tag: "body", class: "" }];
  return shell.concat(ancestorsOf(app, logo, []) || []);
}

function findCtl(node, ctl) {
  if (node instanceof TextNode) { return null; }
  if (node.attrs["data-ctl"] === ctl) { return node; }
  for (const child of node.children) {
    const found = findCtl(child, ctl);
    if (found) { return found; }
  }
  return null;
}

function findCtls(node, prefix, out) {
  if (node instanceof TextNode) { return out; }
  if ((node.attrs["data-ctl"] || "").startsWith(prefix)) { out.push(node); }
  node.children.forEach((child) => findCtls(child, prefix, out));
  return out;
}

function findButton(node) { return findCtl(node, "download-csv"); }

function lastView() {
  const shown = sandbox.ALR_DASH.currentBreakdown();
  return shown === null ? null : { config: shown.result.config, table: shown.table, csvTable: shown.csvTable, csv: shown.csv, viewCsv: shown.viewCsv, result: shown.result };
}

function lastSessions() {
  const shown = sandbox.ALR_DASH.currentSessions();
  return shown === null ? null : shown;
}

function lastDrill() {
  const shown = sandbox.ALR_DASH.currentDrill ? sandbox.ALR_DASH.currentDrill() : null;
  return shown === null ? null : shown;
}

function runAction(action) {
  if ("scheme" in action) {
    systemScheme = action.scheme;
    mediaListeners.forEach((fn) => fn({ matches: systemScheme === "dark" }));
    return;
  }
  if ("phone" in action) {
    phoneWidth = action.phone === true;
    phoneListeners.forEach((fn) => fn({ matches: phoneWidth }));
    return;
  }
  if ("hash" in action) {
    location.hash = action.hash;
    (windowListeners.hashchange || []).forEach((fn) => fn({}));
    return;
  }
  const node = "ctlPrefix" in action ? findCtls(app, action.ctlPrefix, [])[action.nth] : findCtl(app, action.ctl);
  if (!node) { throw new Error("no control " + (action.ctl || action.ctlPrefix + "#" + action.nth)); }
  if ("set" in action) { node.value = action.set; node.fire("input"); node.fire("change"); }
  if ("check" in action) { node.checked = action.check; node.fire("input"); node.fire("change"); }
  if (action.click) { node.click(); }
  if ("key" in action) { node.fire("keydown", { key: action.key }); }
}

let totals = null;
let overview = null;
let overviews = null;
let pivots = null;
let steps = null;
let engine = null;
let calls = null;
let error = null;
try {
  totals = sandbox.ALR_DASH.totals(sandbox.ALR_DASH.decode(sandbox.ALR_DASHBOARD_DATA));
  if (process.argv[3]) {
    const asked = JSON.parse(process.argv[3]);
    if (Array.isArray(asked)) {
      overviews = asked.map((spec) => sandbox.ALR_DASH.apply(spec));
      overview = overviews[overviews.length - 1];
    } else {
      overview = sandbox.ALR_DASH.apply(asked);
    }
  } else {
    overview = sandbox.ALR_DASH.current();
  }
  if (process.argv[4]) {
    pivots = JSON.parse(process.argv[4]).map((config) => sandbox.ALR_DASH.showBreakdown(config));
    const button = findButton(app);
    if (button) { button.click(); }
  }
  if (process.argv[5]) {
    steps = JSON.parse(process.argv[5]).map((action) => {
      runAction(action);
      return { theme: root.attrs["data-theme"] || null, stored: { ...stored }, hash: location.hash, focus: focused === null ? null : (focused.attrs["data-ctl"] || null), focusTag: focused === null ? null : focused.tag, focusText: focused === null ? null : focused.textContent, view: lastView(), sessions: lastSessions(), drill: lastDrill(), replaced: replaced.length };
    });
  }
  if (process.env.ALR_HARNESS_ENGINE) {
    engine = JSON.parse(process.env.ALR_HARNESS_ENGINE).map((config) => sandbox.ALR_DASH.breakdown(config));
  }
  if (process.env.ALR_HARNESS_CALLS) {
    calls = JSON.parse(process.env.ALR_HARNESS_CALLS).map((call) => sandbox.ALR_DASH[call.fn](call.arg));
  }
} catch (problem) {
  error = problem.message;
}
process.stdout.write(JSON.stringify({ tree: dump(app), logoAt: logoAt(), root: root.attrs, stored, totals, overview, overviews, pivots, downloads, blobs, steps, engine, calls, sessions: error ? null : lastSessions(), drill: error ? null : lastDrill(), replaced, hash: location.hash, view: error ? null : lastView(), error }));
