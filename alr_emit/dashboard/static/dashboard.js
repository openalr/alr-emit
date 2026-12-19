/* Agent labor dashboard, first page.
 *
 * Reads the one data document (window.ALR_DASHBOARD_DATA, data_version "10"),
 * expands its columns and adds up rows the Python engine has already resolved.
 * It resolves nothing: no supersession, correction, tag or estimate rule lives
 * here. Every string from the records reaches the page through textContent or
 * createTextNode and nowhere else. */
(function () {
  "use strict";

  var KNOWN_VERSION = "10";
  var BASES = [
    ["metered", "Metered"],
    ["api_equivalent", "API-Equivalent"],
    ["unstated", "Unstated basis"]
  ];
  var TOKEN_KINDS = ["input", "output", "cache_read", "cache_write", "reasoning"];

  function refuse(message) {
    throw new Error(message);
  }

  /* Expand one column to an array of n values, refusing a malformed one. */
  function expandDense(name, values, n) {
    if (!Array.isArray(values) || values.length !== n) {
      refuse("column " + name + " does not have " + count(n) + " values");
    }
    return values;
  }

  function expandSparse(name, spec, n) {
    if (!spec || !Array.isArray(spec.at) || !Array.isArray(spec.values) || !("default" in spec)) {
      refuse("column " + name + " is not a sparse column");
    }
    if (spec.at.length !== spec.values.length) {
      refuse("column " + name + ": at and values differ in length");
    }
    var out = new Array(n);
    for (var i = 0; i < n; i++) { out[i] = spec["default"]; }
    var previous = -1;
    for (var j = 0; j < spec.at.length; j++) {
      var at = spec.at[j];
      if (typeof at !== "number" || Math.floor(at) !== at || at < 0 || at >= n) {
        refuse("column " + name + ": index " + String(at) + " is outside 0 .. " + (n - 1));
      }
      if (at <= previous) { refuse("column " + name + ": indexes are not strictly increasing"); }
      previous = at;
      out[at] = spec.values[j];
    }
    return out;
  }

  function decode(doc) {
    if (!doc || typeof doc !== "object") { refuse("no data document"); }
    if (doc.data_version !== KNOWN_VERSION) {
      refuse("this page reads data_version " + KNOWN_VERSION + ", not " + String(doc.data_version));
    }
    var n = doc.rows;
    if (typeof n !== "number" || Math.floor(n) !== n || n < 0) { refuse("rows is not a count"); }
    var cols = {};
    var name;
    for (name in doc.columns) {
      if (Object.prototype.hasOwnProperty.call(doc.columns, name)) {
        cols[name] = expandDense(name, doc.columns[name], n);
      }
    }
    for (name in doc.sparse) {
      if (Object.prototype.hasOwnProperty.call(doc.sparse, name)) {
        if (Object.prototype.hasOwnProperty.call(cols, name)) {
          refuse("column " + name + " is both dense and sparse");
        }
        cols[name] = expandSparse(name, doc.sparse[name], n);
      }
    }
    return {
      n: n, cols: cols, dicts: doc.dicts || {}, reserved: doc.reserved_dicts || {},
      tags: doc.tags || null, tagDict: doc.tag_dict || [],
      projectNames: projectNames(doc.project_names)
    };
  }

  /* The optional project_names (code -> the name shown beside it; display only): an object
   * of strings, else refused. Absent: no names. */
  function projectNames(value) {
    var out = {};
    if (value === undefined) { return out; }
    if (!value || typeof value !== "object" || Array.isArray(value)) { refuse("project_names is not an object"); }
    for (var code in value) {
      if (Object.prototype.hasOwnProperty.call(value, code)) {
        if (typeof value[code] !== "string") { refuse("a project name is not text"); }
        out[code] = value[code];
      }
    }
    return out;
  }

  /* A project code as shown: the code, and its configured name after it in parentheses. */
  function projectText(table, code) {
    var text = valueText(code);
    var names = table.projectNames || {};
    return Object.prototype.hasOwnProperty.call(names, code) ? text + " (" + names[code] + ")" : text;
  }

  function column(table, name) {
    if (!Object.prototype.hasOwnProperty.call(table.cols, name)) { refuse("column " + name + " is missing"); }
    return table.cols[name];
  }

  function sum(values) {
    var total = 0;
    for (var i = 0; i < values.length; i++) { total += values[i]; }
    return total;
  }

  /* Plain sums over the rows; each basis stays its own figure, never added to another.
   * Money is added on the page's one money path (moneyOver, below): a figure carries its
   * exact nano-dollars, which every text of it is made from, and a cost (USD) for charts and
   * shares, worked out from those nano-dollars. */
  function totals(table) {
    var out = { records: table.n, requests: 0, tokens: {}, bases: {}, estimate: {} };
    var seen = {};
    var request = column(table, "request");
    for (var i = 0; i < table.n; i++) { seen[request[i]] = true; }
    out.requests = Object.keys(seen).length;
    TOKEN_KINDS.forEach(function (kind) { out.tokens[kind] = sum(column(table, "tok_" + kind)); });
    BASES.forEach(function (basis) {
      var key = basis[0];
      var money = moneyOver(column(table, "cost_" + key), null);
      out.bases[key] = {
        cost: money.usd,
        money: money,
        records: sum(column(table, "bk_" + key)),
        complete: sum(column(table, "inc_" + key)) === 0
      };
    });
    var estMoney = moneyOver(column(table, "est_cost"), null);
    out.estimate = {
      cost: estMoney.usd,
      money: estMoney,
      records: sum(column(table, "estimated")),
      lower_bound: sum(column(table, "est_lower")) > 0,
      unpriced: sum(column(table, "unpriced")),
      no_tokens: sum(column(table, "no_tokens"))
    };
    out.included = sum(column(table, "included"));
    out.unknown = sum(column(table, "unknown"));
    /* The local rate (only when the document carries its columns): the engine's own per-row
     * figure for a metered record with no reported cost, at a rate the user declared paid. A
     * view beside the estimate: never added to it or to a basis. */
    if (Object.prototype.hasOwnProperty.call(table.cols, "local_cost")) {
      var localCost = column(table, "local_cost");
      var localFile = column(table, "local_file");
      var files = {};
      var localRecords = 0;
      for (var r = 0; r < table.n; r++) {
        if (localCost[r] !== null) {
          localRecords += 1;
          if (localFile[r] >= 0) { files[localFile[r]] = true; }
        }
      }
      out.local_rate = {
        money: moneyOver(localCost, null),
        records: localRecords,
        lower_bound: sum(column(table, "local_lower")) > 0,
        files: Object.keys(files).map(Number).sort(function (a, b) { return a - b; })
      };
    }
    return out;
  }


  /* ---- period: a filter over rows the engine has already resolved ----
   * The builder cut every row's day in the header's time zone. The page only
   * compares those day strings; it never reads a timestamp. */

  var DAY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
  var MODES = [["all", "Whole input"], ["day", "Day"], ["week", "Week"], ["month", "Month"], ["custom", "Custom range"]];
  var DAY_MS = 86400000;

  function pad2(n) { return (n < 10 ? "0" : "") + n; }

  function dayString(ms) {
    var d = new Date(ms);
    return d.getUTCFullYear() + "-" + pad2(d.getUTCMonth() + 1) + "-" + pad2(d.getUTCDate());
  }

  function dayMs(text) {
    var p = text.split("-");
    return Date.UTC(Number(p[0]), Number(p[1]) - 1, Number(p[2]));
  }

  function isDay(text) {
    return typeof text === "string" && DAY_PATTERN.test(text) && dayString(dayMs(text)) === text;
  }

  /* The first and last day (inclusive) of a selection, or a reason it is not one. */
  function periodRange(spec) {
    var mode = spec.mode;
    if (mode === "all") { return { from: null, to: null }; }
    if (mode === "custom") {
      if (!isDay(spec.from) || !isDay(spec.to)) { return { error: "Enter both days as YYYY-MM-DD." }; }
      if (spec.from > spec.to) { return { error: "The first day is after the last day." }; }
      return { from: spec.from, to: spec.to };
    }
    if (mode !== "day" && mode !== "week" && mode !== "month") { return { error: "Unknown period." }; }
    if (!isDay(spec.anchor)) { return { error: "Enter a day as YYYY-MM-DD." }; }
    var ms = dayMs(spec.anchor);
    if (mode === "day") { return { from: spec.anchor, to: spec.anchor }; }
    if (mode === "week") {
      var start = ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY_MS;
      return { from: dayString(start), to: dayString(start + 6 * DAY_MS) };
    }
    var d = new Date(ms);
    return {
      from: dayString(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)),
      to: dayString(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0))
    };
  }

  /* The rows whose day is in the range, as a table of the same shape. */
  function inPeriod(table, range) {
    if (range.from === null) { return table; }
    var days = column(table, "day");
    var names = table.dicts.day;
    var keep = [];
    for (var i = 0; i < table.n; i++) {
      var d = names[days[i]];
      if (d >= range.from && d <= range.to) { keep.push(i); }
    }
    var cols = {};
    Object.keys(table.cols).forEach(function (name) {
      var held = table.cols[name];
      cols[name] = keep.map(function (i) { return held[i]; });
    });
    return { n: keep.length, cols: cols, dicts: table.dicts, reserved: table.reserved, tags: null, tagDict: table.tagDict };
  }

  function latestDay(table) {
    var days = column(table, "day");
    var best = "";
    for (var i = 0; i < table.n; i++) {
      var d = table.dicts.day[days[i]];
      if (d > best) { best = d; }
    }
    return best;
  }

  /* ---- the overview: sums and counts over the filtered rows ---- */


  function allRows(n) {
    var rows = new Array(n);
    for (var i = 0; i < n; i++) { rows[i] = i; }
    return rows;
  }

  /* One basis's money over rows of a reserved-key group: the rows' costs, plus each share added
   * there, less each share taken (the turn shares, as the engine's reserved-key rows read them). */
  function moneyOverShares(table, key, rows) {
    var cost = column(table, "cost_" + key);
    var added = column(table, "sh_add_" + key);
    var taken = column(table, "sh_take_" + key);
    var m = moneyNew();
    rows.forEach(function (i) {
      if (cost[i] !== null) { moneyAdd(m, cost[i]); }
      if (added[i] !== null) { moneyAddNano(m, added[i], true); }
      if (taken[i] !== null) { moneyAddNano(m, -taken[i], false); }
    });
    var nano = m.known && !m.notExact ? moneyNano(m) : null;
    return {
      nano: nano === null ? null : String(nano),
      not_exact: m.notExact,
      usd: nano === null ? null : Number(nano) / NANO_PER_USD
    };
  }

  /* Spend per project value, each basis its own figure, split by turn shares (the shares a
   * turn states are under the turn's own project, the session's project keeps the remainder). */
  function byProject(table) {
    var c = sumColumns(table);
    var rk = column(table, "rk_project");
    var names = table.reserved.project || [];
    var buckets = {};
    var order = [];
    for (var i = 0; i < table.n; i++) {
      var code = rk[i];
      if (!Object.prototype.hasOwnProperty.call(buckets, code)) {
        buckets[code] = [];
        order.push(code);
      }
      buckets[code].push(i);
    }
    var groups = order.map(function (code) {
      var rows = buckets[code];
      var kind = code >= 0 ? "project" : (code === -2 ? "ambiguous" : "none");
      var group = { kind: kind, key: kind === "project" ? String(names[code]) : null, records: rows.length, money: {} };
      group.label = kind === "project" ? projectText(table, String(names[code])) : null;
      BASE_KEYS.forEach(function (key) {
        group.money[key] = moneyOverShares(table, key, rows);
        group[key] = group.money[key].usd;
      });
      var flags = aggNew();
      rows.forEach(function (i) { aggShares(flags, c, i); });
      group.allocated_shares = flags.allocated;
      group.over_share = flags.overShare;
      return group;
    });
    var rank = { project: 0, ambiguous: 1, none: 2 };
    groups.sort(function (a, b) {
      if (rank[a.kind] !== rank[b.kind]) { return rank[a.kind] - rank[b.kind]; }
      if (a.records !== b.records) { return b.records - a.records; }
      return a.key < b.key ? -1 : (a.key > b.key ? 1 : 0);
    });
    return groups;
  }

  /* Cost per day, one series per basis; a basis is never added to another. */
  function trend(table) {
    var days = column(table, "day");
    var byDay = {};
    var order = [];
    for (var i = 0; i < table.n; i++) {
      var d = table.dicts.day[days[i]];
      if (!Object.prototype.hasOwnProperty.call(byDay, d)) { byDay[d] = []; order.push(d); }
      byDay[d].push(i);
    }
    order.sort();
    var out = { days: order, money: {} };
    ["metered", "api_equivalent"].forEach(function (key) {
      out.money[key] = order.map(function (d) { return moneyOver(column(table, "cost_" + key), byDay[d]); });
      out[key] = out.money[key].map(function (m) { return m.usd; });
    });
    return out;
  }

  /* A record without a complete cost: partial, its own figure unknown, estimated in place of a
   * parent's unknown cost (for_parent: a child whose cost is in a parent the input does not
   * price), or counted unpriced (the engine's contribution() buckets). Each kind is its 0/1
   * column and the words Data Health's "Incomplete cost" row gives it (fixed words only). */
  var INCOMPLETE_KINDS = [["partial", "partial cost"], ["unknown", "unknown cost"],
    ["for_parent", "charged to a parent"], ["unpriced", "no price"]];

  /* The records of a table without a complete cost: how many (the columns are independent, so a
   * record in more than one counts once) and how many of each kind (a record of two kinds is in
   * both kinds' counts). Counts only; no record's value. */
  function incompleteCounts(table) {
    var flags = INCOMPLETE_KINDS.map(function (kind) { return column(table, kind[0]); });
    var out = { records: 0, kinds: INCOMPLETE_KINDS.map(function () { return 0; }) };
    for (var k = 0; k < table.n; k++) {
      var hit = false;
      for (var j = 0; j < flags.length; j++) {
        if (flags[j][k]) { out.kinds[j] += 1; hit = true; }
      }
      if (hit) { out.records += 1; }
    }
    return out;
  }

  function overview(table, range, health) {
    var sub = inPeriod(table, range);
    var t = totals(sub);
    var projects = byProject(sub);
    var partial = sum(column(sub, "partial"));
    var incomplete = incompleteCounts(sub);
    var graded = 0;
    var grade = column(sub, "grade");
    for (var i = 0; i < sub.n; i++) { if (grade[i] !== null) { graded += 1; } }
    var untagged = 0;
    var ambiguous = 0;
    projects.forEach(function (g) {
      if (g.kind === "none") { untagged = g.records; }
      if (g.kind === "ambiguous") { ambiguous = g.records; }
    });
    /* Untagged spend as a share of the same basis's spend: one share per basis, never summed. */
    var untaggedSpend = {};
    ["metered", "api_equivalent"].forEach(function (key) {
      var part = null;
      projects.forEach(function (g) { if (g.kind === "none") { part = g.money[key]; } });
      untaggedSpend[key] = {
        untagged: part === null ? null : part.usd, of: t.bases[key].cost,
        untagged_money: part, of_money: t.bases[key].money
      };
    });
    var counts = (health && health.counts) || {};
    return {
      range: range,
      totals: t,
      booked: bookedWithShares(sub),
      projects: projects,
      trend: trend(sub),
      graded: { records: graded, of: sub.n },
      trust: {
        records: sub.n,
        partial_records: partial,
        incomplete_records: incomplete.records,
        incomplete_kinds: incomplete.kinds,
        untagged_records: untagged,
        ambiguous_records: ambiguous,
        untagged_spend: untaggedSpend,
        problems: typeof counts.problems === "number" ? counts.problems : 0
      }
    };
  }

  /* Records booked on each basis, read with the turn shares as By project reads them: a record
   * booked on the basis, or a turn that holds a share of its session's cost in it. A count only;
   * the totals' own per-record count (bk_<basis>) is left as it is. */
  function bookedWithShares(table) {
    var out = {};
    BASE_KEYS.forEach(function (key) {
      var booked = column(table, "bk_" + key);
      var added = column(table, "sh_add_" + key);
      var n = 0;
      for (var i = 0; i < table.n; i++) {
        if (booked[i] || added[i] !== null) { n += 1; }
      }
      out[key] = n;
    });
    return out;
  }

  function share(part, whole) {
    return whole ? (100 * part / whole).toFixed(1) + "%" : "no records";
  }

  /* One basis's untagged spend over that basis's spend; no figure without a spend to divide.
   * Quality's ungraded share reads it too. */
  function spendShare(s) {
    if (s.of_money.not_exact || (s.untagged_money !== null && s.untagged_money.not_exact)) { return NOT_EXACT; }
    if (s.of === null || s.of === 0) { return NO_FIGURE; }
    var part = s.untagged === null ? 0 : s.untagged;
    var partMoney = s.untagged === null ? ZERO_MONEY : s.untagged_money;
    return (100 * part / s.of).toFixed(1) + "% (" + usd(partMoney) + " of " + usd(s.of_money) + ")";
  }

  /* Trust only: one basis's spend tagged with a project (the basis's spend less its untagged
   * spend, in whole nano-dollars) over that basis's spend; no figure without a spend to divide. */
  function taggedSpendShare(s) {
    if (s.of_money.not_exact || (s.untagged_money !== null && s.untagged_money.not_exact)) { return NOT_EXACT; }
    if (s.of === null || s.of === 0) { return NO_FIGURE; }
    var part = s.untagged === null ? 0 : s.untagged;
    var partNano = s.untagged === null ? BigInt(0) : BigInt(s.untagged_money.nano);
    var taggedMoney = { nano: String(BigInt(s.of_money.nano) - partNano), not_exact: 0 };
    return usd(taggedMoney) + " of " + usd(s.of_money) + " (" + (100 * (s.of - part) / s.of).toFixed(1) + "%)";
  }

  /* ---- breakdown: group and sum rows the engine has already resolved ----
   * Nothing is resolved here. A group is a set of rows; a figure is a plain sum of
   * their columns. Money is added as whole nano-dollars (below), never as floats. */

  var NONE_LABEL = "(none)";
  var UNTAGGED_LABEL = "(untagged)";
  var AMBIGUOUS_LABEL = "(ambiguous)";
  var TOTAL_LABEL = "(total)";
  var SPECIAL_LABELS = [NONE_LABEL, UNTAGGED_LABEL, AMBIGUOUS_LABEL, TOTAL_LABEL];
  var KEY_SEP = "\u0001";
  var MAX_SAFE = 9007199254740991;
  var HALF_SAFE = 4503599627370496;
  var NANO_PER_USD = 1e9;
  var MONEY_KEYS = ["metered", "api_equivalent", "unstated", "estimate"];

  /* A reserved-key dimension reads the share columns as the tag dimension does (the engine's
   * alr summary --by <key>, one arithmetic): a turn's share of its session's cost is under the
   * turn's own value, and the session's own value keeps the remainder. Its label says "split by
   * turn shares" wherever it is shown, and SHARES_NOTE says how; ALLOCATED_NOTE and
   * OVER_SHARE_NOTE count the rows they apply to. All are this script's own fixed words. */
  var SHARES_NOTE = "When the turns of one session carry different tags, each turn's share of the session's " +
    "cost goes to that turn's own group; whatever is left stays with the session's group.";
  /* For what's own words for the same split, for projects only. */
  var PROJECT_SHARES_NOTE = "When turns in one session were tagged for different projects, each turn's share " +
    "of the session's cost goes to its own project; whatever is left stays with the session's project.";
  var ALLOCATED_NOTE = "Some of these costs were split across a session's turns by an allocation method " +
    "(such as token count) rather than measured turn by turn (";
  var OVER_SHARE_NOTE = "Turn shares exceed their session's cost: the session's own value holds a " +
    "negative remainder, never clamped. In ";

  /* The dimensions of the data document. kind says where a row's key comes from. */
  var DIMENSIONS = [
    { id: "project", label: "Project (split by turn shares)", kind: "reserved", column: "rk_project",
      reserved: "project" },
    { id: "task", label: "Task (split by turn shares)", kind: "reserved", column: "rk_task", reserved: "task" },
    { id: "client", label: "Client (split by turn shares)", kind: "reserved", column: "rk_client",
      reserved: "client" },
    { id: "cost_center", label: "Cost center (split by turn shares)", kind: "reserved",
      column: "rk_cost_center", reserved: "cost_center" },
    { id: "work_type", label: "Work type (split by turn shares)", kind: "reserved",
      column: "rk_work_type", reserved: "work_type" },
    { id: "credential", label: "Credential", kind: "dict", column: "credential" },
    { id: "agent", label: "Agent", kind: "dict", column: "agent" },
    { id: "model", label: "Model", kind: "dict", column: "model" },
    { id: "provider", label: "Provider", kind: "dict", column: "provider" },
    { id: "harness", label: "Harness", kind: "dict", column: "harness" },
    { id: "harness_version", label: "Harness version", kind: "dict", column: "harness_version" },
    { id: "task_class", label: "Task class", kind: "dict", column: "task_class" },
    { id: "outcome", label: "Outcome", kind: "dict", column: "outcome" },
    { id: "session", label: "Session", kind: "dict", column: "session" },
    { id: "tag", label: "Tag", kind: "tags" },
    { id: "day", label: "Day", kind: "time", unit: "day" },
    { id: "week", label: "Week (Monday)", kind: "time", unit: "week" },
    { id: "month", label: "Month", kind: "time", unit: "month" }
  ];

  function dimension(id) {
    for (var i = 0; i < DIMENSIONS.length; i++) {
      if (DIMENSIONS[i].id === id) { return DIMENSIONS[i]; }
    }
    return refuse("unknown dimension " + String(id));
  }

  /* Whether a group of this dimension reads the share columns: the tag dimension and the
   * reserved keys do; every other dimension and every total never do. */
  function readsShares(id) {
    var kind = dimension(id).kind;
    return kind === "tags" || kind === "reserved";
  }

  /* Whether this dimension is a reserved key: its groups mark a partial share a lower bound. */
  function isReservedDimension(id) {
    return dimension(id).kind === "reserved";
  }

  /* The text of a value from the records. One that reads like one of the explicit rows is
   * quoted, so a project named "(untagged)" is never mistaken for the untagged row. */
  function valueText(value) {
    var text = String(value);
    if (text === "" || SPECIAL_LABELS.indexOf(text) >= 0) { return JSON.stringify(text); }
    return text;
  }

  function checkedCode(name, code, size, lowest) {
    if (typeof code !== "number" || Math.floor(code) !== code || code < lowest || code >= size) {
      refuse("column " + name + " holds " + String(code) + ", which is not in its dictionary");
    }
    return code;
  }

  /* Week (Monday) and month of an already-cut day; day arithmetic on the day string only. */
  function weekOf(day) {
    var ms = dayMs(day);
    return dayString(ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY_MS);
  }

  function monthOf(day) { return day.slice(0, 7); }

  /* For a dimension: keys(i) lists the group keys of row i; label(key) names a key. */
  function dimensionReader(table, dim) {
    if (dim.kind === "dict" || dim.kind === "reserved") {
      var codes = column(table, dim.column);
      var names = dim.kind === "dict" ? table.dicts[dim.column] : table.reserved[dim.reserved];
      if (!Array.isArray(names)) { refuse("dictionary for " + dim.column + " is missing"); }
      var lowest = dim.kind === "dict" ? -1 : -2;
      return {
        keys: function (i) { return [String(checkedCode(dim.column, codes[i], names.length, lowest))]; },
        label: function (key) {
          var code = Number(key);
          if (code === -1) { return dim.kind === "dict" ? NONE_LABEL : UNTAGGED_LABEL; }
          if (code === -2) { return AMBIGUOUS_LABEL; }
          if (dim.kind === "reserved" && dim.reserved === "project") { return projectText(table, names[code]); }
          return valueText(names[code]);
        },
        special: function (key) { return Number(key) < 0; },
        sortText: function (key) { return Number(key) < 0 ? "" : String(names[Number(key)]); }
      };
    }
    if (dim.kind === "tags") {
      var tags = table.tags;
      var dict = table.tagDict;
      if (!tags || !Array.isArray(tags.offsets) || !Array.isArray(tags.values) || !Array.isArray(dict)) {
        refuse("the tag index is missing");
      }
      if (tags.offsets.length !== table.n + 1) { refuse("the tag index does not have rows + 1 offsets"); }
      return {
        keys: function (i) {
          var from = tags.offsets[i];
          var to = tags.offsets[i + 1];
          if (typeof from !== "number" || typeof to !== "number" || from > to || to > tags.values.length || from < 0) {
            refuse("the tag index has a bad offset at row " + i);
          }
          var seen = {};
          var out = [];
          for (var k = from; k < to; k++) {
            var key = String(checkedCode("tags", tags.values[k], dict.length, 0));
            if (!Object.prototype.hasOwnProperty.call(seen, key)) { seen[key] = true; out.push(key); }
          }
          return out.length ? out : ["-1"];
        },
        label: function (key) { return key === "-1" ? UNTAGGED_LABEL : valueText(dict[Number(key)]); },
        special: function (key) { return key === "-1"; },
        sortText: function (key) { return key === "-1" ? "" : String(dict[Number(key)]); }
      };
    }
    var days = column(table, "day");
    var dayNames = table.dicts.day;
    if (!Array.isArray(dayNames)) { refuse("dictionary for day is missing"); }
    return {
      keys: function (i) {
        var day = String(dayNames[checkedCode("day", days[i], dayNames.length, 0)]);
        if (!isDay(day)) { refuse("column day holds " + JSON.stringify(day) + ", which is not a day"); }
        return [dim.unit === "day" ? day : (dim.unit === "week" ? weekOf(day) : monthOf(day))];
      },
      label: function (key) { return key; },
      special: function () { return false; },
      sortText: function (key) { return key; }
    };
  }

  /* The values a filter on a dimension can pick: every key the dimension can give, each with
   * its label, and a code (the dictionary index, or -1 and -2 for the explicit rows; for a day,
   * week or month, its place in the sorted list). Nothing here is read from a row. */
  function dimensionChoices(table, dim) {
    var reader = dimensionReader(table, dim);
    var keys = [];
    var time = dim.kind === "time";
    var c;
    if (dim.kind === "dict" || dim.kind === "reserved") {
      var names = dim.kind === "dict" ? table.dicts[dim.column] : table.reserved[dim.reserved];
      for (c = 0; c < names.length; c++) { keys.push(String(c)); }
      keys.push("-1");
      if (dim.kind === "reserved") { keys.push("-2"); }
    } else if (dim.kind === "tags") {
      for (c = 0; c < table.tagDict.length; c++) { keys.push(String(c)); }
      keys.push("-1");
    } else {
      var seen = Object.create(null);
      table.dicts.day.forEach(function (day) {
        if (!isDay(day)) { refuse("the day dictionary holds " + JSON.stringify(day) + ", which is not a day"); }
        var key = dim.unit === "day" ? day : (dim.unit === "week" ? weekOf(day) : monthOf(day));
        if (!seen[key]) { seen[key] = true; keys.push(key); }
      });
    }
    var list = keys.map(function (key) {
      return { key: key, label: reader.label(key), special: reader.special(key), sort: reader.sortText(key) };
    });
    list.sort(function (a, b) {
      if (a.special !== b.special) { return a.special ? 1 : -1; }
      if (a.sort !== b.sort) { return a.sort < b.sort ? -1 : 1; }
      return 0;
    });
    var byKey = Object.create(null);
    var byCode = Object.create(null);
    list.forEach(function (option, i) {
      option.code = time ? i : Number(option.key);
      byKey[option.key] = option;
      byCode[option.code] = option;
    });
    return { list: list, byKey: byKey, byCode: byCode };
  }

  /* Money: whole nano-dollars. Each row's figure (a USD float in the data document) is
   * rounded once to the nearest nano-dollar, and those integers are added exactly: a
   * Number while it stays below 2^52, then flushed into a BigInt, so a total never
   * drifts and never depends on the order of the rows. A single cost above 2^52
   * nano-dollars cannot be turned into a whole nano-dollar exactly: it is not added, it is
   * counted, and every figure that would need it says so instead of showing a number. */
  var NOT_EXACT = "cannot be added exactly";

  function moneyNew() { return { n: 0, big: BigInt(0), known: 0, notExact: 0 }; }

  function isExactCost(usd) {
    var nano = Math.round(usd * NANO_PER_USD);
    return isFinite(nano) && Math.abs(nano) <= HALF_SAFE;
  }

  function moneyAdd(m, usd) {
    if (!isExactCost(usd)) { m.notExact += 1; return; }
    var nano = Math.round(usd * NANO_PER_USD);
    m.known += 1;
    m.n += nano;
    if (m.n > HALF_SAFE || m.n < -HALF_SAFE) { m.big += BigInt(m.n); m.n = 0; }
  }

  function moneyNano(m) { return m.big + BigInt(m.n); }

  /* The page's one money figure: the sum of values[rows] (rows null: every row) as exact
   * nano-dollars (a decimal string, null when no row has a figure or one cannot be added
   * exactly), how many costs cannot be added exactly, and the same sum in USD (a Number made
   * from the nano-dollars, for chart heights and shares only; no text is made from it). */
  function moneyOver(values, rows) {
    var m = moneyNew();
    var n = rows === null ? values.length : rows.length;
    for (var k = 0; k < n; k++) {
      var v = values[rows === null ? k : rows[k]];
      if (v !== null) { moneyAdd(m, v); }
    }
    var nano = m.known && !m.notExact ? moneyNano(m) : null;
    return {
      nano: nano === null ? null : String(nano),
      not_exact: m.notExact,
      usd: nano === null ? null : Number(nano) / NANO_PER_USD
    };
  }

  var ZERO_MONEY = { nano: "0", not_exact: 0, usd: 0 };

  /* A nano-dollar count (BigInt) as dollars rounded half away from zero to cents of a cent. */
  function nanoToUsd4(nano) {
    var negative = nano < BigInt(0);
    var mag = negative ? -nano : nano;
    var q = (mag + BigInt(50000)) / BigInt(100000);
    var whole = q / BigInt(10000);
    var frac = String(q % BigInt(10000));
    while (frac.length < 4) { frac = "0" + frac; }
    return "$" + (negative && q !== BigInt(0) ? "-" : "") + String(whole) + "." + frac;
  }

  /* A nano-dollar count (BigInt) as dollars rounded half away from zero to the cent. */
  function nanoToUsd2(nano) {
    var negative = nano < BigInt(0);
    var mag = negative ? -nano : nano;
    var q = (mag + BigInt(5000000)) / BigInt(10000000);
    var whole = q / BigInt(100);
    var frac = String(q % BigInt(100));
    while (frac.length < 2) { frac = "0" + frac; }
    return "$" + (negative && q !== BigInt(0) ? "-" : "") + String(whole) + "." + frac;
  }

  /* How a figure is written. The page writes totals and headline figures to the cent
   * (PAGE_FORM) and the per-record and per-turn drill-down to four places (DETAIL_FORM), groups
   * every count by thousands (1,322,992) and writes "n/a" where there is no figure. A CSV keeps
   * its own form, unchanged (RAW_FORM): four places, counts as plain digits, "no figure". */
  var PAGE_FORM = { places: 2, raw: false };
  var DETAIL_FORM = { places: 4, raw: false };
  var RAW_FORM = { places: 4, raw: true };
  var NO_FIGURE = "n/a";
  /* Said once, in the Cost panel. */
  var NO_FIGURE_NOTE = "n/a means no record in the period has that kind of cost; it is not $0.00.";

  function noFigure(form) { return form && form.raw ? "no figure" : NO_FIGURE; }

  /* The page spells the basis "API-Equivalent"; a CSV keeps its column names as they always
   * were. This is the only column name the two spell differently apart from case. */
  var CSV_NAMES = { "API-Equivalent (USD)": "API-equivalent (USD)" };

  /* Title case for the page's own headings and column headers: the first letter of each word
   * is a capital, a word starting after a space, "(", "-" or "/". Nothing else changes, so
   * "API" and "USD" stay as they are. Never used on a record's value or on a CSV. */
  function titleCase(text) {
    return String(text).replace(/(^|[\s(\/-])([a-z])/g, function (m, before, letter) {
      return before + letter.toUpperCase();
    });
  }

  /* A column's name: in a CSV (RAW_FORM) as it always was, on the page in title case. */
  function columnName(text, form) {
    if (form && form.raw) {
      return Object.prototype.hasOwnProperty.call(CSV_NAMES, text) ? CSV_NAMES[text] : text;
    }
    return titleCase(text);
  }

  function nanoText(nano, form) { return (form || PAGE_FORM).places === 4 ? nanoToUsd4(nano) : nanoToUsd2(nano); }

  /* A count with its thousands grouped by commas; anything but a whole number as it is. */
  function grouped(value) {
    if (typeof value !== "number" || !isFinite(value) || Math.floor(value) !== value) { return String(value); }
    var digits = String(Math.abs(value));
    if (!/^\d+$/.test(digits)) { return String(value); }
    return (value < 0 ? "-" : "") + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function countIn(value, form) { return form && form.raw ? String(value) : grouped(value); }

  var BASE_KEYS = ["metered", "api_equivalent", "unstated"];

  function aggNew() {
    return {
      records: 0,
      money: { metered: moneyNew(), api_equivalent: moneyNew(), unstated: moneyNew(), estimate: moneyNew() },
      incomplete: { metered: 0, api_equivalent: 0, unstated: 0 },
      tokens: { input: 0, output: 0, cache_read: 0, cache_write: 0, reasoning: 0 },
      tokensUnsafe: {},
      unknown: 0, estLower: 0, notExactRecords: 0, allocated: 0, overShare: 0,
      turns: { sum: 0, known: 0 }, wall: { sum: 0, known: 0 },
      grade: { sum: 0, n: 0 }
    };
  }

  function sumColumns(table) {
    var cols = {};
    ["cost_metered", "cost_api_equivalent", "cost_unstated", "inc_metered", "inc_api_equivalent",
      "inc_unstated", "est_cost", "est_lower", "unknown", "turns", "wall_ms", "grade"].forEach(function (name) {
      cols[name] = column(table, name);
    });
    TOKEN_KINDS.forEach(function (kind) { cols["tok_" + kind] = column(table, "tok_" + kind); });
    BASE_KEYS.forEach(function (key) {
      cols["sh_add_" + key] = column(table, "sh_add_" + key);
      cols["sh_take_" + key] = column(table, "sh_take_" + key);
    });
    cols.sh_alloc = column(table, "sh_alloc");
    cols.sh_partial = column(table, "sh_partial");
    cols.sh_over = column(table, "sh_over");
    /* Turns are counted from turn records only (a row with a turn_index). A session record
     * states the turn count of its whole session, which its turn records already make up:
     * counted again it doubles them. A row with no turn_index counts its turns only when its
     * session holds no numbered turn at all (older records, or a harness that does not number
     * turns), where it is all there is. A row `alr turns` lists as `sub` (a child turn; the sub
     * column is the engine's own verdict, render.is_sub) is no turn of the session and is not
     * counted. The set is read over the whole table, so a period filter does not change which
     * rows count. */
    cols.turn_index = column(table, "turn_index");
    cols.session = column(table, "session");
    cols.sub = column(table, "sub");
    cols.numbered = {};
    for (var i = 0; i < table.n; i++) {
      if (cols.turn_index[i] !== null && cols.session[i] >= 0) { cols.numbered[cols.session[i]] = true; }
    }
    return cols;
  }

  function countsTurns(c, i) {
    if (c.sub[i] === 1) { return false; }
    return c.turn_index[i] !== null || c.session[i] < 0 || c.numbered[c.session[i]] !== true;
  }

  /* A share, in whole nano-dollars as the document holds it: added to (or, for a share taken,
   * subtracted from) one basis's money, exactly. One that is not a whole number within 2^52
   * cannot be added exactly and is counted as such, like a cost. An added share is a known
   * figure of the group (the engine counts it so); a share taken changes only the sum. */
  function isExactNano(nano) {
    return typeof nano === "number" && Math.floor(nano) === nano && Math.abs(nano) <= HALF_SAFE;
  }

  function moneyAddNano(m, nano, known) {
    if (!isExactNano(nano)) { m.notExact += 1; return; }
    if (known) { m.known += 1; }
    m.n += nano;
    if (m.n > HALF_SAFE || m.n < -HALF_SAFE) { m.big += BigInt(m.n); m.n = 0; }
  }

  /* The shares the engine moves on row i's tag rows and its reserved-key rows (sh_add_<basis>,
   * sh_take_<basis>). Only a group of a tag dimension or a reserved key reads them, exactly as
   * the engine's rows do; no other group and no total does, since a share is a breakdown of a
   * cost already counted. A row whose added share is an allocation (sh_alloc) is counted in
   * allocated; a row whose shares taken exceed its own cost (sh_over, decided by the engine), in overShare. reserved: the group
   * is a reserved key's, so a share that is a lower bound (sh_partial) makes its basis
   * incomplete there, as alr summary --by <key> marks it; a tag group reads it as before. */
  function aggShares(agg, c, i, reserved) {
    var notExact = false;
    var addedAny = false;
    var over = false;
    for (var k = 0; k < BASE_KEYS.length; k++) {
      var key = BASE_KEYS[k];
      var added = c["sh_add_" + key][i];
      var taken = c["sh_take_" + key][i];
      if (added !== null) {
        if (!isExactNano(added)) { notExact = true; }
        moneyAddNano(agg.money[key], added, true);
        addedAny = true;
        if (reserved === true && c.sh_partial[i] === 1) { agg.incomplete[key] += 1; }
      }
      if (taken !== null) {
        if (!isExactNano(taken)) { notExact = true; }
        moneyAddNano(agg.money[key], -taken, false);
      }
    }
    if (c.sh_over[i] === 1) { over = true; }
    if (notExact && !rowNotExact(c, i)) { agg.notExactRecords += 1; }
    if (addedAny && c.sh_alloc[i] === 1) { agg.allocated += 1; }
    if (over) { agg.overShare += 1; }
  }

  /* True when one of row i's costs cannot be added exactly. */
  function rowNotExact(c, i) {
    for (var k = 0; k < BASE_KEYS.length; k++) {
      var cost = c["cost_" + BASE_KEYS[k]][i];
      if (cost !== null && !isExactCost(cost)) { return true; }
    }
    return c.est_cost[i] !== null && !isExactCost(c.est_cost[i]);
  }

  function aggAdd(agg, c, i) {
    var k;
    agg.records += 1;
    if (rowNotExact(c, i)) { agg.notExactRecords += 1; }
    for (k = 0; k < BASE_KEYS.length; k++) {
      var key = BASE_KEYS[k];
      var cost = c["cost_" + key][i];
      if (cost !== null) { moneyAdd(agg.money[key], cost); }
      agg.incomplete[key] += c["inc_" + key][i];
    }
    if (c.est_cost[i] !== null) { moneyAdd(agg.money.estimate, c.est_cost[i]); }
    agg.estLower += c.est_lower[i];
    agg.unknown += c.unknown[i];
    for (k = 0; k < TOKEN_KINDS.length; k++) {
      var kind = TOKEN_KINDS[k];
      agg.tokens[kind] += c["tok_" + kind][i];
      if (agg.tokens[kind] > MAX_SAFE) { agg.tokensUnsafe[kind] = true; }
    }
    if (c.turns[i] !== null && countsTurns(c, i)) { agg.turns.sum += c.turns[i]; agg.turns.known += 1; }
    if (c.wall_ms[i] !== null) { agg.wall.sum += c.wall_ms[i]; agg.wall.known += 1; }
    if (c.grade[i] !== null) { agg.grade.sum += c.grade[i]; agg.grade.n += 1; }
  }

  /* One group's figures as plain data: money as a decimal string of nano-dollars, or null
   * when there is no figure or (not_exact > 0) a cost in it cannot be added exactly. */
  function summarize(agg) {
    var out = { records: agg.records, tokens: agg.tokens, tokens_unsafe: Object.keys(agg.tokensUnsafe).sort() };
    out.not_exact = {};
    MONEY_KEYS.forEach(function (key) {
      var m = agg.money[key];
      out[key] = m.known && !m.notExact ? String(moneyNano(m)) : null;
      out.not_exact[key] = m.notExact;
    });
    out.not_exact_records = agg.notExactRecords;
    out.complete = {};
    Object.keys(agg.incomplete).forEach(function (key) { out.complete[key] = agg.incomplete[key] === 0; });
    out.estimate_lower_bound = agg.estLower > 0;
    out.unknown = agg.unknown;
    out.allocated_shares = agg.allocated;
    out.over_share = agg.overShare;
    out.turns = agg.turns.known ? agg.turns.sum : null;
    out.wall_ms = agg.wall.known ? agg.wall.sum : null;
    out.graded = agg.grade.n;
    out.grade_sum = agg.grade.n ? agg.grade.sum : null;
    return out;
  }

  var MEASURES = [
    ["records", "Records"], ["metered", "Metered (USD)"], ["api_equivalent", "API-Equivalent (USD)"],
    ["unstated", "Unstated basis (USD)"], ["estimate", "Estimate (USD, list price)"],
    ["tokens_input", "Tokens: input"], ["tokens_output", "Tokens: output"],
    ["tokens_cache_read", "Tokens: cache read"], ["tokens_cache_write", "Tokens: cache write"],
    ["tokens_reasoning", "of which reasoning (part of output, not added)"],
    ["unknown", "Records with unknown cost"], ["turns", "Turns"], ["wall", "Wall time"],
    ["grade_mean", "Grade mean"], ["graded_share", "Graded share"]
  ];

  function measure(id) {
    for (var i = 0; i < MEASURES.length; i++) {
      if (MEASURES[i][0] === id) { return MEASURES[i]; }
    }
    return refuse("unknown measure " + String(id));
  }

  /* form: PAGE_FORM unless given (see PAGE_FORM). */
  function moneyText(s, key, form) {
    if (s.not_exact[key]) { return NOT_EXACT; }
    if (s[key] === null) { return noFigure(form); }
    var text = nanoText(BigInt(s[key]), form);
    if (key === "estimate") { return text + (s.estimate_lower_bound ? " (lower bound)" : ""); }
    return text + (s.complete[key] ? "" : " (incomplete)");
  }

  function tokenText(s, kind, form) {
    return s.tokens_unsafe.indexOf(kind) >= 0 ? "not exact (over 9007199254740991)" : countIn(s.tokens[kind], form);
  }

  function wallText(ms, form) {
    if (ms === null) { return noFigure(form); }
    var rest = String(ms % 1000);
    while (rest.length < 3) { rest = "0" + rest; }
    return String(Math.floor(ms / 1000)) + "." + rest + " s";
  }

  /* The text of one measure for one group's figures, in form (PAGE_FORM unless given). */
  function measureText(id, s, form) {
    if (id === "records") { return countIn(s.records, form); }
    if (MONEY_KEYS.indexOf(id) >= 0) { return moneyText(s, id, form); }
    if (id.indexOf("tokens_") === 0) { return tokenText(s, id.slice(7), form); }
    if (id === "unknown") { return countIn(s.unknown, form); }
    if (id === "turns") { return s.turns === null ? noFigure(form) : countIn(s.turns, form); }
    if (id === "wall") { return wallText(s.wall_ms, form); }
    if (id === "grade_mean") { return s.graded ? (s.grade_sum / s.graded).toFixed(2) : noFigure(form); }
    if (id === "graded_share") { return s.records ? (100 * s.graded / s.records).toFixed(1) + "%" : "no records"; }
    return refuse("unknown measure " + id);
  }

  /* The rows of a table that a configuration selects, as indexes into the table. */
  function selectedRows(table, config) {
    var range = periodRange(config.period);
    if (range.error) { refuse(range.error); }
    var days = column(table, "day");
    var names = table.dicts.day;
    var synthetic = column(table, "synthetic");
    var checks = Object.keys(config.filters).map(function (id) {
      var wanted = Object.create(null);
      config.filters[id].forEach(function (key) { wanted[key] = true; });
      return { reader: dimensionReader(table, dimension(id)), wanted: wanted };
    });
    var rows = [];
    var left = 0;
    for (var i = 0; i < table.n; i++) {
      if (range.from !== null) {
        var d = names[days[i]];
        if (!(d >= range.from && d <= range.to)) { continue; }
      }
      if (!checks.every(function (check) { return check.reader.keys(i).some(function (key) { return check.wanted[key] === true; }); })) {
        continue;
      }
      if (synthetic[i] && !config.includeSynthetic) { left += 1; continue; }
      rows.push(i);
    }
    return { list: rows, left: left, range: range };
  }

  /* A filter keeps the rows that have, in a dimension, at least one of the listed group keys
   * (a key is what the dimension's reader gives for a row). No keys listed, no filter. */
  function normalizeFilters(asked) {
    var out = {};
    if (asked === undefined || asked === null) { return out; }
    if (typeof asked !== "object" || Array.isArray(asked)) { refuse("filters are an object of dimension to keys"); }
    Object.keys(asked).forEach(function (id) {
      dimension(id);
      var keys = asked[id];
      if (!Array.isArray(keys) || keys.some(function (k) { return typeof k !== "string"; })) {
        refuse("the filter on " + id + " is a list of keys");
      }
      if (keys.length) { out[id] = keys.slice(); }
    });
    return out;
  }

  function normalize(config) {
    var spec = config || {};
    var rows = spec.down === undefined ? ["project"] : spec.down;
    if (!Array.isArray(rows) || rows.length < 1 || rows.length > 2) { refuse("a pivot has one or two row dimensions"); }
    var across = spec.across === undefined || spec.across === null ? null : spec.across;
    var used = rows.concat(across === null ? [] : [across]);
    used.forEach(function (id, i) {
      dimension(id);
      if (used.indexOf(id) !== i) { refuse("dimension " + id + " is used twice"); }
    });
    var which = spec.measure === undefined ? "records" : spec.measure;
    measure(which);
    return {
      down: rows.slice(), across: across, measure: which,
      period: spec.period || { mode: "all" },
      includeSynthetic: spec.includeSynthetic === true,
      filters: normalizeFilters(spec.filters)
    };
  }

  function compareKeys(readers, a, b) {
    var pa = a.split(KEY_SEP);
    var pb = b.split(KEY_SEP);
    for (var i = 0; i < pa.length; i++) {
      var r = readers[i];
      var sa = r.special(pa[i]);
      var sb = r.special(pb[i]);
      if (sa !== sb) { return sa ? 1 : -1; }
      var ta = sa ? pa[i] : r.sortText(pa[i]);
      var tb = sb ? pb[i] : r.sortText(pb[i]);
      if (ta !== tb) { return ta < tb ? -1 : 1; }
    }
    return 0;
  }

  /* Group the selected rows by one or two row dimensions and an optional column dimension.
   * A row total is the sum over the row's own records: for a tag dimension a record is in
   * each of its tags, so such totals can overlap and a row's cells need not add up to it. */
  function pivot(table, config) {
    var cfg = normalize(config);
    var picked = selectedRows(table, cfg);
    var c = sumColumns(table);
    var rowReaders = cfg.down.map(function (id) { return dimensionReader(table, dimension(id)); });
    var colReader = cfg.across === null ? null : dimensionReader(table, dimension(cfg.across));
    /* A group whose key includes the tag dimension or a reserved key reads the shares, as the
     * engine's tag and reserved-key rows do. The grand total and every other group never do. */
    var downTags = cfg.down.some(readsShares);
    var acrossTags = cfg.across !== null && readsShares(cfg.across);
    /* A group whose key includes a reserved key marks a partial share a lower bound. */
    var downReserved = cfg.down.some(isReservedDimension);
    var acrossReserved = cfg.across !== null && isReservedDimension(cfg.across);
    var groups = new Map();
    var colTotals = new Map();
    var total = aggNew();
    picked.list.forEach(function (i) {
      aggAdd(total, c, i);
      var rowKeys = null;
      rowReaders.forEach(function (reader) {
        var held = reader.keys(i);
        if (rowKeys === null) { rowKeys = held; return; }
        var next = [];
        rowKeys.forEach(function (prefix) {
          held.forEach(function (key) { next.push(prefix + KEY_SEP + key); });
        });
        rowKeys = next;
      });
      var colKeys = colReader === null ? [] : colReader.keys(i);
      colKeys.forEach(function (ck) {
        if (!colTotals.has(ck)) { colTotals.set(ck, aggNew()); }
        aggAdd(colTotals.get(ck), c, i);
        if (acrossTags) { aggShares(colTotals.get(ck), c, i, acrossReserved); }
      });
      rowKeys.forEach(function (rk) {
        if (!groups.has(rk)) { groups.set(rk, { total: aggNew(), cells: new Map() }); }
        var g = groups.get(rk);
        aggAdd(g.total, c, i);
        if (downTags) { aggShares(g.total, c, i, downReserved); }
        colKeys.forEach(function (ck) {
          if (!g.cells.has(ck)) { g.cells.set(ck, aggNew()); }
          aggAdd(g.cells.get(ck), c, i);
          if (downTags || acrossTags) { aggShares(g.cells.get(ck), c, i, downReserved || acrossReserved); }
        });
      });
    });
    var rowKeyList = Array.from(groups.keys()).sort(function (a, b) { return compareKeys(rowReaders, a, b); });
    var colKeyList = Array.from(colTotals.keys()).sort(function (a, b) { return compareKeys([colReader], a, b); });
    return {
      config: cfg,
      range: picked.range,
      synthetic_left_out: picked.left,
      records: picked.list.length,
      cols: colKeyList.map(function (key) { return { key: key, label: colReader.label(key), figures: summarize(colTotals.get(key)) }; }),
      lines: rowKeyList.map(function (key) {
        var parts = key.split(KEY_SEP);
        var g = groups.get(key);
        return {
          keys: parts,
          labels: parts.map(function (part, i) { return rowReaders[i].label(part); }),
          figures: summarize(g.total),
          cells: colKeyList.map(function (ck) { return g.cells.has(ck) ? summarize(g.cells.get(ck)) : null; })
        };
      }),
      total: summarize(total)
    };
  }

  /* ---- the table a pivot shows, and the CSV of exactly that table ---- */

  function pivotTable(result, form) {
    var cfg = result.config;
    /* The row dimensions' names are column names (columnName); the column dimension's values
     * are the records' own and are shown as they are. */
    var lead = cfg.down.map(function (id) { return columnName(dimension(id).label, form); });
    var headers;
    var rows;
    function blanks() { return lead.slice(1).map(function () { return ""; }); }
    if (cfg.across === null) {
      headers = lead.concat(MEASURES.map(function (m) { return columnName(m[1], form); }));
      rows = result.lines.map(function (r) {
        return r.labels.concat(MEASURES.map(function (m) { return measureText(m[0], r.figures, form); }));
      });
      rows.push([TOTAL_LABEL].concat(blanks(), MEASURES.map(function (m) { return measureText(m[0], result.total, form); })));
    } else {
      headers = lead.concat(result.cols.map(function (c) { return c.label; }), [columnName(TOTAL_LABEL, form)]);
      rows = result.lines.map(function (r) {
        return r.labels.concat(
          r.cells.map(function (cell) { return cell === null ? "" : measureText(cfg.measure, cell, form); }),
          [measureText(cfg.measure, r.figures, form)]);
      });
      rows.push([TOTAL_LABEL].concat(blanks(),
        result.cols.map(function (c) { return measureText(cfg.measure, c.figures, form); }),
        [measureText(cfg.measure, result.total, form)]));
    }
    return { headers: headers, body: rows, numericFrom: lead.length };
  }

  /* CSV (RFC 4180): fields with a comma, a quote or a line break are quoted, quotes doubled,
   * lines end in CRLF. A field that begins with a tab, a carriage return or a line feed, or
   * whose first character after any leading white space is = + - @ |, or one of the
   * full-width forms of = + - @ (U+FF1D U+FF0B U+FF0D U+FF20), is written with a single quote
   * in front so a spreadsheet reads it as text (the journal export's rule, viewer/journal.py).
   * White space is \s as JavaScript defines it: the space, tab, line breaks, NBSP, U+3000 and
   * every other Unicode space separator, and U+FEFF. */
  var FORMULA_START = /^(?:[\t\r\n]|\s*[=+\-@|\uFF1D\uFF0B\uFF0D\uFF20])/;

  function csvField(text) {
    var value = String(text);
    if (FORMULA_START.test(value)) { value = "'" + value; }
    if (/[",\r\n]/.test(value)) { value = "\"" + value.replace(/"/g, "\"\"") + "\""; }
    return value;
  }

  function toCsv(model) {
    return [model.headers].concat(model.body).map(function (row) {
      return row.map(csvField).join(",");
    }).join("\r\n") + "\r\n";
  }

  /* The table the page shows (PAGE_FORM) and, from the same figures, the CSV's own table
   * (csvTable, RAW_FORM: the CSV is written as it always was). */
  function breakdown(table, config) {
    var result = pivot(table, config);
    var model = pivotTable(result, PAGE_FORM);
    var raw = pivotTable(result, RAW_FORM);
    return { result: result, table: model, csvTable: raw, csv: toCsv(raw) };
  }

  /* ---- drawing: DOM text APIs only ---- */

  function el(tag, text, className) {
    var node = document.createElement(tag);
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    if (className) { node.className = className; }
    return node;
  }

  function cell(tag, text, numeric) {
    return el(tag, text, numeric ? "num" : "");
  }

  /* The text of a total (moneyOver's shape): to the cent, as every total on the page. */
  function usd(money) {
    if (money.not_exact) { return NOT_EXACT; }
    return money.nano === null ? NO_FIGURE : nanoToUsd2(BigInt(money.nano));
  }

  /* A count on the page: its thousands grouped (1,322,992). */
  function count(value) {
    return grouped(value);
  }

  /* A column kept on one line (class nowrap): the stylesheet lets a cell break anywhere, which
   * splits a short word such as "accepted" in a narrow column. nowrap: column indexes, or none. */
  function markNoWrap(node, nowrap, i) {
    if (nowrap && nowrap.indexOf(i) >= 0) { node.className = node.className ? node.className + " nowrap" : "nowrap"; }
    return node;
  }

  function table(headers, rows, numericFrom, nowrap) {
    var t = el("table");
    var head = el("tr");
    headers.forEach(function (h, i) { head.appendChild(markNoWrap(cell("th", h, i >= numericFrom), nowrap, i)); });
    t.appendChild(head);
    rows.forEach(function (row) {
      var tr = el("tr");
      row.forEach(function (text, i) {
        tr.appendChild(markNoWrap(cell(i === 0 ? "th" : "td", text, i >= numericFrom), nowrap, i));
      });
      t.appendChild(tr);
    });
    return t;
  }

  /* ---- two rows, the ONE implementation of a table that nests its other figures ----
   * Every table drawn in two rows is drawn here (twoRowTable); no other code makes a row's +/-
   * button or sets its aria-expanded. The primary columns stay in the row; every other cell keeps
   * its place in the row (data-more, hidden by the hidden attribute) and is repeated, as a "name: value"
   * pair, in a second row under it that the row's +/- button opens. The button's name is fixed
   * words (ROW_MORE or ROW_FEWER), never a record's value. One "Expand all" / "Collapse all" button
   * before the table opens or closes every second row. narrow: the second rows are used only at
   * phone width (the stylesheet's 40rem query); a wider screen keeps the full table. */
  var ROW_MORE = "Show more figures";
  var ROW_FEWER = "Show fewer figures";
  var BREAKDOWN_PRIMARY = ["records", "metered", "estimate", "turns", "grade_mean"];
  var PHONE_WIDTH = "(max-width: 40rem)";
  var EXPAND_ALL = "Expand all";
  var COLLAPSE_ALL = "Collapse all";

  /* The indexes of the columns that stay in the row: the first lead columns, then each of ids
   * (the columns after them, in order) that keep holds. */
  function primaryColumns(lead, ids, keep) {
    var out = [];
    for (var i = 0; i < lead; i++) { out.push(i); }
    ids.forEach(function (id, j) { if (keep.indexOf(id) >= 0) { out.push(lead + j); } });
    return out;
  }

  /* model: { headers, body (rows of text), numericFrom }; primary: the column indexes kept in the
   * row (primaryColumns); firstText(r, text): what the first cell of body row r holds after its
   * button (a node; text by default); rows (optional), the body rows drawn (all when absent). */
  function twoRowTable(model, primary, narrow, firstText, rows) {
    var t = el("table", null, narrow ? "tworow-narrow" : "tworow");
    var more = [];
    var head = el("tr");
    model.headers.forEach(function (h, i) {
      var th = markNoWrap(cell("th", h, i >= model.numericFrom), model.nowrap, i);
      if (primary.indexOf(i) < 0) { th.setAttribute("data-more", "1"); more.push(th); }
      head.appendChild(th);
    });
    t.appendChild(head);
    var opened = [];
    function setOpen(entry, on) {
      entry.open = on;
      entry.detail.hidden = !on || !twoRows();
      entry.button.textContent = on ? "\u2212" : "+";
      entry.button.setAttribute("aria-expanded", on ? "true" : "false");
      entry.button.setAttribute("aria-label", on ? ROW_FEWER : ROW_MORE);
    }
    model.body.forEach(function (row, r) {
      if (rows && rows.indexOf(r) < 0) { return; }
      var tr = el("tr");
      var pairs = el("dl", null, "detail");
      var button = el("button", null, "expander");
      button.setAttribute("type", "button");
      button.setAttribute("data-ctl", "row-more");
      row.forEach(function (text, i) {
        var c;
        if (i === 0) {
          c = cell("th", "", false);
          c.appendChild(button);
          c.appendChild(firstText ? firstText(r, text) : document.createTextNode(String(text)));
        } else {
          c = markNoWrap(cell("td", text, i >= model.numericFrom), model.nowrap, i);
        }
        if (primary.indexOf(i) < 0) {
          c.setAttribute("data-more", "1");
          more.push(c);
          pairs.appendChild(el("dt", model.headers[i]));
          pairs.appendChild(el("dd", text));
        }
        tr.appendChild(c);
      });
      t.appendChild(tr);
      var detail = el("tr", null, "detailrow");
      var holder = el("td");
      holder.colSpan = primary.length;
      holder.appendChild(pairs);
      detail.appendChild(holder);
      t.appendChild(detail);
      var entry = { button: button, detail: detail, open: false };
      button.addEventListener("click", function () { setOpen(entry, !entry.open); });
      opened.push(entry);
    });
    var all = el("button", EXPAND_ALL, "expandall");
    all.setAttribute("type", "button");
    all.setAttribute("data-ctl", "expand-all");
    all.addEventListener("click", function () {
      var on = all.textContent === EXPAND_ALL;
      opened.forEach(function (entry) { setOpen(entry, on); });
      all.textContent = on ? COLLAPSE_ALL : EXPAND_ALL;
    });
    /* Two rows always, or (narrow) only while the phone-width query matches; with no query to
     * read, a narrow table stays whole. */
    var phone = narrow ? phoneQuery() : null;
    function twoRows() { return !narrow || (phone !== null && phone.matches === true); }
    function layout() {
      var on = twoRows();
      more.forEach(function (c) { c.hidden = on; });
      opened.forEach(function (entry) { entry.button.hidden = !on; setOpen(entry, entry.open); });
      all.hidden = !on;
    }
    layout();
    if (phone !== null) {
      try {
        window.matchMedia(PHONE_WIDTH).addEventListener("change", layout);
      } catch (refusal) {
        /* the layout drawn stays */
      }
    }
    return { table: t, all: all };
  }

  /* The phone-width query (the stylesheet's 40rem), or null when the page cannot read one. */
  function phoneQuery() {
    try {
      if (typeof window !== "undefined" && window && typeof window.matchMedia === "function") {
        return window.matchMedia(PHONE_WIDTH);
      }
    } catch (refusal) {
      /* no query: the table stays whole */
    }
    return null;
  }

  /* An RFC 3339 instant for people: its date and its time to the second, then its zone
   * named ("YYYY-MM-DD HH:MM:SS UTC-06:00", or "... UTC" for UTC). Any other value is
   * returned as it is, for the caller to show as it shows anything else. */
  var INSTANT = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})$/;

  function zonedInstant(value) {
    var m = typeof value === "string" ? INSTANT.exec(value) : null;
    if (!m) { return value; }
    return m[1] + " " + m[2] + " " + (m[3] === "Z" || m[3] === "+00:00" ? "UTC" : "UTC" + m[3]);
  }

  /* The synthetic records the loaded files hold: those the build left out (the health count) and
   * the rows flagged synthetic (a build that included them). No alr adapter writes one; only a
   * library caller, test data or demo data does. any is false when there are none, and then the
   * page says nothing about synthetic records anywhere. */
  function syntheticHeld(table, doc) {
    var counts = plainObject(plainObject(doc && doc.health).counts);
    var left = typeof counts.synthetic_left_out === "number" && counts.synthetic_left_out > 0 ? counts.synthetic_left_out : 0;
    var flags = Object.prototype.hasOwnProperty.call(table.cols, "synthetic") ? table.cols.synthetic : [];
    var rows = 0;
    for (var i = 0; i < flags.length; i++) { if (flags[i]) { rows += 1; } }
    return { left: left, flagged: rows, any: left > 0 || rows > 0 };
  }

  /* The header: a top line (the logo, the title and the light/dark button), then three facts (the project tags used, each input's path and when the
   * page was generated). The four kinds of cost are named in Cost. Everything else about the build
   * is in Build Details, once. The title's prefix
   * is left out under 40rem (dashboard.css), so a phone reads "Dashboard". */
  function header(app, doc) {
    var h = doc.header || {};
    var bar = el("header", null, "topbar");
    var logo = pageLogo();
    if (logo !== null) { bar.appendChild(logo); }
    var title = el("h1");
    title.setAttribute("id", TOP_ID);
    title.appendChild(el("span", "Agent Labor Record - ", "title-prefix"));
    title.appendChild(document.createTextNode("Dashboard"));
    bar.appendChild(title);
    bar.appendChild(themeButton());
    app.appendChild(bar);
    var list = el("dl", null, "meta");
    function pair(label, value) {
      list.appendChild(el("dt", label));
      list.appendChild(el("dd", value));
    }
    pair("Projects", plainList(plainObject(doc.reserved_dicts).project));
    /* An entry that is not an object (null included) is said to be so; it never stops the page. */
    (Array.isArray(h.inputs) ? h.inputs : []).forEach(function (input) {
      if (input === null || typeof input !== "object" || Array.isArray(input)) {
        pair("Input", "not a plain value");
        return;
      }
      pair("Input", plainValue(input.path));
    });
    pair("Generated At", zonedInstant(h.generated_at));
    app.appendChild(list);
  }

  /* The key that signed the price book in use, as alr prices show names it: its id (a hash of
   * the public key, never the key) and, for an organization key, its configured name. Every
   * value is the document's, shown as text; a value of the wrong type is said to be so. */
  function signingKeyText(book) {
    var id = plainValue(book.signing_key_id);
    switch (book.signing_key_kind) {
      case "built_in": return id + ", the built-in key";
      case "organization":
        return id + (typeof book.signing_key_name === "string"
          ? ", the organization key " + book.signing_key_name : ", an organization key");
      case "unsigned": return "unsigned (a --price-book file is used without a signature check)";
      case "not_verified": return "not verified (its signature could not be checked again)";
      default: return NOT_STATED;
    }
  }

  /* A sha256 cut to its first 12 hex digits, for a line that names the book briefly. */
  function shortSha(value) {
    return typeof value === "string" && /^[0-9a-f]{64}$/.test(value) ? value.slice(0, 12) + "..." : plainValue(value);
  }

  /* Build Details: a native disclosure, closed by default, directly below the header. It holds
   * the build's facts and the price book in use (buildDetailsModel), the document's record
   * counts and each input with its sha256 and size; every value is shown as text. */
  function buildDetails(app, doc) {
    var box = el("details");
    box.appendChild(el("summary", "Build Details"));
    var model;
    try {
      model = buildDetailsModel(doc);
    } catch (refusal) {
      box.appendChild(el("p", "Build Details cannot be shown: " + refusal.message, "bad"));
      app.appendChild(box);
      return null;
    }
    var list = el("dl", null, "meta");
    model.facts.forEach(function (fact) {
      list.appendChild(el("dt", fact[0]));
      list.appendChild(el("dd", fact[1]));
    });
    box.appendChild(list);
    box.appendChild(el("h3", "Record Counts"));
    box.appendChild(tableWrap("Build Details: record counts",
      { headers: ["Count", "Value"], body: model.counts, numericFrom: 1 }));
    box.appendChild(el("h3", "Inputs"));
    if (model.inputs === null) {
      box.appendChild(el("p", "The document does not list its inputs.", "bad"));
    } else {
      box.appendChild(tableWrap("Build Details: inputs",
        { headers: ["Path", "SHA-256", "Bytes"], body: model.inputs, numericFrom: 2 }));
    }
    app.appendChild(box);
    return model;
  }

  /* The headline row that names the book an estimate was priced from: format and as-of date,
   * short sha256 and signing key; an estimate is a list price, not a bill. */
  function pricedFromText(header) {
    var held = header && header.price_book;
    if (!held) { return "no price book"; }
    var book = plainObject(held);
    return plainValue(book.format) + " as of " + plainValue(book.as_of) + ", sha256 " + shortSha(book.sha256) +
      ", signing key " + signingKeyText(book) + " (list price, not a bill)";
  }

  /* Under the totals: this row's count (bk_<basis>) is each record's own booking, never a turn's
   * share, while Cost's row (bookedWithShares) also counts the turns holding a share. */
  var TOTALS_BOOKED_NOTE = "Records booked on this basis counts each record once, on its own booking only, " +
    "not by turn shares, so it can differ from the same row under Cost, which also counts a turn that " +
    "holds a share of its session's cost.";

  function totalsSection(app, t) {
    app.appendChild(sectionHeading("Totals By Basis (Whole Input, No Period)", "totals"));
    var headers = ["", "Metered", "API-Equivalent", "Unstated Basis", "Estimate"];
    var b = t.bases;
    var rows = [
      ["Cost (USD)", usd(b.metered.money), usd(b.api_equivalent.money), usd(b.unstated.money), usd(t.estimate.money)],
      ["Records booked on this basis", count(b.metered.records), count(b.api_equivalent.records),
        count(b.unstated.records), count(t.estimate.records)],
      ["Complete", b.metered.complete ? "yes" : "no", b.api_equivalent.complete ? "yes" : "no",
        b.unstated.complete ? "yes" : "no", t.estimate.lower_bound ? "lower bound" : "-"]
    ];
    app.appendChild(table(headers, rows, 1));
    notesBelow(app, [el("p", TOTALS_BOOKED_NOTE, "note")]);
    app.appendChild(sectionHeading("Counts", "counts"));
    var counts = [
      ["Records", count(t.records)], ["Requests", count(t.requests)],
      ["Included in a parent", count(t.included)], ["Unknown cost", count(t.unknown)],
      ["Unpriced", count(t.estimate.unpriced)]
    ];
    TOKEN_KINDS.forEach(function (kind) {
      counts.push(["Tokens: " + kind + (kind === "reasoning" ? " (part of output)" : ""), count(t.tokens[kind])]);
    });
    app.appendChild(table(["", "Count"], counts, 1));
  }

  /* How many records (the whole input) hold a cost that cannot be added exactly. */
  function notExactRecords(table) {
    var c = sumColumns(table);
    var found = 0;
    for (var i = 0; i < table.n; i++) { if (rowNotExact(c, i)) { found += 1; } }
    return found;
  }

  /* A dollars figure the data document already holds, per basis, never summed: a total, so
   * written as every total is: whole nano-dollars, then to the cent. */
  function healthUsd(figure) {
    if (!figure || figure.cost_usd === null || figure.cost_usd === undefined) { return NO_FIGURE; }
    if (!isExactCost(figure.cost_usd)) { return NOT_EXACT; }
    var text = nanoToUsd2(BigInt(Math.round(figure.cost_usd * NANO_PER_USD)));
    return text + (figure.complete === false ? " (incomplete)" : "");
  }

  /* One item's dollars as three cells, in basis order. A missing basis is no figure. */
  function basisCells(byBasis) {
    var held = byBasis || {};
    return BASES.map(function (pair) {
      var name = pair[0] === "api_equivalent" ? "api-equivalent" : pair[0];
      return healthUsd(held[name]);
    });
  }

  /* Spend at stake, used only to order: the known dollars, per basis, added for the
   * comparison and never shown as one number. An item with no known dollar sorts last
   * among the dollar items, and a count-only item sorts after every dollar item. */
  function stakeOf(byBasis) {
    var stake = 0;
    var known = false;
    BASES.forEach(function (pair) {
      var name = pair[0] === "api_equivalent" ? "api-equivalent" : pair[0];
      var fig = byBasis && byBasis[name];
      if (fig && fig.cost_usd !== null && fig.cost_usd !== undefined && isExactCost(fig.cost_usd)) {
        stake += fig.cost_usd;
        known = true;
      }
    });
    return known ? stake : 0;
  }

  /* The Data Health screen's items, in the order the screen shows them: spend at stake,
   * then the item's own order. Each is the document's own count and dollars. An item the
   * document does not carry is not here. An item a Trust line links to carries target: the
   * row's own id, one of this script's fixed words (never a record's value). */
  function healthItems(health) {
    var counts = health.counts || {};
    var spend = health.spend || {};
    var items = [
      { label: "Untagged spend (no project)", count: counts.rows_without_project, by_basis: spend.untagged, order: 0,
        target: "health-untagged" },
      { label: "Partial cost", count: counts.rows_cost_is_partial, by_basis: spend.cost_is_partial, order: 1,
        target: "health-partial" },
      { label: "Unknown cost", count: counts.rows_unknown_cost, by_basis: spend.unknown_cost, order: 2 },
      { label: "Unknown basis", count: counts.rows_unstated_basis, by_basis: spend.unknown_basis, order: 3 }
    ];
    Object.keys(spend.ambiguous_reserved || {}).forEach(function (key) {
      var n = counts["rows_ambiguous_" + key];
      if (!(n > 0)) { return; }
      items.push({
        label: "Ambiguous reserved key: " + String(key),
        count: n,
        by_basis: spend.ambiguous_reserved[key],
        order: 4
      });
    });
    /* A configured required key some record lacks: the document's own count and dollars. A key
     * no record lacks is not in the list, and no configured key is no list at all. The key is
     * a configuration string; it only ever reaches the page as a text node (el/cell). */
    (health.required_tags_missing || []).forEach(function (m) {
      if (!(m.records > 0)) { return; }
      items.push({
        label: "Spend missing " + String(m.key) + ":",
        count: m.records,
        by_basis: m.by_basis,
        order: 5
      });
    });
    items.push({ label: "Problem lines from loading", count: counts.problems, by_basis: null, order: 6, count_only: true,
      target: "health-problems" });
    items.sort(function (a, b) {
      var as = a.count_only ? -1 : stakeOf(a.by_basis);
      var bs = b.count_only ? -1 : stakeOf(b.by_basis);
      if (as !== bs) { return bs - as; }
      return a.order - b.order;
    });
    return items;
  }

  /* The one line that names synthetic records, when the loaded files hold some: that the build
   * left some out (their count is the check table's synthetic_left_out row, never repeated here)
   * and how many the Breakdown and Sessions leave out until they are included, with a link to each
   * toggle. The Session drill-down leaves them out too unless its address carries the include flag
   * (a link from Sessions carries the Sessions switch; Data Health's untagged-session links never
   * do); the Overview, Quality and the totals count them. Nothing when there are none. */
  function syntheticLine(held) {
    if (!held || !held.any) { return null; }
    var p = el("p", null, "note");
    p.setAttribute("id", "health-synthetic");
    var parts = [];
    if (held.left > 0) { parts.push("some left out when this dashboard was built (synthetic_left_out above)"); }
    if (held.flagged > 0) { parts.push(count(held.flagged) + " in this build, left out of the Breakdown and Sessions until you include them"); }
    p.appendChild(el("span", "Synthetic records (test or demo data; no alr adapter writes them): " +
      parts.join("; ") + "."));
    if (held.flagged > 0) {
      p.appendChild(el("span", " Include them: "));
      p.appendChild(anchor("in the Breakdown", "breakdown-synthetic"));
      p.appendChild(el("span", ", "));
      p.appendChild(anchor("in Sessions", "sessions-synthetic"));
      p.appendChild(el("span", "."));
    }
    return p;
  }

  /* Data Health's "Incomplete cost" row: the records the Trust complete-cost line leaves out, in
   * the Overview's period (its Trust figures: the same count) and in the whole input, with each
   * kind's count in the period under them. period is the Overview's last Trust figures, null
   * while its period is refused (no period to count in); the cells are drawn once Data Health is. */
  var incompleteRow = { period: null, all: null, count: null, note: null };

  function incompleteRowText() {
    var row = incompleteRow;
    if (row.count === null) { return; }
    var p = row.period;
    row.count.textContent = (p === null ? "no valid period" : count(p.incomplete_records) + " in this period") +
      " \u00b7 " + count(row.all.records) + " in all records";
    row.note.textContent = p === null ? "" : INCOMPLETE_KINDS.map(function (kind, j) {
      return kind[1] + " " + count(p.incomplete_kinds[j]);
    }).join(" \u00b7 ") + " (each record counted once)";
    row.note.hidden = p === null;
    row.count.appendChild(row.note);
  }

  /* trust: the Overview's Trust figures for its period now, or null when the period is refused. */
  function incompleteShown(trust) {
    incompleteRow.period = trust;
    incompleteRowText();
  }

  /* The row itself: the label, the count with its kinds under it, and the three money cells empty
   * (an incomplete record's dollars are a minimum or not known; "Partial cost" and "Unknown cost"
   * carry the dollars there are, so they are not repeated here). all: incompleteCounts of the
   * whole input. The Trust complete-cost line links to it: its fixed id, and the ways back. */
  function incompleteCostRow(all) {
    var tr = el("tr");
    tr.setAttribute("id", "health-incomplete");
    var label = cell("th", "Incomplete cost", false);
    label.appendChild(rowBackLinks());
    tr.appendChild(label);
    var countCell = cell("td", null, true);
    tr.appendChild(countCell);
    ["", "", ""].forEach(function (text) { tr.appendChild(cell("td", text, true)); });
    incompleteRow.all = all;
    incompleteRow.count = countCell;
    incompleteRow.note = el("div", null, "note");
    incompleteRowText();
    return tr;
  }

  function healthSection(app, health, notExact, synthetic, incompleteAll) {
    app.appendChild(sectionHeading("Data Health", "health"));
    app.appendChild(trustBackLink());
    var items = healthItems(health);
    /* A row a Trust line links to has its fixed id, and its label cell carries the ways back. */
    var itemTable = table(["Item", "Count", "Metered", "API-Equivalent", "Unstated Basis"], [], 1);
    /* "Incomplete cost" comes first, before the items ordered by money at stake. */
    itemTable.appendChild(incompleteCostRow(incompleteAll));
    items.forEach(function (item) {
      var dollars = item.count_only ? ["", "", ""] : basisCells(item.by_basis);
      var tr = el("tr");
      var label = cell("th", item.label, false);
      if (item.target !== undefined) {
        tr.setAttribute("id", item.target);
        label.appendChild(rowBackLinks());
      }
      tr.appendChild(label);
      [count(item.count)].concat(dollars).forEach(function (text) { tr.appendChild(cell("td", text, true)); });
      itemTable.appendChild(tr);
    });
    app.appendChild(itemTable);
    var problems = health.problems || [];
    /* The not-exact line is said only when there is one: with none, nothing needs saying. */
    notesBelow(app, [el("p", "Biggest money at stake first. A figure marked (incomplete) is a minimum.", "note"),
    notExact ? el("p", count(notExact) + " record(s) with a cost that " + NOT_EXACT +
      " (above " + String(HALF_SAFE) + " nano-dollars); the figures that would add one say so.", "bad") : null,
    health.session_events ? el("p", health.session_events, "note") : null]);
    var counts = health.counts || {};
    var named = synthetic && synthetic.any;
    var checks = Object.keys(counts).filter(function (key) { return named || key !== "synthetic_left_out"; })
      .map(function (key) { return [key, count(counts[key])]; });
    app.appendChild(table(["Check", "Count"], checks, 1));
    notesBelow(app, [syntheticLine(synthetic)]);
    /* The problem count is the lead-in of its own list, drawn right before it. */
    app.appendChild(problems.length ? el("p", count(problems.length) + " problem line(s) from loading.", "bad")
      : el("p", "Every line of the records file was read.", "note"));
    if (problems.length) {
      var ul = el("ul");
      problems.forEach(function (p) { ul.appendChild(el("li", String(p.source) + ": " + String(p.reason))); });
      app.appendChild(ul);
    }
    var sessions = health.untagged_sessions || [];
    if (sessions.length) {
      app.appendChild(el("h3", "Sessions Contributing To Untagged Spend"));
      var listed = el("table");
      var head = el("tr");
      ["Session", "Records", "Metered", "API-Equivalent", "Unstated Basis"].forEach(function (h, i) {
        head.appendChild(cell("th", h, i >= 1));
      });
      listed.appendChild(head);
      sessions.forEach(function (s) {
        var tr = el("tr");
        var name = cell("th", "");
        var shown = s.session === null || s.session === undefined ? "(no session)" : valueText(s.session);
        if (typeof s.session_index === "number") {
          name.appendChild(drillLink(s.session_index, false, shown));
        } else {
          name.textContent = shown;
        }
        tr.appendChild(name);
        [count(s.records)].concat(basisCells(s.by_basis)).forEach(function (text) {
          tr.appendChild(cell("td", text, true));
        });
        listed.appendChild(tr);
      });
      app.appendChild(listed);
    }
    function listing(title, items, line) {
      if (!items || !items.length) { return; }
      app.appendChild(sectionHeading(title));
      var list = el("ul");
      items.forEach(function (item) { list.appendChild(el("li", line(item))); });
      app.appendChild(list);
    }
    listing("Ignored Supersedes Links", health.ignored_supersedes_links,
      function (x) { return String(x.alr_id) + ": " + String(x.reason); });
    listing("Ambiguous Cost Corrections", health.ambiguous_cost_corrections,
      function (x) { return String(x.correction_id) + ": " + String(x.reason); });
    listing("Ignored Cost Corrections", health.ignored_cost_corrections,
      function (x) { return String(x.correction_id) + ": " + String(x.reason); });
    listing("Token Counts Above 2^53-1 (Shown As 9007199254740991)", health.unsafe_integers,
      function (x) { return String(x.alr_id) + " " + String(x.column) + ": " + String(x.value); });
    listing("Unmatched Tag Events", health.unmatched_tag_events,
      function (x) { return String(x.tag) + " (" + String(x.action) + "): " + String(x.reason); });
    var schemas = Object.keys(health.other_schemas || {});
    listing("Other Documents Read", schemas,
      function (s) { return s + ": " + count(health.other_schemas[s]); });
  }


  var SVG_NS = "http://www.w3.org/2000/svg";

  function svg(tag, attrs, text) {
    var node = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs || {}).forEach(function (name) { node.setAttribute(name, String(attrs[name])); });
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  /* ---- the logo and the light/dark choice (the header's top line) ---- */

  /* The OpenALR disc logo index.html carries, byte for byte, under this fixed id: the header takes
   * it in. A page without it (or a document that cannot be asked) draws the header without it. */
  var LOGO_ID = "alr-logo";

  function pageLogo() {
    try {
      return document.getElementById(LOGO_ID) || null;
    } catch (problem) {
      return null;
    }
  }

  /* The page follows the system's light or dark setting until the reader picks one with the
   * button; the pick is kept in browser storage under one fixed key, and is the only thing kept
   * there. Every storage, media and root access is guarded: without them the page is drawn the
   * same, following the system (or light, when even that cannot be asked). */
  var THEME_KEY = "alr-dashboard-theme";
  var themeChoice = null;
  var themeButtonShown = null;

  function storedTheme() {
    try {
      var value = window.localStorage.getItem(THEME_KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (problem) {
      return null;
    }
  }

  function systemDark() {
    try {
      return window.matchMedia("(prefers-color-scheme: dark)").matches === true;
    } catch (problem) {
      return false;
    }
  }

  function themeDark() {
    return themeChoice === null ? systemDark() : themeChoice === "dark";
  }

  /* The one theme switch: data-theme on the root element, "light" or "dark". */
  function setRootTheme(dark) {
    try {
      document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    } catch (problem) {
      return false;
    }
    return true;
  }

  /* While the reader has not picked, the button follows a change of the system setting. */
  function followSystem() {
    try {
      window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
        if (themeChoice === null && themeButtonShown !== null) { themeButtonDraw(themeButtonShown); }
      });
    } catch (problem) {
      return false;
    }
    return true;
  }

  /* The icons: the mode the page is in (a sun in light mode, a moon in dark), fixed shapes. */
  function sunIcon() {
    var icon = svg("svg", { viewBox: "0 0 24 24", width: 22, height: 22, fill: "none", stroke: "currentColor",
                            "stroke-width": 2, "stroke-linecap": "round", "aria-hidden": "true" });
    icon.appendChild(svg("circle", { cx: 12, cy: 12, r: 4.5 }));
    icon.appendChild(svg("path", { d: "M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8M4.9 19.1l1.8-1.8M17.3 6.7l1.8-1.8" }));
    return icon;
  }

  function moonIcon() {
    var icon = svg("svg", { viewBox: "0 0 24 24", width: 22, height: 22, fill: "none", stroke: "currentColor",
                            "stroke-width": 2, "stroke-linejoin": "round", "aria-hidden": "true" });
    icon.appendChild(svg("path", { d: "M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z" }));
    return icon;
  }

  function themeButtonDraw(button) {
    button.textContent = "";
    if (themeDark()) {
      button.appendChild(moonIcon());
      button.setAttribute("aria-label", "Switch to light mode");
      button.setAttribute("title", "Switch to light mode");
    } else {
      button.appendChild(sunIcon());
      button.setAttribute("aria-label", "Switch to dark mode");
      button.setAttribute("title", "Switch to dark mode");
    }
  }

  function themeButton() {
    var button = el("button", null, "themebtn");
    button.setAttribute("type", "button");
    button.setAttribute("data-ctl", "theme");
    themeButtonDraw(button);
    button.addEventListener("click", function () {
      themeChoice = themeDark() ? "light" : "dark";
      setRootTheme(themeChoice === "dark");
      try {
        window.localStorage.setItem(THEME_KEY, themeChoice);
      } catch (problem) {
        /* no storage: the pick holds for this visit only */
      }
      themeButtonDraw(button);
    });
    themeButtonShown = button;
    return button;
  }

  /* An in-page link: the target is always one of this script's own ids, or a drill-down fragment
   * (drillFragment: this script's word and numbers). */
  function anchor(text, id) {
    var a = el("a", text);
    a.setAttribute("href", "#" + id);
    return a;
  }

  /* The "What these mean" note under Earned value's Figures table: an in-page link to the
   * Glossary. Made here, with the page's other links, not in the screens' own code. */
  function glossaryLink() {
    var p = el("p", null, "note");
    p.appendChild(anchor("What these mean", "glossary"));
    return p;
  }

  /* The ways back up the page, each under a heading: an up arrow (U+2191, written as its
   * escape) and "Back to <where>", an in-page link to one of this script's own ids. Made here,
   * with the page's other links, not in the screens' own code. */
  var BACK_TO = "\u2191 Back to ";
  var WORTH_IT_ID = "worth-it";

  /* Under Earned value's heading: back to the Overview's Worth it, whose link led here. The
   * paragraph is made once; its link is in it only while the Overview draws the Worth it panel
   * (a refused period draws none, so there is nothing to go back to), and with no link the
   * paragraph is hidden. */
  var worthItBack = { p: null, link: null, linked: false, drawn: false };

  function worthItBackLink() {
    var p = el("p", null, "note");
    worthItBack.p = p;
    worthItBack.link = anchor(BACK_TO + "Worth It", "worth-it");
    worthItBackShown(worthItBack.drawn);
    return p;
  }

  /* drawn: whether the Overview's Worth it panel is on the page now. */
  function worthItBackShown(drawn) {
    worthItBack.drawn = drawn;
    var p = worthItBack.p;
    if (p === null) { return; }
    if (drawn && !worthItBack.linked) { p.appendChild(worthItBack.link); }
    if (!drawn && worthItBack.linked) { p.removeChild(worthItBack.link); }
    worthItBack.linked = drawn;
    p.hidden = !drawn;
  }

  /* Under the Glossary's heading: back to Earned value's (first) Figures table, whose "What these
   * mean" link led here. */
  var EV_FIGURES_ID = "ev-figures";

  function figuresBackLink() {
    var p = el("p", null, "note");
    p.appendChild(anchor(BACK_TO + "Earned Value Figures", "ev-figures"));
    return p;
  }

  /* The ways back from Data Health to the Overview's Trust, whose lines link down to it: one under
   * the Data Health heading ("Back to Trust"), and one on each row a Trust line lands on (an up
   * arrow and "Trust", a middle dot, an up arrow and "Top"). Each Trust link is in its holder only
   * while the Overview draws Trust (a refused period draws none, so there is nothing to go back
   * to); the paragraph under the heading is hidden with no link, and a row keeps its way to the
   * top. */
  var trustBack = { holders: [], drawn: false, heading: null };

  function trustBackHold(holder, link) {
    var entry = { holder: holder, link: link, linked: false };
    trustBack.holders.push(entry);
    trustBackSet(entry, trustBack.drawn);
    return holder;
  }

  function trustBackSet(entry, drawn) {
    if (drawn && !entry.linked) { entry.holder.appendChild(entry.link); }
    if (!drawn && entry.linked) { entry.holder.removeChild(entry.link); }
    entry.linked = drawn;
  }

  /* drawn: whether the Overview's Trust is on the page now. */
  function trustBackShown(drawn) {
    trustBack.drawn = drawn;
    trustBack.holders.forEach(function (entry) { trustBackSet(entry, drawn); });
    if (trustBack.heading !== null) { trustBack.heading.hidden = !drawn; }
  }

  function trustBackLink() {
    var p = el("p", null, "note");
    var link = anchor(BACK_TO + "Trust", "trust");
    link.setAttribute("aria-label", "Back to Trust");
    trustBack.heading = p;
    p.hidden = !trustBack.drawn;
    return trustBackHold(p, link);
  }

  function rowBackLinks() {
    var box = el("span", null, "backlinks");
    var toTrust = el("span");
    var link = anchor("\u2191 Trust", "trust");
    link.setAttribute("aria-label", "Back to Trust");
    toTrust.appendChild(link);
    toTrust.appendChild(el("span", " \u00b7 "));
    box.appendChild(trustBackHold(el("span"), toTrust));
    var top = anchor("\u2191 Top", "top");
    top.setAttribute("aria-label", "Back to Top");
    box.appendChild(top);
    return box;
  }

  /* ---- the page's map: the contents, the section headings and the way back to the top ----
   * The contents sit below the header: the five groups, numbered, each with its sections under
   * it. Every id is one of this script's own words, never a record's value. An entry is a link
   * only while its section's heading is on the page, and plain text otherwise (a refused period
   * draws none of the Overview's sections), so no link goes to a place that is not there. */
  var TOP_ID = "top";
  var OVERVIEW_SECTIONS = ["cost", "for-what", "worth-it", "headline-figures", "cost-per-day", "trust"];
  var CONTENTS = [
    ["overview", "Overview", [["cost", "Cost"], ["for-what", "For What"], ["worth-it", "Worth It"],
      ["headline-figures", "Headline Figures"], ["cost-per-day", "Cost Per Day"], ["trust", "Trust"]]],
    ["breakdown", "Breakdown", []],
    ["sessions", "Sessions", [["session-drill-down", "Session Drill-Down"]]],
    ["earned-value", "Earned Value", []],
    ["reference", "Reference", [["glossary", "Glossary"], ["totals", "Totals By Basis (Whole Input, No Period)"],
      ["counts", "Counts"], ["health", "Data Health"], ["quality", "Quality"]]]
  ];
  var contentsEntries = Object.create(null);

  function contentsEntry(id, title) {
    var holder = el("span");
    var entry = { holder: holder, link: anchor(title, id), plain: document.createTextNode(title), linked: false };
    holder.appendChild(entry.plain);
    contentsEntries[id] = entry;
    return holder;
  }

  /* drawn: whether the heading with this id is on the page now. */
  function contentsDrawn(id, drawn) {
    var entry = contentsEntries[id];
    if (entry === undefined || entry.linked === drawn) { return; }
    entry.holder.removeChild(drawn ? entry.plain : entry.link);
    entry.holder.appendChild(drawn ? entry.link : entry.plain);
    entry.linked = drawn;
  }

  function contentsNav(app) {
    var nav = el("nav", null, "toc");
    nav.appendChild(el("h2", "Contents"));
    var groups = el("ol");
    CONTENTS.forEach(function (group) {
      var item = el("li");
      item.appendChild(contentsEntry(group[0], group[1]));
      if (group[2].length) {
        var sections = el("ol");
        group[2].forEach(function (section) {
          var line = el("li");
          line.appendChild(contentsEntry(section[0], section[1]));
          sections.appendChild(line);
        });
        item.appendChild(sections);
      }
      groups.appendChild(item);
    });
    nav.appendChild(groups);
    app.appendChild(nav);
  }

  /* A section heading: its title, then the way back to the top of the page. id, when given, is
   * one of this script's own ids, and the contents' entry for it becomes a link. group: a group
   * heading (Overview, Breakdown, Sessions, Earned value, Reference), larger, with the orange
   * rule before it. The heading is named by its own title alone and the link by its own words, so
   * neither runs into the other when read out. */
  function sectionHeading(title, id, group) {
    var heading = el("h2", title, group === true ? "group" : null);
    heading.setAttribute("aria-label", title);
    if (id !== undefined) {
      heading.setAttribute("id", id);
      contentsDrawn(id, true);
    }
    var top = anchor(BACK_TO + "Top", "top");
    top.className = "totop";
    top.setAttribute("aria-label", "Back to Top");
    heading.appendChild(top);
    return heading;
  }

  var CHART = { width: 640, height: 150, left: 70, right: 10, top: 12, bottom: 28 };

  /* One basis, one chart, bars per day. Heights are plain numbers computed here. */
  function barChart(title, className, days, values, monies) {
    var box = el("div", null, "chart");
    box.appendChild(el("h3", title));
    var known = values.filter(function (v) { return v !== null; });
    /* Counted before anything else: a day whose cost cannot be added exactly is never "no figure". */
    var refused = monies.filter(function (m) { return m.not_exact; }).length;
    if (!known.length) {
      box.appendChild(refused
        ? el("p", count(refused) + " day(s) have no bar: their cost " + NOT_EXACT + ".", "bad")
        : el("p", "Nothing to chart: no record in this period has this kind of cost.", "note"));
      return box;
    }
    var top = Math.max.apply(null, known);
    var topMoney = monies[values.indexOf(top)];
    var inner = { w: CHART.width - CHART.left - CHART.right, h: CHART.height - CHART.top - CHART.bottom };
    var chart = svg("svg", {
      viewBox: "0 0 " + CHART.width + " " + CHART.height, width: CHART.width, height: CHART.height,
      role: "img", "aria-label": title
    });
    chart.appendChild(svg("title", {}, title));
    chart.appendChild(svg("line", {
      x1: CHART.left, y1: CHART.top + inner.h, x2: CHART.left + inner.w, y2: CHART.top + inner.h, "class": "axis"
    }));
    chart.appendChild(svg("text", { x: CHART.left - 6, y: CHART.top + 10, "text-anchor": "end", "class": "label" }, usd(topMoney)));
    chart.appendChild(svg("text", { x: CHART.left - 6, y: CHART.top + inner.h, "text-anchor": "end", "class": "label" }, "$0"));
    var step = inner.w / days.length;
    var barW = Math.max(step * 0.8, 0.5);
    values.forEach(function (value, i) {
      if (value === null) { return; }
      var h = top > 0 ? inner.h * value / top : 0;
      var bar = svg("rect", {
        x: (CHART.left + i * step + (step - barW) / 2).toFixed(2), y: (CHART.top + inner.h - h).toFixed(2),
        width: barW.toFixed(2), height: h.toFixed(2), "class": className
      });
      bar.appendChild(svg("title", {}, days[i] + ": " + usd(monies[i])));
      chart.appendChild(bar);
    });
    chart.appendChild(svg("text", { x: CHART.left, y: CHART.height - 8, "text-anchor": "start", "class": "label" }, days[0]));
    chart.appendChild(svg("text", {
      x: CHART.left + inner.w, y: CHART.height - 8, "text-anchor": "end", "class": "label"
    }, days[days.length - 1]));
    box.appendChild(chart);
    if (refused) {
      box.appendChild(el("p", count(refused) + " day(s) have no bar: their cost " + NOT_EXACT + ".", "bad"));
    }
    return box;
  }

  /* id is one of this script's own ids, set on the panel's heading (sectionHeading). */
  function panel(title, id) {
    var section = el("section", null, "panel");
    section.appendChild(sectionHeading(title, id));
    return section;
  }

  /* A panel whose table can be wider than the panel scrolls sideways. With no control inside it,
   * only its own stop in the tab order lets a keyboard reach that scroll. */
  function scrollPanel(title, id) {
    var section = panel(title, id);
    section.setAttribute("tabindex", "0");
    section.setAttribute("role", "region");
    section.setAttribute("aria-label", title);
    return section;
  }

  /* The local-rate line, in the words alr summary uses and labelled "local rate" as it is
   * there: the figure, how many metered records it prices and the pricing_version of each file
   * that priced one (the header names them). Null when no record has a local-rate figure. */
  function localRateText(t, header) {
    var local = t.local_rate;
    if (!local || !local.records) { return null; }
    var book = header && header.price_book;
    var named = book && Array.isArray(book.local_rates) ? book.local_rates : [];
    var versions = local.files.map(function (i) {
      var f = named[i];
      return f && typeof f === "object" && typeof f.pricing_version === "string" ? f.pricing_version : "not named";
    }).sort();
    return "local rate: " + usd(local.money) + (local.money.nano !== null && local.lower_bound ? " (lower bound)" : "") +
      " for " + count(local.records) + " metered records (money charged) with no reported cost, at the " +
      "local rates you declared you pay (" + versions.join("; ") + "); shown beside the estimate, never " +
      "added to it or to reported cost.";
  }

  var BOOKED_SHARES_NOTE = "Records booked counts turn shares, as By project does: a turn that holds a " +
    "share of its session's cost counts as booked on that basis.";

  /* The four kinds of cost, each in plain words, then that they are never added together; Cost
   * lists them, one bullet each, with what n/a means as the last bullet. */
  var COST_KINDS = [
    "Metered is what a pay-as-you-go API key was charged.",
    "API-Equivalent is what subscription use would have cost at API list prices; nobody was billed it.",
    "Unstated Basis is a cost whose record did not say which.",
    "Estimate is OpenALR's own figure from the price book, for records with no cost.",
    "The four are never added together."
  ];

  function costPanel(o, header) {
    var section = scrollPanel("Cost", "cost");
    var t = o.totals;
    var b = t.bases;
    section.appendChild(table(["", "Metered", "API-Equivalent", "Unstated Basis", "Estimate"], [
      ["Cost (USD)", usd(b.metered.money), usd(b.api_equivalent.money), usd(b.unstated.money), usd(t.estimate.money)],
      ["Records booked on this basis", count(o.booked.metered), count(o.booked.api_equivalent),
        count(o.booked.unstated), count(t.estimate.records)],
      ["Complete", b.metered.complete ? "yes" : "no", b.api_equivalent.complete ? "yes" : "no",
        b.unstated.complete ? "yes" : "no", t.estimate.lower_bound ? "lower bound" : "-"]
    ], 1));
    var local = localRateText(t, header);
    var kinds = COST_KINDS.concat([NO_FIGURE_NOTE]).map(function (line) { return el("p", line, "note"); });
    notesBelow(section, kinds.concat([
      el("p", "A record whose cost is unknown still counts in Records Booked.", "note"),
      el("p", BOOKED_SHARES_NOTE, "note"),
      local === null ? null : el("p", local, "note"),
      el("p", BUILD_RULE, "note")]));
    return section;
  }

  function projectLabel(g) {
    if (g.kind === "none") { return "No project"; }
    if (g.kind === "ambiguous") { return "Ambiguous project"; }
    return g.label || g.key;
  }

  function forWhatPanel(o) {
    var section = scrollPanel("For What", "for-what");
    var rows = o.projects.map(function (g) {
      return [projectLabel(g), count(g.records), usd(g.money.metered), usd(g.money.api_equivalent),
        usd(g.money.unstated)];
    });
    if (!rows.length) {
      section.appendChild(el("p", "No records in this period.", "note"));
      return section;
    }
    section.appendChild(table([titleCase(dimension("project").label), "Records", "Metered", "API-Equivalent",
      "Unstated Basis"], rows, 1));
    notesBelow(section, [el("p",
      "Records with a project tag: " + count(o.trust.records - o.trust.untagged_records) + " of " +
      count(o.trust.records) + ".", "note"),
    el("p", PROJECT_SHARES_NOTE, "note")].concat(shareFlagNotes(o.projects.map(function (g) {
      return { allocated: g.allocated_shares, over: g.over_share };
    }))));
    return section;
  }

  /* The notes for the rows of a reserved-key view that hold allocated turn shares, and for those
   * that hold a negative remainder; each note counts its rows (each row is {allocated, over}). A
   * note is the script's own words and a count: no value from the records is put in it. */
  function shareFlagNotes(rows) {
    var allocated = rows.filter(function (r) { return r.allocated > 0; }).length;
    var over = rows.filter(function (r) { return r.over > 0; }).length;
    var notes = [];
    if (allocated) { notes.push(el("p", ALLOCATED_NOTE + count(allocated) + " row(s)).", "note")); }
    if (over) { notes.push(el("p", OVER_SHARE_NOTE + count(over) + " row(s).", "note")); }
    return notes;
  }

  /* The notes a table or chart has, as one bulleted list drawn right after it: each note (a
   * paragraph made by el(), so its words are text) is one item, in the order given. Nothing is
   * drawn when there is no note. */
  function notesBelow(host, notes) {
    var shown = notes.filter(function (p) { return p !== null; });
    if (!shown.length) { return null; }
    var list = el("ul", null, "notes");
    shown.forEach(function (p) {
      var item = el("li");
      item.appendChild(p);
      list.appendChild(item);
    });
    host.appendChild(list);
    return list;
  }

  /* Worth it: the period's reply grades (the count the Overview already holds; nothing more is
   * computed per period), what a grade is, and the way to the task acceptance grades, which are
   * Earned value's (a fixed id). */
  var REPLY_GRADES_NOTE = "Grades run from 1 to 5 and are given by a person, one reply at a time; " +
    "most replies are never graded, and that is normal.";

  function worthItPanel(o) {
    var section = panel("Worth It", WORTH_IT_ID);
    section.appendChild(el("p",
      count(o.graded.records) + " of " + count(o.graded.of) + " replies graded (grading is optional)"));
    section.appendChild(el("p", REPLY_GRADES_NOTE, "note"));
    var acceptance = el("p");
    acceptance.appendChild(anchor("Task acceptance grades: see Earned Value", "earned-value"));
    section.appendChild(acceptance);
    var link = el("p", null, "note");
    link.appendChild(anchor("See Earned Value for each plan's worth-it figures", "earned-value"));
    section.appendChild(link);
    return section;
  }

  function headlineFigures(o, header) {
    var t = o.totals;
    var rows = [
      ["Metered cost", usd(t.bases.metered.money)],
      ["API-Equivalent value", usd(t.bases.api_equivalent.money)],
      ["Records with unknown cost", count(t.unknown)]
    ];
    rows.push(["Estimate for them (list price, not a bill)",
      usd(t.estimate.money) + (t.estimate.money.nano !== null && t.estimate.lower_bound ? " (lower bound)" : "")]);
    rows.push(["Estimate priced from", pricedFromText(header)]);
    rows.push(["Records the price book cannot price", count(t.estimate.unpriced)]);
    rows.push(["Tokens: input", count(t.tokens.input)]);
    rows.push(["Tokens: output", count(t.tokens.output)]);
    rows.push(["  of which reasoning (part of output, not added)", count(t.tokens.reasoning)]);
    rows.push(["Tokens: cache read", count(t.tokens.cache_read)]);
    rows.push(["Tokens: cache write", count(t.tokens.cache_write)]);
    var section = scrollPanel("Headline Figures", "headline-figures");
    section.appendChild(table(["", "Figure"], rows, 1));
    return section;
  }

  function trendSection(o) {
    var section = el("section", null, "panel");
    section.appendChild(sectionHeading("Cost Per Day", "cost-per-day"));
    section.appendChild(barChart("Metered Cost Per Day", "bar-metered", o.trend.days, o.trend.metered,
      o.trend.money.metered));
    section.appendChild(barChart("API-Equivalent Value Per Day", "bar-api", o.trend.days, o.trend.api_equivalent,
      o.trend.money.api_equivalent));
    notesBelow(section, [el("p", "Only days with activity are shown. Each kind of cost has its own chart.", "note")]);
    return section;
  }

  function trustStrip(o) {
    var r = o.trust;
    var section = el("section", null, "panel");
    section.appendChild(sectionHeading("Trust", "trust"));
    var list = el("ul", null, "trust");
    /* Each line with a row in Data Health links to that row (its fixed id); a line with none is text. */
    function item(content) {
      var li = el("li");
      li.appendChild(content);
      list.appendChild(li);
    }
    /* Each line says what holds (a record with a complete cost: not partial, not of unknown
     * cost, not estimated for a parent and not unpriced, as overview() counts it; a record with
     * a project tag); the links still land on the rows of what does not. */
    var complete = r.records - r.incomplete_records;
    var tagged = r.records - r.untagged_records;
    var partial = "Records with a complete cost: " + count(complete) + " of " + count(r.records) + " (" + share(complete, r.records) + ")";
    var untaggedRecords = "Records tagged with a project: " + count(tagged) + " of " + count(r.records) + " (" + share(tagged, r.records) + ")";
    var untaggedMetered = "Metered cost tagged with a project: " + taggedSpendShare(r.untagged_spend.metered);
    var untaggedApi = "API-Equivalent value tagged with a project: " + taggedSpendShare(r.untagged_spend.api_equivalent);
    var problems = r.problems === 0 ? "Records file: every line read"
      : "Records file: " + count(r.problems) + " problem line(s) from loading (whole input)";
    item(anchor(partial, "health-incomplete"));
    item(anchor(untaggedRecords, "health-untagged"));
    item(anchor(untaggedMetered, "health-untagged"));
    item(anchor(untaggedApi, "health-untagged"));
    item(document.createTextNode("Usage gaps: this version does not check for them yet"));
    item(anchor(problems, "health-problems"));
    section.appendChild(list);
    return section;
  }

  function overviewResults(host, o, header) {
    host.textContent = "";
    var panels = el("div", null, "panels");
    panels.appendChild(costPanel(o, header));
    panels.appendChild(forWhatPanel(o));
    panels.appendChild(worthItPanel(o));
    host.appendChild(panels);
    host.appendChild(headlineFigures(o, header));
    host.appendChild(trendSection(o));
    host.appendChild(trustStrip(o));
  }

  /* The period selector, shared by the Overview and the Breakdown: a mode, the day or the two
   * days it needs, and the time zone. labels names each control; onChange runs after the user
   * changes one. state is the selection as periodRange reads it. */
  function periodControls(parent, labels, tz, latest, onChange) {
    var state = { mode: "all", anchor: latest, from: latest, to: latest };
    var bar = el("div", null, "periodbar");
    var modeSelect = el("select");
    modeSelect.setAttribute("aria-label", labels.mode);
    modeSelect.setAttribute("data-ctl", labels.ctl + "-mode");
    MODES.forEach(function (m) {
      var opt = el("option", m[1]);
      opt.setAttribute("value", m[0]);
      modeSelect.appendChild(opt);
    });
    function dateInput(label, which, value) {
      var input = el("input");
      input.setAttribute("type", "date");
      input.setAttribute("aria-label", label);
      input.setAttribute("data-ctl", labels.ctl + "-" + which);
      input.value = value;
      return input;
    }
    var anchorInput = dateInput(labels.anchor, "anchor", state.anchor);
    var fromInput = dateInput(labels.from, "from", state.from);
    var toInput = dateInput(labels.to, "to", state.to);
    bar.appendChild(modeSelect);
    bar.appendChild(anchorInput);
    bar.appendChild(fromInput);
    bar.appendChild(toInput);
    bar.appendChild(el("span", "Time zone: " + String(tz), "tz"));
    parent.appendChild(bar);

    function read(notify) {
      state.mode = MODES.some(function (m) { return m[0] === modeSelect.value; }) ? modeSelect.value : "all";
      state.anchor = anchorInput.value;
      state.from = fromInput.value;
      state.to = toInput.value;
      anchorInput.hidden = !(state.mode === "day" || state.mode === "week" || state.mode === "month");
      fromInput.hidden = state.mode !== "custom";
      toInput.hidden = state.mode !== "custom";
      if (notify) { onChange(); }
    }
    ["change", "input"].forEach(function (name) {
      [modeSelect, anchorInput, fromInput, toInput].forEach(function (c) {
        c.addEventListener(name, function () { read(true); });
      });
    });
    read(false);
    return {
      state: state,
      set: function (spec) {
        modeSelect.value = spec.mode;
        anchorInput.value = spec.anchor || "";
        fromInput.value = spec.from || "";
        toInput.value = spec.to || "";
        read(false);
      },
      read: function () { read(true); }
    };
  }

  /* Under the Overview's period dropdown: the sections the period applies to, which are the
   * Overview group's sections (OVERVIEW_SECTIONS), named as the page names them. */
  var PERIOD_APPLIES_NOTE = "This period applies to Cost, For What, Worth It, Headline Figures, Cost Per Day and Trust";

  /* The period controls and the results they filter. Returns the apply function. */
  function overviewScreen(app, table, doc) {
    var header = doc.header || {};
    var last = null;
    var root = el("section", null, "overview");
    root.appendChild(sectionHeading("Overview", "overview", true));
    var period = periodControls(root, {
      ctl: "overview", mode: "Period", anchor: "Day in the period", from: "First day", to: "Last day"
    }, header.tz, latestDay(table), function () { show(); });
    root.appendChild(el("p", PERIOD_APPLIES_NOTE, "note"));
    var state = period.state;
    var rangeNote = el("p", null, "note");
    root.appendChild(rangeNote);
    var host = el("div");
    root.appendChild(host);
    app.appendChild(root);

    function show() {
      var range = periodRange(state);
      host.textContent = "";
      OVERVIEW_SECTIONS.forEach(function (id) { contentsDrawn(id, false); });
      if (range.error) {
        rangeNote.textContent = range.error;
        trustBackShown(false);
        last = null;
        incompleteShown(null);
        worthItBackShown(false);
        return;
      }
      rangeNote.textContent = range.from === null
        ? "Showing all records. Days follow the " + String(header.tz) + " time zone."
        : "From " + range.from + " to " + range.to + " (days in the " + String(header.tz) + " time zone).";
      last = overview(table, range, doc.health);
      overviewResults(host, last, header);
      incompleteShown(last.trust);
      worthItBackShown(true);
      trustBackShown(true);
    }

    show();
    return {
      apply: function (spec) {
        period.set(spec);
        show();
        return last;
      },
      last: function () { return last; }
    };
  }


  /* ---- the breakdown on the page: a default table and its CSV download ---- */

  var DEFAULT_BREAKDOWN = { down: ["project"], across: null, measure: "records", period: { mode: "all" } };
  var CSV_FILE = "breakdown.csv";
  var SESSION_CSV_FILE = "session.csv";
  var PROJECT_NOTE = "Projects are shown by the code in their project tag. " +
    "A name in parentheses after a project comes from the [projects] table of the user's config; " +
    "it is shown only, and the rows stay one per value.";
  var NO_DIMENSION = "none";
  var MAX_SHOWN = 100;

  /* The view in the address fragment, version 1: ";"-separated fields after the word v1.
   *   d=<dimension>[.<dimension>]   rows (one or two), by the page's own dimension ids
   *   a=<dimension>                 columns (left out for none)
   *   m=<measure>                   the measure's id
   *   s=1                           include synthetic records (left out for off)
   *   p=<mode>,<day>[,<day>]        day, week or month with its day, or custom with two days
   *   f=<dimension>:<code>[.<code>][~<dimension>:...]   filters; a code is a dictionary index,
   *                                 -1 (none or untagged) or -2 (ambiguous)
   * Nothing from a record is written or read: only this script's words, numbers and days. */
  var FRAGMENT_VERSION = "v1";
  var FRAGMENT_CHARS = /^[a-z0-9_;=.,:~-]*$/;
  var FRAGMENT_MAX = 4096;
  var CODE_PATTERN = /^-?\d{1,9}$/;
  var FRAGMENT_NOTE = "This page's address holds a saved table view that could not be read, so the default view is shown.";
  var VIEW_KEYS = ["d", "a", "m", "s", "p", "f"];

  /* Whether an address is a saved Breakdown view: the version word alone or followed by ";".
   * Every other address (an in-page link such as #health, the contents, a back-to-top link, a
   * drill-down) is not one, and the Breakdown leaves it alone. */
  function isViewFragment(raw) {
    var text = String(raw);
    if (text.charAt(0) === "#") { text = text.slice(1); }
    return text === FRAGMENT_VERSION || text.indexOf(FRAGMENT_VERSION + ";") === 0;
  }

  /* The fields of an address fragment in this script's form, the rules every fragment decoder
   * shares: a version word, then ";"-separated key=value fields. The fields as [key, value] in
   * order, or null when the text has a character outside FRAGMENT_CHARS, is longer than
   * FRAGMENT_MAX, starts with another word than version, or has a field with no key, a key that
   * is not one of keys, or a key twice. */
  function fragmentFields(raw, version, keys) {
    var text = String(raw);
    if (text.charAt(0) === "#") { text = text.slice(1); }
    if (text.length > FRAGMENT_MAX || !FRAGMENT_CHARS.test(text)) { return null; }
    var parts = text.split(";");
    if (parts[0] !== version) { return null; }
    var seen = Object.create(null);
    var fields = [];
    for (var i = 1; i < parts.length; i++) {
      var at = parts[i].indexOf("=");
      if (at < 1) { return null; }
      var key = parts[i].slice(0, at);
      if (keys.indexOf(key) === -1 || seen[key]) { return null; }
      seen[key] = true;
      fields.push([key, parts[i].slice(at + 1)]);
    }
    return fields;
  }

  /* A code a fragment field holds: an integer as CODE_PATTERN writes it, from lowest up to (not
   * including) size; else null. */
  function fragmentCode(value, lowest, size) {
    if (!CODE_PATTERN.test(value)) { return null; }
    var code = Number(value);
    return code < lowest || code >= size ? null : code;
  }

  /* A download built from text: a blob URL where the browser has one, else a data URL. Its name
   * is one of this script's own fixed file names, never anything a record holds. */
  function downloadCsv(host, text, name) {
    if (name !== CSV_FILE && name !== SESSION_CSV_FILE) { refuse("a download is named only by this script"); }
    var url;
    if (typeof Blob === "function" && typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
      url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
    } else {
      url = "data:text/csv;charset=utf-8," + encodeURIComponent(text);
    }
    var link = el("a");
    link.setAttribute("href", url);
    link.setAttribute("download", name);
    host.appendChild(link);
    link.click();
    host.removeChild(link);
  }

  function breakdownNotes(b) {
    var notes = [];
    var cfg = b.result.config;
    var lead = cfg.down.map(function (id) { return dimension(id).label; }).join(" then ");
    notes.push(el("p",
      "Grouped down by " + lead + (cfg.across === null ? "." : ". Across: " + dimension(cfg.across).label +
        ", showing " + measure(cfg.measure)[1] + ".") +
      " " + count(b.result.records) + " record(s).", "note"));
    var filtered = DIMENSIONS.filter(function (d) { return cfg.filters[d.id]; });
    if (filtered.length) {
      notes.push(el("p", "Filtered by " + filtered.map(function (d) {
        return d.label + " (" + count(cfg.filters[d.id].length) + " value(s))";
      }).join(", ") + ".", "note"));
    }
    notes.push(el("p",
      "Cost columns are never added together (see Cost). Reasoning tokens are already inside output tokens. " +
      "Wall time adds up each record's own duration, so work that overlapped counts twice.", "note"));
    if (cfg.down.indexOf("tag") >= 0 || cfg.across === "tag") {
      notes.push(el("p",
        "A record is in every one of its tags, so tag rows overlap and do not add up to the total.", "note"));
    }
    var notExact = b.result.total.not_exact_records;
    if (notExact > 0) {
      notes.push(el("p", count(notExact) + " record(s) in this table have a cost above " +
        String(HALF_SAFE) + " nano-dollars (about 4.5 million dollars), which " + NOT_EXACT +
        ". A cell that would add one says \"" + NOT_EXACT + "\" instead of a figure.", "bad"));
    }
    if (b.result.synthetic_left_out > 0) {
      notes.push(el("p", count(b.result.synthetic_left_out) + " synthetic record(s) left out of this table.", "note"));
    }
    return notes;
  }

  function isDimensionId(id) {
    return DIMENSIONS.some(function (d) { return d.id === id; });
  }

  /* A value picker for one dimension: a button that opens a search box and a list of check
   * boxes. The labels are set with textContent; a box's value is its code, a number. */
  function makePicker(dim, choicesOf, change, ctlPrefix) {
    var picked = Object.create(null);
    var node = el("div", null, "picker");
    var toggle = el("button");
    toggle.setAttribute("type", "button");
    toggle.setAttribute("data-ctl", ctlPrefix + "filter-toggle:" + dim.id);
    toggle.setAttribute("aria-expanded", "false");
    var body = el("div", null, "pickerbody");
    body.hidden = true;
    var search = el("input");
    search.setAttribute("type", "search");
    search.setAttribute("aria-label", "Search " + dim.label + " values");
    search.setAttribute("data-ctl", ctlPrefix + "filter-search:" + dim.id);
    var info = el("p", null, "note");
    var list = el("ul");
    var clear = el("button", "Clear " + dim.label);
    clear.setAttribute("type", "button");
    clear.setAttribute("data-ctl", ctlPrefix + "filter-clear:" + dim.id);
    body.appendChild(search);
    body.appendChild(info);
    body.appendChild(list);
    body.appendChild(clear);
    node.appendChild(toggle);
    node.appendChild(body);

    function keys() { return Object.keys(picked).sort(); }
    function label() {
      var n = keys().length;
      toggle.textContent = dim.label + (n ? " (" + count(n) + " selected)" : " (any)");
    }
    function setOpen(on) {
      body.hidden = !on;
      toggle.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) {
        redraw();
        if (typeof search.focus === "function") { search.focus(); }
      } else if (typeof toggle.focus === "function") {
        toggle.focus();
      }
    }
    function pick(option, on) {
      if (on) { picked[option.key] = true; } else { delete picked[option.key]; }
      label();
      change();
    }
    function addOption(option) {
      var li = el("li");
      var wrap = el("label");
      var box = el("input");
      box.setAttribute("type", "checkbox");
      box.setAttribute("value", String(option.code));
      box.setAttribute("data-ctl", ctlPrefix + "filter-opt:" + dim.id + ":" + option.code);
      box.checked = picked[option.key] === true;
      ["change", "input"].forEach(function (name) {
        box.addEventListener(name, function () { pick(option, box.checked); });
      });
      box.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          box.checked = !box.checked;
          pick(option, box.checked);
        } else if (event.key === "Escape") {
          setOpen(false);
        }
      });
      wrap.appendChild(box);
      wrap.appendChild(el("span", option.label));
      li.appendChild(wrap);
      list.appendChild(li);
    }
    function redraw() {
      var query = search.value.toLowerCase();
      var shown = 0;
      var matching = 0;
      list.textContent = "";
      choicesOf(dim.id).list.forEach(function (option) {
        if (query !== "" && option.label.toLowerCase().indexOf(query) < 0) { return; }
        matching += 1;
        if (shown < MAX_SHOWN) { shown += 1; addOption(option); }
      });
      info.textContent = matching > shown
        ? "Showing " + count(shown) + " of " + count(matching) + " matching values; type to narrow."
        : count(matching) + " value(s).";
    }
    toggle.addEventListener("click", function () { setOpen(body.hidden); });
    ["input", "change"].forEach(function (name) { search.addEventListener(name, redraw); });
    search.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { setOpen(false); }
    });
    clear.addEventListener("click", function () {
      picked = Object.create(null);
      label();
      if (!body.hidden) { redraw(); }
      change();
    });
    label();
    return {
      node: node,
      keys: keys,
      set: function (chosen) {
        picked = Object.create(null);
        chosen.forEach(function (key) { picked[key] = true; });
        label();
        if (!body.hidden) { redraw(); }
      }
    };
  }

  /* The Table Controls panel the Breakdown and Sessions share: its caption, the first step and
   * the controls (controls), then the second step and the filters (filters). The first step is a
   * line of text; the second is a heading (h3), worded as a step, so it is marked (data-tc) as
   * the one heading kept out of title case. */
  function controlsPanel(firstStep) {
    var frame = el("div", null, "settings");
    frame.appendChild(el("p", "Table Controls", "settings-cap"));
    frame.appendChild(el("p", firstStep, "settings-sub"));
    var controls = el("div", null, "controls");
    frame.appendChild(controls);
    var filters = el("div", null, "filters");
    var narrow = el("h3", "2. Narrow it with filters (optional)", "settings-sub");
    narrow.setAttribute("data-tc", "1");
    filters.appendChild(narrow);
    filters.appendChild(el("p",
      "Pick values to keep only matching records. Several values in one filter keep records matching any of " +
      "them; several filters keep records matching all of them.", "note"));
    frame.appendChild(filters);
    return { node: frame, controls: controls, filters: filters };
  }

  /* The Showing bar drawn directly above a table on every draw: what the table holds (lead, fixed
   * words and counts), then one chip per filter (its dimension and the values picked, each set as
   * text), or "No filters". */
  function showingBar(lead, filters, choicesOf) {
    var bar = el("div", null, "showing");
    bar.appendChild(el("span", "Showing: " + lead, "showlead"));
    var chips = el("span", null, "chips");
    var n = 0;
    DIMENSIONS.forEach(function (dim) {
      var wanted = filters[dim.id];
      if (!wanted || !wanted.length) { return; }
      var picked = choicesOf(dim.id).list.filter(function (option) { return wanted.indexOf(option.key) >= 0; });
      chips.appendChild(el("span", dim.label + ": " + picked.map(function (option) { return option.label; }).join(", "),
        "chip"));
      n += 1;
    });
    if (n === 0) { chips.appendChild(el("span", "No filters", "chip")); }
    bar.appendChild(chips);
    return bar;
  }

  /* The Breakdown and the controls that set it. Every option label from the records is set
   * with textContent; every option value is one of this script's own words or a number. */
  function breakdownScreen(app, data, doc) {
    var header = doc.header || {};
    var root = el("section", null, "panel");
    root.appendChild(sectionHeading("Breakdown", "breakdown", true));
    var fragmentNote = el("div");
    root.appendChild(fragmentNote);
    var settings = controlsPanel("1. Choose what the table shows");
    root.appendChild(settings.node);
    var controls = settings.controls;

    function field(text) {
      var wrap = el("label", null, "field");
      if (text) { wrap.appendChild(el("span", text)); }
      controls.appendChild(wrap);
      return wrap;
    }
    function selectBox(text, ctl, items) {
      var wrap = field(text);
      var select = el("select");
      select.setAttribute("aria-label", text);
      select.setAttribute("data-ctl", ctl);
      items.forEach(function (item) {
        var opt = el("option", item[1]);
        opt.setAttribute("value", item[0]);
        select.appendChild(opt);
      });
      wrap.appendChild(select);
      return select;
    }
    var dimensionItems = DIMENSIONS.map(function (d) { return [d.id, d.label]; });
    var optionalItems = [[NO_DIMENSION, "(none)"]].concat(dimensionItems);
    var first = selectBox("Rows", "rows-1", dimensionItems);
    var second = selectBox("Then rows by", "rows-2", optionalItems);
    var across = selectBox("Columns", "columns", optionalItems);
    var measureBox = selectBox("Measure", "measure", MEASURES);

    var period = periodControls(controls, {
      ctl: "breakdown", mode: "Breakdown period", anchor: "Breakdown day in the period",
      from: "Breakdown first day", to: "Breakdown last day"
    }, header.tz, latestDay(data), function () { change(); });

    var synthetic = el("input");
    synthetic.setAttribute("type", "checkbox");
    synthetic.setAttribute("aria-label", "Include synthetic records");
    synthetic.setAttribute("data-ctl", "synthetic");
    synthetic.checked = false;
    ["change", "input"].forEach(function (name) { synthetic.addEventListener(name, function () { change(); }); });
    /* Shown only when the rows hold a synthetic record, the one case where it changes anything. */
    var syntheticField = field("");
    syntheticField.setAttribute("id", "breakdown-synthetic");
    syntheticField.appendChild(synthetic);
    if (syntheticHeld(data, doc).flagged > 0) {
      syntheticField.appendChild(el("span", "Include synthetic records"));
    } else {
      syntheticField.hidden = true;
    }

    var choiceCache = Object.create(null);
    function choicesOf(id) {
      if (!choiceCache[id]) { choiceCache[id] = dimensionChoices(data, dimension(id)); }
      return choiceCache[id];
    }

    var pickers = Object.create(null);
    DIMENSIONS.forEach(function (dim) {
      pickers[dim.id] = makePicker(dim, choicesOf, function () { change(); }, "");
      settings.filters.appendChild(pickers[dim.id].node);
    });

    var problem = el("p", null, "bad");
    root.appendChild(problem);
    var host = el("div");
    root.appendChild(host);
    app.appendChild(root);

    function encodeView(cfg) {
      var parts = [FRAGMENT_VERSION, "d=" + cfg.down.join(".")];
      if (cfg.across !== null) { parts.push("a=" + cfg.across); }
      parts.push("m=" + cfg.measure);
      if (cfg.includeSynthetic) { parts.push("s=1"); }
      var period = cfg.period;
      if (period.mode === "custom") { parts.push("p=custom," + period.from + "," + period.to); }
      else if (period.mode !== "all") { parts.push("p=" + period.mode + "," + period.anchor); }
      var filters = [];
      DIMENSIONS.forEach(function (dim) {
        var keys = cfg.filters[dim.id];
        if (!keys) { return; }
        var byKey = choicesOf(dim.id).byKey;
        var codes = keys.map(function (key) { return byKey[key].code; }).sort(function (a, b) { return a - b; });
        filters.push(dim.id + ":" + codes.join("."));
      });
      if (filters.length) { parts.push("f=" + filters.join("~")); }
      return parts.join(";");
    }

    /* The configuration a fragment holds, or null when it is anything but a well-formed
     * version 1 view over this input (every index in range, every day a day). */
    function decodeView(raw) {
      var fields = fragmentFields(raw, FRAGMENT_VERSION, VIEW_KEYS);
      if (fields === null) { return null; }
      var cfg = { down: null, across: null, measure: null, period: { mode: "all" }, includeSynthetic: false, filters: {} };
      for (var i = 0; i < fields.length; i++) {
        var key = fields[i][0];
        var value = fields[i][1];
        if (key === "d") {
          cfg.down = value.split(".");
          if (cfg.down.length > 2 || !cfg.down.every(isDimensionId)) { return null; }
        } else if (key === "a") {
          if (!isDimensionId(value)) { return null; }
          cfg.across = value;
        } else if (key === "m") {
          if (!MEASURES.some(function (m) { return m[0] === value; })) { return null; }
          cfg.measure = value;
        } else if (key === "s") {
          if (value !== "1") { return null; }
          cfg.includeSynthetic = true;
        } else if (key === "p") {
          var days = value.split(",");
          if (days[0] === "custom" && days.length === 3) {
            cfg.period = { mode: "custom", from: days[1], to: days[2] };
          } else if ((days[0] === "day" || days[0] === "week" || days[0] === "month") && days.length === 2) {
            cfg.period = { mode: days[0], anchor: days[1] };
          } else {
            return null;
          }
        } else if (key === "f") {
          var entries = value.split("~");
          for (var e = 0; e < entries.length; e++) {
            var colon = entries[e].indexOf(":");
            var id = entries[e].slice(0, colon);
            if (colon < 1 || !isDimensionId(id) || Object.prototype.hasOwnProperty.call(cfg.filters, id)) { return null; }
            var held = Object.create(null);
            var keys = [];
            var codes = entries[e].slice(colon + 1).split(".");
            for (var c = 0; c < codes.length; c++) {
              var code = fragmentCode(codes[c], -2, choicesOf(id).list.length);
              if (code === null) { return null; }
              var option = choicesOf(id).byCode[code];
              if (!option || held[option.key]) { return null; }
              held[option.key] = true;
              keys.push(option.key);
            }
            cfg.filters[id] = keys;
          }
        } else {
          return null;
        }
      }
      if (cfg.down === null || cfg.measure === null) { return null; }
      try {
        cfg = normalize(cfg);
      } catch (refusal) {
        return null;
      }
      return periodRange(cfg.period).error ? null : cfg;
    }

    function writeFragment(cfg) {
      try {
        if (typeof history !== "undefined" && history && typeof history.replaceState === "function") {
          history.replaceState(null, "", "#" + encodeView(cfg));
        }
      } catch (refusal) {
        /* an address that cannot be set leaves the view as it is */
      }
    }

    function currentFragment() {
      return typeof location !== "undefined" && location && typeof location.hash === "string" ? location.hash : "";
    }

    function dimensionOf(select) { return isDimensionId(select.value) ? select.value : null; }

    /* The configuration the controls hold. */
    function controlConfig() {
      var down = [dimensionOf(first)];
      var next = dimensionOf(second);
      if (next !== null) { down.push(next); }
      var spec = period.state;
      var filters = {};
      DIMENSIONS.forEach(function (dim) {
        var chosen = pickers[dim.id].keys();
        if (chosen.length) { filters[dim.id] = chosen; }
      });
      return {
        down: down, across: dimensionOf(across), measure: measureBox.value,
        period: { mode: spec.mode, anchor: spec.anchor, from: spec.from, to: spec.to },
        includeSynthetic: synthetic.checked, filters: filters
      };
    }

    function setControls(cfg) {
      first.value = cfg.down[0];
      second.value = cfg.down.length > 1 ? cfg.down[1] : NO_DIMENSION;
      across.value = cfg.across === null ? NO_DIMENSION : cfg.across;
      measureBox.value = cfg.measure;
      synthetic.checked = cfg.includeSynthetic;
      DIMENSIONS.forEach(function (dim) { pickers[dim.id].set(cfg.filters[dim.id] || []); });
      var latest = latestDay(data);
      period.set(Object.assign({ anchor: latest, from: latest, to: latest }, cfg.period));
    }

    var drawn = null;

    /* The row that heads an export: the controls and filters of the view, one cell each (a
     * filter's every value its own cell), so a file says what it holds. It goes through the
     * same CSV writer as every other cell. */
    function viewRow(b) {
      var cfg = b.result.config;
      var range = b.result.range;
      var cells = [
        "Row dimensions: " + cfg.down.map(function (id) { return dimension(id).label; }).join(" then "),
        "Column dimension: " + (cfg.across === null ? "none" : dimension(cfg.across).label),
        "Measure: " + columnName(measure(cfg.measure)[1], RAW_FORM),
        "Period: " + (range.from === null ? "whole input" : range.from + " to " + range.to),
        "Time zone: " + String(header.tz),
        "Synthetic records: " + (cfg.includeSynthetic ? "included" : "left out")
      ];
      DIMENSIONS.forEach(function (dim) {
        var wanted = cfg.filters[dim.id];
        if (!wanted) { return; }
        choicesOf(dim.id).list.forEach(function (option) {
          if (wanted.indexOf(option.key) >= 0) { cells.push("Filter " + dim.label + ": " + option.label); }
        });
      });
      return cells;
    }

    function draw(config) {
      var b = breakdown(data, config);
      b.viewCsv = toCsv({ headers: viewRow(b), body: [b.csvTable.headers].concat(b.csvTable.body) });
      drawn = b;
      problem.textContent = "";
      host.textContent = "";
      var notes = breakdownNotes(b);
      var cfg = b.result.config;
      host.appendChild(showingBar(count(b.result.records) + " record(s) grouped by " +
        cfg.down.map(function (id) { return dimension(id).label; }).join(" then ") +
        (cfg.across === null ? "" : ", across " + dimension(cfg.across).label), cfg.filters, choicesOf));
      /* One header row: the primary columns, the rest in each row's second row. With a column
       * dimension the grid stays as it is: the measure picks the one figure shown. */
      host.appendChild(tableWrap("Breakdown table", b.table, cfg.across === null
        ? primaryColumns(b.table.numericFrom, MEASURES.map(function (m) { return m[0]; }), BREAKDOWN_PRIMARY)
        : null));
      if (cfg.down.indexOf("project") >= 0 || cfg.across === "project") {
        notes.push(el("p", PROJECT_NOTE, "note"));
      }
      if (cfg.down.concat(cfg.across === null ? [] : [cfg.across]).some(function (id) {
        return dimension(id).kind === "reserved";
      })) {
        notes.push(el("p", SHARES_NOTE, "note"));
        notes = notes.concat(shareFlagNotes(b.result.lines.map(function (r) {
          return { allocated: r.figures.allocated_shares, over: r.figures.over_share };
        }).concat(b.result.cols.map(function (col) {
          return { allocated: col.figures.allocated_shares, over: col.figures.over_share };
        }))));
      }
      notesBelow(host, notes);
      var button = el("button", "Download CSV");
      button.setAttribute("type", "button");
      button.setAttribute("data-ctl", "download-csv");
      button.addEventListener("click", function () { downloadCsv(host, b.viewCsv, CSV_FILE); });
      host.appendChild(button);
      return b;
    }

    /* A change the user made: show the new table, or say why it cannot be shown. */
    function change() {
      host.textContent = "";
      var cfg = controlConfig();
      if (cfg.down[0] === null) { problem.textContent = "Choose a row dimension."; return; }
      var range = periodRange(cfg.period);
      if (range.error) { problem.textContent = range.error; return; }
      fragmentNote.textContent = "";
      try {
        draw(cfg);
        writeFragment(drawn.result.config);
      } catch (refusal) {
        host.textContent = "";
        problem.textContent = "This view cannot be shown: " + refusal.message;
      }
    }

    /* Show a configuration the page was handed (not one the user made with the controls). */
    function present(cfg) {
      setControls(cfg);
      try {
        draw(cfg);
      } catch (refusal) {
        host.textContent = "";
        problem.textContent = "This view cannot be shown: " + refusal.message;
      }
    }

    /* The address fragment, when it is a saved view (isViewFragment): the view to show, or, when
     * it cannot be read, the default view and a note saying so. Any other address is left alone:
     * the Breakdown and its note stay as they are. */
    function fromAddress(initial) {
      var raw = currentFragment();
      if (!isViewFragment(raw)) {
        if (initial) { present(normalize(DEFAULT_BREAKDOWN)); }
        return;
      }
      var cfg = decodeView(raw);
      fragmentNote.textContent = "";
      if (cfg === null) {
        fragmentNote.appendChild(el("p", FRAGMENT_NOTE, "bad"));
        present(normalize(DEFAULT_BREAKDOWN));
        return;
      }
      present(cfg);
    }

    [first, second, across, measureBox].forEach(function (select) {
      ["change", "input"].forEach(function (name) { select.addEventListener(name, function () { change(); }); });
    });

    setControls(normalize(DEFAULT_BREAKDOWN));
    if (typeof window !== "undefined" && window && typeof window.addEventListener === "function") {
      window.addEventListener("hashchange", function () { fromAddress(false); });
    }
    return {
      show: function (config) {
        var cfg = normalize(config);
        setControls(cfg);
        var b = draw(cfg);
        fragmentNote.textContent = "";
        writeFragment(b.result.config);
        return b;
      },
      start: function () { fromAddress(true); return drawn; },
      current: function () { return drawn; },
      decode: function (raw) { return decodeView(raw); }
    };
  }

  /* ---- sessions:the list of sessions in a period, each linked to its drill-down ---- */

  var SESSIONS_SHOWN = 200;
  var DRILL_VERSION = "drill1";
  var DRILL_KEYS = ["i", "s"];
  var DRILL_NOTE = "The address fragment could not be read, so it was ignored.";

  /* The drill-down in the address fragment: "drill1" and ";"-separated fields.
   *   i=<code>   the session's dictionary index (or -1 for the records that name no session)
   *   s=1        include synthetic records (left out for off)
   * It follows the Breakdown fragment's rules: only this script's words, numbers and the
   * characters of FRAGMENT_CHARS, no field twice, an index inside the dictionary, else the
   * whole fragment is ignored. A session's id string is never written to the address. */
  function drillFragment(code, synthetic) {
    return DRILL_VERSION + ";i=" + String(code) + (synthetic ? ";s=1" : "");
  }

  function isDrillFragment(raw) {
    var text = String(raw);
    if (text.charAt(0) === "#") { text = text.slice(1); }
    return text === DRILL_VERSION || text.indexOf(DRILL_VERSION + ";") === 0;
  }

  /* The drill a fragment holds ({code, includeSynthetic}), or null for anything else. */
  function decodeDrill(raw, table) {
    var fields = fragmentFields(raw, DRILL_VERSION, DRILL_KEYS);
    if (fields === null) { return null; }
    var names = table.dicts.session;
    if (!Array.isArray(names)) { return null; }
    var out = { code: null, includeSynthetic: false };
    for (var i = 0; i < fields.length; i++) {
      var key = fields[i][0];
      var value = fields[i][1];
      if (key === "i") {
        var code = fragmentCode(value, -1, names.length);
        if (code === null) { return null; }
        out.code = code;
      } else if (key === "s") {
        if (value !== "1") { return null; }
        out.includeSynthetic = true;
      } else {
        return null;
      }
    }
    return out.code === null ? null : out;
  }

  /* The labels of the distinct dictionary values a column holds over some rows, in name order. */
  function distinctLabels(table, name, codes) {
    var names = table.dicts[name];
    if (!Array.isArray(names)) { refuse("dictionary for " + name + " is missing"); }
    var list = Object.keys(codes).map(Number);
    list.sort(function (a, b) {
      if ((a < 0) !== (b < 0)) { return a < 0 ? 1 : -1; }
      var sa = a < 0 ? "" : String(names[a]);
      var sb = b < 0 ? "" : String(names[b]);
      return sa === sb ? 0 : (sa < sb ? -1 : 1);
    });
    return list.map(function (code) { return code < 0 ? NONE_LABEL : valueText(names[code]); });
  }

  /* The sessions with a record in the period and filters: each with its harness, agent and
   * model values, and the engine-resolved figures of its records in the period, summed per
   * basis (never added across bases). The total is the Overview's total for the same period. */
  function sessionList(table, config) {
    var spec = config || {};
    var cfg = normalize({
      down: ["session"], measure: "records", period: spec.period,
      includeSynthetic: spec.includeSynthetic, filters: spec.filters
    });
    var result = pivot(table, cfg);
    var picked = selectedRows(table, cfg);
    var held = Object.create(null);
    var sessions = column(table, "session");
    var attrs = ["harness", "agent", "model"].map(function (name) {
      var codes = column(table, name);
      var size = table.dicts[name].length;
      return { name: name, codes: codes, size: size };
    });
    picked.list.forEach(function (i) {
      var key = String(sessions[i]);
      if (!held[key]) { held[key] = { harness: {}, agent: {}, model: {} }; }
      attrs.forEach(function (a) { held[key][a.name][checkedCode(a.name, a.codes[i], a.size, -1)] = true; });
    });
    return {
      config: cfg, range: result.range, synthetic_left_out: result.synthetic_left_out,
      records: result.records, total: result.total,
      lines: result.lines.map(function (line) {
        var mine = held[line.keys[0]];
        return {
          code: Number(line.keys[0]), label: line.labels[0], figures: line.figures,
          harness: distinctLabels(table, "harness", mine.harness),
          agent: distinctLabels(table, "agent", mine.agent),
          model: distinctLabels(table, "model", mine.model)
        };
      })
    };
  }

  var SESSION_HEADERS = ["Session", "Harness", "Agent", "Model", "Records", "Turns", "Metered (USD)",
    "API-Equivalent (USD)", "Unstated Basis (USD)"];

  function sessionCells(label, listed, figures) {
    return [label, listed.harness.join(", "), listed.agent.join(", "), listed.model.join(", "),
      measureText("records", figures), measureText("turns", figures), moneyText(figures, "metered"),
      moneyText(figures, "api_equivalent"), moneyText(figures, "unstated")];
  }

  /* The table the list shows, as text; code is the session's dictionary index, for its link. */
  function sessionTable(list) {
    var none = { harness: [], agent: [], model: [] };
    return {
      headers: SESSION_HEADERS,
      codes: list.lines.map(function (line) { return line.code; }),
      body: list.lines.map(function (line) { return sessionCells(line.label, line, line.figures); })
        .concat([sessionCells(TOTAL_LABEL, none, list.total)]),
      numericFrom: 4
    };
  }

  /* The link to a session's drill-down: the in-page anchor above, its target the fragment made
   * from the session's index (a number) and nothing else. */
  function drillLink(code, synthetic, text) {
    var id = drillFragment(code, synthetic);
    return anchor(text, id);
  }

  /* At phone width the Sessions table is drawn in two rows (twoRowTable, narrow): Session, Records
   * and Metered (USD) stay in the row, the rest go in the +/- second row. A wider screen keeps the
   * full table. */
  var SESSIONS_PRIMARY = [0, 4, 6];

  function sessionTableNode(model, synthetic, shown) {
    var rows = [];
    model.body.forEach(function (row, r) { if (r < shown || r === model.body.length - 1) { rows.push(r); } });
    var two = twoRowTable(model, SESSIONS_PRIMARY, true, function (r, text) {
      return r < model.codes.length ? drillLink(model.codes[r], synthetic, text) : document.createTextNode(String(text));
    }, rows);
    var holder = el("div", null, "twotable");
    holder.appendChild(two.all);
    holder.appendChild(two.table);
    return holder;
  }

  /* The Sessions screen: a period, the filters of the Breakdown, and the list. Its controls have
   * their own names (sessions-...), and it keeps nothing in the address. */
  function sessionsScreen(app, data, doc) {
    var header = doc.header || {};
    var root = el("section", null, "panel");
    root.appendChild(sectionHeading("Sessions", "sessions", true));
    var settings = controlsPanel("1. Choose the period");
    root.appendChild(settings.node);
    var controls = settings.controls;
    var period = periodControls(controls, {
      ctl: "sessions", mode: "Sessions period", anchor: "Sessions day in the period",
      from: "Sessions first day", to: "Sessions last day"
    }, header.tz, latestDay(data), function () { change(); });

    var synthetic = el("input");
    synthetic.setAttribute("type", "checkbox");
    synthetic.setAttribute("aria-label", "Include synthetic records in the sessions");
    synthetic.setAttribute("data-ctl", "sessions-synthetic");
    synthetic.checked = false;
    ["change", "input"].forEach(function (name) { synthetic.addEventListener(name, function () { change(); }); });
    var syntheticField = el("label", null, "field");
    syntheticField.setAttribute("id", "sessions-synthetic");
    syntheticField.appendChild(synthetic);
    if (syntheticHeld(data, doc).flagged > 0) {
      syntheticField.appendChild(el("span", "Include synthetic records"));
    } else {
      syntheticField.hidden = true;
    }
    controls.appendChild(syntheticField);

    var choiceCache = Object.create(null);
    function choicesOf(id) {
      if (!choiceCache[id]) { choiceCache[id] = dimensionChoices(data, dimension(id)); }
      return choiceCache[id];
    }
    var pickers = Object.create(null);
    DIMENSIONS.forEach(function (dim) {
      pickers[dim.id] = makePicker(dim, choicesOf, function () { change(); }, "sessions-");
      settings.filters.appendChild(pickers[dim.id].node);
    });

    var problem = el("p", null, "bad");
    root.appendChild(problem);
    var host = el("div");
    root.appendChild(host);
    app.appendChild(root);

    var drawn = null;

    function controlConfig() {
      var spec = period.state;
      var filters = {};
      DIMENSIONS.forEach(function (dim) {
        var chosen = pickers[dim.id].keys();
        if (chosen.length) { filters[dim.id] = chosen; }
      });
      return {
        period: { mode: spec.mode, anchor: spec.anchor, from: spec.from, to: spec.to },
        includeSynthetic: synthetic.checked, filters: filters
      };
    }

    function notes(list) {
      var shown = [];
      var range = list.range;
      shown.push(el("p",
        (range.from === null ? "" : "From " + range.from + " to " + range.to + " (days in the " + String(header.tz) +
          " time zone). ") + count(list.lines.length) + " sessions, " + count(list.records) + " records. Pick a " +
        "session to see its turns below; records with no session are grouped under (none).", "note"));
      shown.push(el("p",
        "A figure marked (incomplete) is a minimum: part of its cost is missing. The drill-down shows every " +
        "record of a session, even outside the period. Turns is the sum of the turn counts of the " +
        "turn records; in a session with numbered turns, a row with no turn number (a session record, an auxiliary call) and a child turn are not counted.",
        "note"));
      if (list.synthetic_left_out > 0) {
        shown.push(el("p", count(list.synthetic_left_out) + " synthetic record(s) left out of this list.", "note"));
      }
      if (list.lines.length > SESSIONS_SHOWN) {
        shown.push(el("p", "Showing the first " + count(SESSIONS_SHOWN) + " of " + count(list.lines.length) +
          " session groups, in name order; narrow the period or the filters to see the rest. The total row " +
          "covers all of them.", "note"));
      }
      return shown;
    }

    function draw(config) {
      var list = sessionList(data, config);
      var model = sessionTable(list);
      drawn = { list: list, table: model };
      problem.textContent = "";
      host.textContent = "";
      host.appendChild(showingBar(count(list.lines.length) + " sessions, " + count(list.records) + " records",
        list.config.filters, choicesOf));
      host.appendChild(sessionTableNode(model, list.config.includeSynthetic, SESSIONS_SHOWN));
      notesBelow(host, notes(list));
      return drawn;
    }

    function change() {
      host.textContent = "";
      var cfg = controlConfig();
      var range = periodRange(cfg.period);
      if (range.error) { problem.textContent = range.error; return; }
      try {
        draw(cfg);
      } catch (refusal) {
        host.textContent = "";
        problem.textContent = "This list cannot be shown: " + refusal.message;
      }
    }

    function setControls(cfg) {
      synthetic.checked = cfg.includeSynthetic;
      DIMENSIONS.forEach(function (dim) { pickers[dim.id].set(cfg.filters[dim.id] || []); });
      var latest = latestDay(data);
      period.set(Object.assign({ anchor: latest, from: latest, to: latest }, cfg.period));
    }

    setControls({ includeSynthetic: false, filters: {}, period: { mode: "all" } });
    return {
      show: function (config) {
        var cfg = normalize({ down: ["session"], measure: "records", period: (config || {}).period,
          includeSynthetic: (config || {}).includeSynthetic, filters: (config || {}).filters });
        setControls(cfg);
        return draw(cfg);
      },
      start: function () { change(); return drawn; },
      current: function () { return drawn; }
    };
  }

  /* ---- the session drill-down: every record of one session, nested, with its figures ----
   * Nothing is resolved here. The records are the engine's current records of the session; a
   * record's parent is read from its parent_request ordinal, its way of being counted from the
   * engine's verdict, and every figure is a plain sum of the columns. */

  /* The engine's verdict kinds, in the order of the data document's verdict column (the
   * document names them in its contract, not in its body). */
  var VERDICT_KINDS = ["booked", "included", "in-parent", "for-parent", "own", "empty", "in-reported-session"];
  var VERDICT_NOTES = {
    "booked": "",
    "included": "tokens and cost are the parent's",
    "in-parent": "its cost is inside the parent's figure",
    "for-parent": "estimated in place of the parent's unknown cost",
    "own": "its cost is unknown; estimated from its tokens",
    "empty": "its cost is unknown and it has no tokens to estimate from",
    "in-reported-session": "its cost is unknown; the session reports a figure"
  };
  var INCLUSION_OF = { "included": "included_in_parent", "in-parent": "cost_in_parent", "for-parent": "cost_in_parent" };
  var INCLUDED_TEXT = "included in parent";
  var IN_PARENT_TEXT = "in parent's figure";
  var NO_SESSION_NOTE = "(none) holds the records that name no session.";

  /* The records of one session in the order a reader follows them: the records no record of the
   * session is the parent of come first-level, by turn index and then by place in the engine's
   * order; each record's children follow it, in the same order. A record whose parent is itself,
   * or whose parent chain loops, is listed at the first level and marked. hidden holds the rows of
   * the session the synthetic switch leaves out: a record whose parent is one of them is listed at
   * the first level and marked as such, not as having its parent in another session. */
  function drillOrder(table, rows, hidden) {
    var request = column(table, "request");
    var parent = column(table, "parent_request");
    var turn = column(table, "turn_index");
    var firstOf = Object.create(null);
    rows.forEach(function (i) {
      if (!Object.prototype.hasOwnProperty.call(firstOf, request[i])) { firstOf[request[i]] = i; }
    });
    var hiddenRequest = Object.create(null);
    hidden.forEach(function (i) { hiddenRequest[request[i]] = true; });
    function parentAway(p, at, i) {
      if (p === -1) { return "none"; }
      if (p === -2) { return "not-in-input"; }
      if (at === i) { return "loop"; }
      return hiddenRequest[p] === true ? "synthetic-left-out" : "other-session";
    }
    function before(a, b) {
      if (turn[a] !== turn[b]) {
        if (turn[a] === null) { return 1; }
        if (turn[b] === null) { return -1; }
        return turn[a] < turn[b] ? -1 : 1;
      }
      return a - b;
    }
    var kids = Object.create(null);
    var top = [];
    var state = Object.create(null);
    rows.forEach(function (i) {
      var p = parent[i];
      var at = p >= 0 && Object.prototype.hasOwnProperty.call(firstOf, p) ? firstOf[p] : -1;
      if (at >= 0 && at !== i) {
        (kids[at] = kids[at] || []).push(i);
        state[i] = { parentRow: at, parent: "in-session" };
      } else {
        top.push(i);
        state[i] = { parentRow: null, parent: parentAway(p, at, i) };
      }
    });
    var out = [];
    var seen = Object.create(null);
    function walkFrom(start, depth) {
      var stack = [[start, depth]];
      while (stack.length) {
        var item = stack.pop();
        var row = item[0];
        if (seen[row]) { continue; }
        seen[row] = true;
        out.push({ row: row, depth: item[1], parentRow: state[row].parentRow, parent: state[row].parent });
        var held = (kids[row] || []).slice().sort(before);
        for (var k = held.length - 1; k >= 0; k--) { stack.push([held[k], item[1] + 1]); }
      }
    }
    top.sort(before).forEach(function (i) { walkFrom(i, 0); });
    rows.slice().sort(before).forEach(function (i) {      /* a loop of parents: never reached from a first-level record */
      if (!seen[i]) {
        state[i] = { parentRow: null, parent: "loop" };
        walkFrom(i, 0);
      }
    });
    return out;
  }

  /* One session's drill-down: its records in order with their own figures, and the session's totals
   * (the plain sum of all of them: each record once, so nothing is added twice). */
  function drill(table, code, includeSynthetic) {
    var names = table.dicts.session;
    if (!Array.isArray(names)) { refuse("dictionary for session is missing"); }
    checkedCode("session", code, names.length, -1);
    var sessions = column(table, "session");
    var synthetic = column(table, "synthetic");
    var rows = [];
    var hidden = [];
    var left = 0;
    for (var i = 0; i < table.n; i++) {
      if (sessions[i] !== code) { continue; }
      if (synthetic[i] && !includeSynthetic) { left += 1; hidden.push(i); continue; }
      rows.push(i);
    }
    var c = sumColumns(table);
    var verdicts = column(table, "verdict");
    var outcomes = column(table, "outcome");
    var partial = column(table, "partial");
    var turn = column(table, "turn_index");
    var grade = column(table, "grade");
    var tagReader = dimensionReader(table, dimension("tag"));
    var outcomeNames = table.dicts.outcome;
    var total = aggNew();
    rows.forEach(function (row) { aggAdd(total, c, row); });
    var order = drillOrder(table, rows, hidden);
    var entries = order.map(function (o) {
      var single = aggNew();
      aggAdd(single, c, o.row);
      var kind = VERDICT_KINDS[checkedCode("verdict", verdicts[o.row], VERDICT_KINDS.length, 0)];
      var outcome = checkedCode("outcome", outcomes[o.row], outcomeNames.length, -1);
      var keys = tagReader.keys(o.row);
      return {
        row: o.row, depth: o.depth, parent_row: o.parentRow, parent: o.parent,
        turn_index: turn[o.row], inclusion: INCLUSION_OF[kind] || "separate", verdict: kind,
        outcome: outcome === -1 ? NONE_LABEL : valueText(outcomeNames[outcome]),
        tags: keys.length === 1 && keys[0] === "-1" ? [] : keys.map(function (k) { return tagReader.label(k); }).sort(),
        partial: partial[o.row] === 1, grade: grade[o.row], figures: summarize(single)
      };
    });
    var looped = entries.filter(function (e) { return e.parent === "loop"; }).length;
    return {
      code: code, label: code === -1 ? NONE_LABEL : valueText(names[code]),
      includeSynthetic: includeSynthetic === true, synthetic_left_out: left,
      records: rows.length, entries: entries, looped: looped, total: summarize(total)
    };
  }

  var DRILL_HEADERS = ["Row", "Turn index", "Under row", "Parent inclusion", "Outcome", "Tags", "Note",
    "Tokens: input", "Tokens: output", "Tokens: cache read", "Tokens: cache write",
    "of which reasoning (part of output, not added)", "Metered (USD)", "API-Equivalent (USD)",
    "Unstated basis (USD)", "Estimate (USD, list price)"];
  var DRILL_NUMERIC_FROM = 7;
  /* The columns kept in a drill-down row: Row, Turn Index, Outcome, Tags, Metered and Estimate;
   * the rest go in its second row (twoRowTable). */
  var DRILL_PRIMARY = [0, 1, 4, 5, 12, 15];

  function underText(e) {
    if (e.parent === "in-session") { return String(e.parent_row); }
    if (e.parent === "none") { return "none"; }
    if (e.parent === "not-in-input") { return "parent not in this input"; }
    if (e.parent === "loop") { return "parent chain loops"; }
    if (e.parent === "synthetic-left-out") { return "parent is synthetic, left out"; }
    return "parent in another session";
  }

  function noteText(e) {
    var bits = [];
    if (VERDICT_NOTES[e.verdict]) { bits.push(VERDICT_NOTES[e.verdict]); }
    if (e.partial) { bits.push("cost is partial"); }
    if (e.grade !== null) { bits.push("grade " + String(e.grade) + "/5"); }
    return bits.join("; ");
  }

  /* A cell of a record's own figure: what the record books, or why it books nothing. */
  function figureCells(e, form) {
    var s = e.figures;
    if (e.verdict === "included") {
      return TOKEN_KINDS.map(function () { return INCLUDED_TEXT; })
        .concat(["metered", "api_equivalent", "unstated", "estimate"].map(function () { return INCLUDED_TEXT; }));
    }
    var money = ["metered", "api_equivalent", "unstated"].map(function (key) {
      return e.verdict === "in-parent" && s[key] === null && !s.not_exact[key] ? IN_PARENT_TEXT : moneyText(s, key, form);
    });
    return TOKEN_KINDS.map(function (kind) { return tokenText(s, kind, form); })
      .concat(money, [moneyText(s, "estimate", form)]);
  }

  /* The drill-down's table: per record and per turn, so four places on the page (DETAIL_FORM);
   * its CSV is written in RAW_FORM, as it always was. */
  function drillTable(d, form) {
    var blanks = ["", "", "", "", "", ""];
    var body = d.entries.map(function (e) {
      var nest = "";
      for (var k = 0; k < e.depth; k++) { nest += "↳ "; }
      return [nest + String(e.row), e.turn_index === null ? "none" : String(e.turn_index), underText(e), e.inclusion,
        e.outcome, e.tags.length ? e.tags.join(", ") : "", noteText(e)].concat(figureCells(e, form));
    });
    var s = d.total;
    var totalCells = TOKEN_KINDS.map(function (kind) { return tokenText(s, kind, form); })
      .concat(["metered", "api_equivalent", "unstated", "estimate"].map(function (key) { return moneyText(s, key, form); }));
    body.push([TOTAL_LABEL].concat(blanks, totalCells));
    var headers = DRILL_HEADERS.map(function (h) { return columnName(h, form); });
    return { headers: headers, body: body, numericFrom: DRILL_NUMERIC_FROM };
  }

  /* The lines that say what version 1 of the data carries for this view, and what it does not. */
  function drillNotes(d, doc) {
    var notes = [];
    notes.push(el("p", count(d.records) + " record(s) in this session" +
      (d.synthetic_left_out > 0 ? " (" + count(d.synthetic_left_out) + " synthetic record(s) left out)" : "") +
      ". " + (d.code === -1 ? NO_SESSION_NOTE + " " : "") +
      "Records are listed by turn index, in the engine's order within a turn index, each record's children " +
      "under it.", "note"));
    notes.push(el("p",
      "Metered, API-Equivalent and unstated-basis cost are separate columns and are never added. A figure marked " +
      "(incomplete) is a lower bound for its basis. A record included in its parent has no figure of its own, and a " +
      "record whose cost is in its parent's is not added again: each record is counted once.", "note"));
    notes.push(el("p",
      "Turn index space: data version 1 does not carry it, so turn indexes are shown as the records give them.", "note"));
    var superseded = ((doc.health || {}).counts || {}).records_superseded;
    notes.push(el("p",
      "Restated records: data version 1 does not carry which record superseded which, so \"restated from\" cannot be " +
      "shown; a superseded record is never counted" +
      (typeof superseded === "number" ? " (" + count(superseded) + " record(s) in the input were superseded)." : "."), "note"));
    notes.push(el("p",
      "Metering gaps: not available yet; this version can't tell whether any usage went unrecorded.", "note"));
    if (d.looped > 0) {
      notes.push(el("p", count(d.looped) + " record(s) name a parent that leads back to themselves; they are listed " +
        "at the first level.", "bad"));
    }
    return notes;
  }

  function currentAddress() {
    return typeof location !== "undefined" && location && typeof location.hash === "string" ? location.hash : "";
  }

  /* The Session drill-down screen. It draws the session the address fragment names (drillFragment),
   * and the one the Sessions list links to. */
  function drillScreen(app, data, doc) {
    var header = doc.header || {};
    var root = el("section", null, "panel");
    /* Focus moves here when a session link opens the drill-down (focusable by script only). */
    var heading = sectionHeading("Session Drill-Down", "session-drill-down");
    heading.setAttribute("tabindex", "-1");
    root.appendChild(heading);
    var fragmentNote = el("div");
    root.appendChild(fragmentNote);
    var host = el("div");
    root.appendChild(host);
    app.appendChild(root);
    var drawn = null;

    function viewRow(d) {
      return [
        "Session: " + d.label,
        "Synthetic records: " + (d.includeSynthetic ? "included" : "left out"),
        "Time zone: " + String(header.tz),
        "Records: " + String(d.records),
        "Turn index space: not carried by data version 1",
        "Metering gaps: not carried by data version 1"
      ];
    }

    function draw(code, includeSynthetic) {
      var d = drill(data, code, includeSynthetic);
      var model = drillTable(d, DETAIL_FORM);
      var raw = drillTable(d, RAW_FORM);
      drawn = { drill: d, table: model, csvTable: raw, csv: toCsv(raw) };
      drawn.viewCsv = toCsv({ headers: viewRow(d), body: [raw.headers].concat(raw.body) });
      host.textContent = "";
      host.appendChild(el("h3", "Session: " + d.label));
      host.appendChild(tableWrap("Session drill-down table", model, DRILL_PRIMARY));
      notesBelow(host, drillNotes(d, doc));
      var button = el("button", "Download CSV");
      button.setAttribute("type", "button");
      button.setAttribute("data-ctl", "download-drill-csv");
      button.addEventListener("click", function () { downloadCsv(host, drawn.viewCsv, SESSION_CSV_FILE); });
      host.appendChild(button);
      return drawn;
    }

    function present(code, includeSynthetic) {
      try {
        return draw(code, includeSynthetic);
      } catch (refusal) {
        drawn = null;
        host.textContent = "";
        host.appendChild(el("p", "This session cannot be shown: " + refusal.message, "bad"));
        return null;
      }
    }

    function showNone() {
      host.textContent = "";
      host.appendChild(el("p", "Choose a session in the Sessions table above to see its turns here.", "note"));
    }

    function fromAddress(initial) {
      var raw = currentAddress();
      if (!isDrillFragment(raw)) {
        if (initial) { showNone(); }
        return;
      }
      fragmentNote.textContent = "";
      var cfg = decodeDrill(raw, data);
      if (cfg === null) {
        fragmentNote.appendChild(el("p", DRILL_NOTE, "bad"));
        if (initial) { showNone(); }
        return;
      }
      present(cfg.code, cfg.includeSynthetic);
      if (!initial && typeof root.scrollIntoView === "function") { root.scrollIntoView(); }
      if (!initial && typeof heading.focus === "function") { heading.focus(); }
    }

    if (typeof window !== "undefined" && window && typeof window.addEventListener === "function") {
      window.addEventListener("hashchange", function () { fromAddress(false); });
    }
    return {
      show: function (code, includeSynthetic) {
        fragmentNote.textContent = "";
        return present(code, includeSynthetic === true);
      },
      start: function () { fromAddress(true); return drawn; },
      current: function () { return drawn; }
    };
  }

  /* ---- the Quality screen: cost against grade, by project, agent and model ----
   * Nothing is resolved here. A row's grade is the engine's latest grade for its request
   * (the grade column); a group is a set of rows and a figure is a plain sum of their
   * columns, on the page's one money path. The three bases stay three figures, a share of
   * spend is always one basis's, and the cost-share columns are read by the project groups
   * only (a reserved key, split by turn shares: a turn's share is in its own grade's row of
   * its own project); agent and model are read by record. It shows grades and ranks nobody: groups are listed by
   * cost, never by grade, and no figure names a better or a worse group. */

  var QUALITY_DIMS = [["project", "Project"], ["agent", "Agent"], ["model", "Model"]];
  var QUALITY_SHOWN = 200;
  var GRADE_SCALE = 5;
  var GRADE_KEYS = ["1", "2", "3", "4", "5", "u"];
  var UNGRADED_TEXT = "Ungraded";

  function gradeBucket(value) {
    if (value === null) { return "u"; }
    if (typeof value !== "number" || Math.floor(value) !== value || value < 1 || value > GRADE_SCALE) {
      refuse("column grade holds " + String(JSON.stringify(value)).slice(0, 40) + ", which is not a grade from 1 to " +
        GRADE_SCALE);
    }
    return String(value);
  }

  /* One group's exact money for one basis (moneyOver's shape), from its running sum. */
  function aggMoney(agg, key) {
    var m = agg.money[key];
    var nano = m.known && !m.notExact ? moneyNano(m) : null;
    return {
      nano: nano === null ? null : String(nano), not_exact: m.notExact,
      usd: nano === null ? null : Number(nano) / NANO_PER_USD
    };
  }

  function qualityGroup() {
    var g = { all: aggNew(), by: {} };
    GRADE_KEYS.forEach(function (k) { g.by[k] = aggNew(); });
    return g;
  }

  function qualityShape(g) {
    var out = {
      records: g.all.records, ungraded: g.by.u.records, graded: g.all.records - g.by.u.records,
      figures: summarize(g.all), ungraded_figures: summarize(g.by.u),
      money: {}, ungraded_money: {}, grades: {}
    };
    BASE_KEYS.forEach(function (key) {
      out.money[key] = aggMoney(g.all, key);
      out.ungraded_money[key] = aggMoney(g.by.u, key);
    });
    GRADE_KEYS.forEach(function (k) {
      out.grades[k] = { records: g.by[k].records, figures: summarize(g.by[k]) };
    });
    return out;
  }

  /* Default order: by cost, each basis its own key (metered, then API-Equivalent, then unstated;
   * larger first, no figure last), then by name. The bases are compared one at a time and never
   * added. Never by grade. */
  function nanoOrNull(money) { return money.nano === null ? null : BigInt(money.nano); }

  function costOrder(a, b) {
    for (var k = 0; k < BASE_KEYS.length; k++) {
      var va = nanoOrNull(a.money[BASE_KEYS[k]]);
      var vb = nanoOrNull(b.money[BASE_KEYS[k]]);
      if (va !== vb) {
        if (va === null) { return 1; }
        if (vb === null) { return -1; }
        return va > vb ? -1 : 1;
      }
    }
    if (a.text !== b.text) { return a.text < b.text ? -1 : 1; }
    return a.key < b.key ? -1 : (a.key > b.key ? 1 : 0);
  }

  function qualityView(table) {
    var c = sumColumns(table);
    var buckets = new Array(table.n);
    for (var i = 0; i < table.n; i++) { buckets[i] = gradeBucket(c.grade[i]); }
    function add(g, row, shares) {
      aggAdd(g.all, c, row);
      aggAdd(g.by[buckets[row]], c, row);
      if (shares) {
        aggShares(g.all, c, row, true);
        aggShares(g.by[buckets[row]], c, row, true);
      }
    }
    /* overall: each record by its own cost, the total row of every dimension below. byGrade:
     * the same records split by turn shares, as By project is (a turn's share of its session's
     * cost is under the turn's own grade, the session's grade keeps the rest): the overall
     * table. The shares move money between grades and never change the sum. */
    var overall = qualityGroup();
    var byGrade = qualityGroup();
    for (var r = 0; r < table.n; r++) {
      add(overall, r, false);
      add(byGrade, r, true);
    }
    var total = qualityShape(overall);
    var dims = QUALITY_DIMS.map(function (d) {
      var reader = dimensionReader(table, dimension(d[0]));
      var shares = readsShares(d[0]);
      var groups = new Map();
      for (var row = 0; row < table.n; row++) {
        reader.keys(row).forEach(function (key) {
          if (!groups.has(key)) { groups.set(key, qualityGroup()); }
          add(groups.get(key), row, shares);
        });
      }
      var list = Array.from(groups.keys()).map(function (key) {
        var shaped = qualityShape(groups.get(key));
        shaped.key = key;
        shaped.label = reader.label(key);
        shaped.text = reader.sortText(key);
        return shaped;
      });
      list.sort(costOrder);
      return { id: d[0], label: d[1], groups: list, shown: Math.min(list.length, QUALITY_SHOWN), total: total };
    });
    return { records: table.n, total: total, by_grade: qualityShape(byGrade), dims: dims };
  }

  function qualityShare(shape, key) {
    return spendShare({
      untagged: shape.ungraded_money[key].usd, of: shape.money[key].usd,
      untagged_money: shape.ungraded_money[key], of_money: shape.money[key]
    });
  }

  function gradeText(k) { return k === "u" ? UNGRADED_TEXT : k + " of " + GRADE_SCALE; }

  function gradeCells(shape, k) {
    var g = shape.grades[k];
    return [count(g.records), moneyText(g.figures, "metered"), moneyText(g.figures, "api_equivalent"),
      moneyText(g.figures, "unstated")];
  }

  /* The tables the screen shows, as text. */
  function qualityTables(view) {
    var out = { overall: null, dims: [] };
    out.overall = {
      label: "Cost against grade, all records",
      headers: ["Grade", "Records", "Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"],
      body: GRADE_KEYS.map(function (k) { return [gradeText(k)].concat(gradeCells(view.by_grade, k)); })
        .concat([[TOTAL_LABEL, count(view.by_grade.records), moneyText(view.by_grade.figures, "metered"),
          moneyText(view.by_grade.figures, "api_equivalent"), moneyText(view.by_grade.figures, "unstated")]]),
      numericFrom: 1
    };
    view.dims.forEach(function (dim) {
      var shown = dim.groups.slice(0, dim.shown);
      var summary = {
        label: "Quality by " + dim.label.toLowerCase() + ": summary",
        headers: [dim.label, "Records", "Graded Records", "Ungraded Records", "Metered (USD)",
          "Metered Ungraded Share", "API-Equivalent (USD)", "API-Equivalent Ungraded Share",
          "Unstated Basis (USD)", "Unstated Ungraded Share"],
        body: shown.map(function (g) { return summaryCells(g.label, g); })
          .concat([summaryCells(TOTAL_LABEL, dim.total)]),
        numericFrom: 1
      };
      var split = {
        label: "Quality by " + dim.label.toLowerCase() + ": cost by grade",
        headers: [dim.label, "Grade", "Records", "Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"],
        body: [],
        numericFrom: 2
      };
      shown.forEach(function (g) {
        GRADE_KEYS.forEach(function (k) {
          if (g.grades[k].records) { split.body.push([g.label, gradeText(k)].concat(gradeCells(g, k))); }
        });
      });
      out.dims.push({ id: dim.id, summary: summary, split: split });
    });
    return out;
  }

  function summaryCells(label, g) {
    return [label, count(g.records), count(g.graded), count(g.ungraded),
      moneyText(g.figures, "metered"), qualityShare(g, "metered"),
      moneyText(g.figures, "api_equivalent"), qualityShare(g, "api_equivalent"),
      moneyText(g.figures, "unstated"), qualityShare(g, "unstated")];
  }

  var QUALITY_NOTES = [
    "Grades run from 1 to 5 and are given by a person, one reply at a time; most replies are never graded, " +
      "and that is normal. Groups are listed by cost, not by grade.",
    "Ungraded share: the part of each kind of cost spent on replies nobody graded.",
    "Cost columns are never added together. A project's cost follows each turn's project tag; agents and models " +
      "are counted per record."
  ];

  /* A Quality dimension's tables in two rows (twoRowTable): the group, Records, Graded Records and
   * Metered (USD) stay in the summary's row; the group, Grade, Records and Metered (USD) in the
   * cost-by-grade row. The summary's second row holds Ungraded Records, Metered Ungraded Share,
   * API-Equivalent (USD), API-Equivalent Ungraded Share, Unstated Basis (USD) and Unstated Ungraded
   * Share; the cost-by-grade's holds API-Equivalent (USD) and Unstated Basis (USD). */
  var QUALITY_SUMMARY_PRIMARY = [0, 1, 2, 4];
  var QUALITY_SPLIT_PRIMARY = [0, 1, 2, 3];

  var BY_GRADE_SHARES_NOTE = "When the turns of one session carry different tags, each turn's share of the " +
    "session's cost goes to that turn's own group; whatever is left stays with the session's group.";

  /* primary (optional): the columns kept in the row; the table is then drawn in two rows (narrow:
   * only at phone width). */
  function tableWrap(label, model, primary, narrow) {
    var wrap = el("div", null, "tablewrap");
    wrap.setAttribute("tabindex", "0");
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", label);
    if (!primary) {
      wrap.appendChild(table(model.headers, model.body, model.numericFrom, model.nowrap));
      return wrap;
    }
    /* in two rows, the Expand all / Collapse all button, then the region holding the table */
    var two = twoRowTable(model, primary, narrow === true);
    wrap.appendChild(two.table);
    var holder = el("div", null, "twotable");
    holder.appendChild(two.all);
    holder.appendChild(wrap);
    return holder;
  }

  function qualityScreen(app, data, doc) {
    var header = doc.header || {};
    var root = el("section", null, "panel");
    root.appendChild(sectionHeading("Quality", "quality"));
    var problem = el("p", null, "bad");
    root.appendChild(problem);
    var host = el("div");
    root.appendChild(host);
    app.appendChild(root);
    var drawn = null;

    function draw() {
      var view = qualityView(data);
      var tables = qualityTables(view);
      host.textContent = "";
      problem.textContent = "";
      host.appendChild(el("h3", "All Records By Grade", "qsub"));
      host.appendChild(tableWrap(tables.overall.label, tables.overall));
      notesBelow(host, QUALITY_NOTES.map(function (text) { return el("p", text, "note"); }).concat([
        el("p", count(view.records) + " record(s).", "note"),
        el("p", BY_GRADE_SHARES_NOTE, "note")]));
      tables.dims.forEach(function (t, i) {
        var dim = view.dims[i];
        host.appendChild(el("h3", "By " + dim.label, "qsub"));
        host.appendChild(tableWrap(t.summary.label, t.summary, QUALITY_SUMMARY_PRIMARY));
        host.appendChild(tableWrap(t.split.label, t.split, QUALITY_SPLIT_PRIMARY));
        notesBelow(host, [dim.groups.length > dim.shown
          ? el("p", "Showing the first " + count(dim.shown) + " of " + count(dim.groups.length) +
            " groups, by cost; the total row covers all of them.", "note") : null]);
      });
      drawn = { view: view, tables: tables };
      return drawn;
    }

    return {
      start: function () {
        try {
          draw();
        } catch (refusal) {
          drawn = null;
          host.textContent = "";
          problem.textContent = "This screen cannot be shown: " + refusal.message;
        }
        return drawn;
      },
      current: function () { return drawn; }
    };
  }

  /* ---- the Earned value screen (SPEC 9.3) ----
   * It reads only the data document's `ev`, the engine's own report. Every figure on it is the
   * string `ev` holds, shown to two decimal places (evPlaces: rounded half-even digit by digit,
   * on the string): nothing here adds, subtracts or divides, and no figure is parsed as a
   * number. The data keeps every digit. Each plan (one project in one cost basis) is its own block,
   * so a figure of one basis is never put beside the other's as a sum. A bound is said in its
   * own column. Every value reaches the page through el() (textContent) only. */

  var EV_NONE = "-";
  var EV_LOWER = "lower bound";
  var EV_UPPER = "upper bound";
  var EV_ID = "earned-value";
  var EV_NOTES = [
    "Each plan covers one project and one kind of cost.",
    "CPI (cost performance) is earned value \u00f7 actual cost: above 1 means under budget. SPI (schedule " +
      "performance) is earned value \u00f7 planned value: below 1 means behind schedule. 'n/a' means it can't be " +
      "worked out yet (no spend, or nothing due yet); 'unavailable' means the task has no planned dates. " +
      "Figures are in US dollars.",
    "When some costs are unknown or partial, actual cost (AC) is a minimum, and CPI is then a maximum.",
    "Task status: accepted (delivered and signed off), in progress (has spend, not yet accepted), planned " +
      "(no spend yet) or withdrawn."
  ];

  /* At phone width the Tasks and Worth It tables are drawn in two rows (twoRowTable, narrow): Task,
   * Status, Budget (USD) and AC (USD) stay in the Tasks row; Task, Baseline Value (USD), AC (USD) and
   * Leverage (Baseline / AC) in the Worth It row. A wider screen keeps the full tables. */
  var EV_TASKS_PRIMARY = [0, 1, 2, 6];
  /* The Status column (accepted, withdrawn, in progress, planned) stays on one line. */
  var EV_TASKS_NOWRAP = [1];
  var EV_WORTH_PRIMARY = [0, 1, 4, 6];

  function evText(value) {
    if (value === null || value === undefined) { return EV_NONE; }
    return typeof value === "string" ? value : String(value);
  }

  /* A ratio whose divisor is zero is "undefined" in the data; the page says n/a and why. */
  var EV_UNDEFINED = "undefined";
  var EV_NO_SPEND = "no spend yet";
  var EV_SPEND_NOT_KNOWN = "spend not known";
  var EV_NOTHING_PLANNED = "nothing planned yet";

  function evRatio(value, why) {
    return value === EV_UNDEFINED ? "n/a (" + why + ")" : evPlaces(value);
  }

  /* Why CPI has no value: no spend yet, or spend whose cost is not known (an AC of 0
   * that is only a lower bound, from records with a null or partial cost). */
  function evCpiWhy(ac) {
    return plainObject(ac).lower_bound === true ? EV_SPEND_NOT_KNOWN : EV_NO_SPEND;
  }

  /* A task's leverage: a stated-zero baseline ("no_human_effort" in the data) in words. */
  var EV_NO_HUMAN_EFFORT = "no_human_effort";
  var EV_NOTHING_MOVED = "No task's budget moved since version 1.";

  function evLeverage(value) {
    return value === EV_NO_HUMAN_EFFORT ? "n/a (no human effort stated)" : evRatio(value, EV_NO_SPEND);
  }

  /* A figure of the data, an exact decimal string, to EV_PLACES places: rounded half-even
   * on its digits, never through a float, so "18", "18.0", "0.4" and "10.831482" read
   * "18.00", "18.00", "0.40" and "10.83". Anything that is not such a string (a word, a
   * missing figure) is shown as evText shows it. */
  var EV_PLACES = 2;
  var EV_DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;

  function evPlaces(value) {
    var m = typeof value === "string" ? EV_DECIMAL.exec(value) : null;
    if (!m) { return evText(value); }
    var frac = m[3] || "";
    while (frac.length < EV_PLACES) { frac += "0"; }
    var digits = (m[2] + frac.slice(0, EV_PLACES)).split("");
    var rest = frac.slice(EV_PLACES);
    var first = rest.charAt(0);
    var odd = "13579".indexOf(digits[digits.length - 1]) !== -1;
    var up = first > "5" || (first === "5" && (/[1-9]/.test(rest.slice(1)) || odd));
    if (up) {
      var i = digits.length - 1;
      while (i >= 0 && digits[i] === "9") { digits[i] = "0"; i -= 1; }
      if (i < 0) { digits.unshift("1"); } else { digits[i] = "0123456789".charAt("0123456789".indexOf(digits[i]) + 1); }
    }
    var cut = digits.length - EV_PLACES;
    var shown = digits.slice(0, cut).join("").replace(/^0+(?=\d)/, "") + "." + digits.slice(cut).join("");
    return (m[1] === "-" && /[1-9]/.test(shown) ? "-" : "") + shown;
  }

  function evList(value) {
    return Array.isArray(value) ? value : [];
  }

  /* [cost, bound, records] of one spend: the cost to EV_PLACES places, the bound as held and the
   * records as a count, its thousands grouped (a missing count reads as evText says). */
  function evSpend(spend) {
    var s = plainObject(spend);
    return [evPlaces(s.cost_usd), s.lower_bound === true ? EV_LOWER : "",
      s.records === null || s.records === undefined ? evText(s.records) : count(s.records)];
  }

  function evBound(flag, word) { return flag === true ? word : ""; }

  /* A Figures value with its bound said on the value itself: "(at least)" on a lower bound,
   * "(at most)" on an upper bound. Only a figure is marked; an n/a or a missing value is not. */
  var EV_AT_LEAST = " (at least)";
  var EV_AT_MOST = " (at most)";
  var EV_MARKED_NOTE = "A value marked (at least) is a minimum: some of its costs are unknown or partial, " +
    "or a correction issued after the as-of time covers records on both sides of it. A ratio over it is " +
    "then a maximum, marked (at most).";

  function evMarked(text, flag, mark) {
    return flag === true && /^-?\d/.test(text) ? text + mark : text;
  }

  /* The deciding acceptance, as the data holds it: its seq, who, when, and a withdrawal. */
  function evAcceptance(acc) {
    if (acc === null || typeof acc !== "object") { return EV_NONE; }
    return "seq " + evText(acc.seq) + (acc.withdrawn === true ? " (withdrawal)" : "") + " by " +
      evText(acc.accepted_by) + " at " + evText(acc.accepted_at);
  }

  function evStatus(task) {
    if (task.accepted === true) { return "accepted"; }
    if (task.acceptance && task.acceptance.withdrawn === true) { return "withdrawn"; }
    if (task.ac && typeof task.ac.records === "number" && task.ac.records > 0) { return "in progress"; }
    return "planned";
  }

  /* A task's AC, like alr summary --by task, is split by turn shares (the data's spends carry
   * share_allocation when an allocated share is in them, and over_share_sessions when a
   * session's shares exceed its cost): one note per kind, naming the tasks and the split rows. */
  var EV_ALLOCATED_NOTE = "Part of the actual cost was split across a session's turns (by price, by token count " +
    "or another way), not measured per turn: ";
  var EV_OVER_SHARE_NOTE = "Turn shares exceed a session's cost, so this AC holds the session's negative " +
    "remainder (never clamped): ";

  function evShareNotes(m, plan) {
    var split = plainObject(plan.ac_split);
    var spends = evList(plan.tasks).map(function (t) { return ["task " + evText(t.task), t.ac]; });
    spends.push(["unassigned", split.unassigned], ["ambiguous", split.ambiguous]);
    evList(split.unplanned).forEach(function (u) { spends.push(["unplanned task " + evText(u.task), u]); });
    var allocated = [];
    var over = [];
    spends.forEach(function (pair) {
      var s = plainObject(pair[1]);
      var methods = plainObject(s.share_allocation);
      if (Object.keys(methods).length) {
        allocated.push(pair[0] + " (" + Object.keys(methods).sort().map(evText).join(", ") + ")");
      }
      if (typeof s.over_share_sessions === "number" && s.over_share_sessions > 0) { over.push(pair[0]); }
    });
    if (allocated.length) { m.notes.push(EV_ALLOCATED_NOTE + allocated.join("; ") + "."); }
    if (over.length) { m.notes.push(EV_OVER_SHARE_NOTE + over.join("; ") + "."); }
  }

  /* A plan's by_tag lists, in the page's order, with the key as the page names it. */
  var EV_TAG_KEYS = [["client", "Client"], ["cost_center", "Cost center"], ["work_type", "Type of work"]];
  var EV_BY_TAG_NOTE = "Each row is the tasks planned with that value (a client or cost center a task " +
    "does not name is its project's, from the project list) and their AC, joined by the task: tag. " +
    "Each key splits the same budget: the keys are never added together.";

  function evTable(label, headers, body, numericFrom, nowrap) {
    return { label: label, headers: headers, body: body, numericFrom: numericFrom, nowrap: nowrap };
  }

  /* A cost basis as the page shows it, in the page's one spelling. Only the shown text is
   * mapped: the data's keys and the `alr plan new --basis` command keep the data's value. */
  var BASIS_SHOWN = { "api-equivalent": "API-Equivalent" };

  function basisShown(basis) {
    var text = evText(basis);
    return Object.prototype.hasOwnProperty.call(BASIS_SHOWN, text) ? BASIS_SHOWN[text] : text;
  }

  function evPlanModel(plan, n, asOf) {
    var label = "Earned value plan " + n + ": ";
    var m = {
      title: "Project " + evText(plan.project) + ", " + titleCase(basisShown(plan.cost_basis) + " basis"),
      project: plan.project, basis: plan.cost_basis, status: plan.status, notes: [], parts: []
    };
    if (plan.status !== "in_force") {
      m.notes.push("No version of this plan is issued as of " + asOf + ": no figure is shown.");
      return m;
    }
    m.notes.push("Version " + evText(plan.plan_version) + " in force, issued " + evText(plan.issued_at) +
      " by " + evText(plan.issued_by) + ".");
    evList(plan.versions_missing).forEach(function (gap) {
      var g = evList(gap);
      m.notes.push("Missing versions: " + evText(g[0]) + " to " + evText(g[1]) + ".");
    });
    evList(plan.versions_in_conflict).forEach(function (v) {
      m.notes.push("Version " + evText(v) + " is in conflict and is treated as missing.");
    });
    var ac = evSpend(plan.ac);
    var unstated = evSpend(plan.ac_unstated_basis);
    var acShown = evMarked(ac[0], plainObject(plan.ac).lower_bound, EV_AT_LEAST);
    var cpiShown = evMarked(evRatio(plan.cpi, evCpiWhy(plan.ac)), plan.cpi_upper_bound, EV_AT_MOST);
    var unstatedShown = evMarked(unstated[0], plainObject(plan.ac_unstated_basis).lower_bound, EV_AT_LEAST);
    var marked = [acShown, cpiShown, unstatedShown].some(function (text) {
      return / \(at (least|most)\)$/.test(text);
    });
    m.parts.push({ caption: "Figures", table: evTable(label + "figures", ["Figure", "Value"], [
      ["BAC, budget at completion (USD)", evPlaces(plan.bac)],
      ["EV, earned value, 0/100 (USD)", evPlaces(plan.ev)],
      ["AC, actual cost in this basis (USD)", acShown],
      ["AC records", ac[2]],
      ["PV, planned value (USD)", evPlaces(plan.pv)],
      ["CPI", cpiShown],
      ["SPI", evRatio(plan.spi, EV_NOTHING_PLANNED)],
      ["Beside the AC, not in it: basis not stated (USD)", unstatedShown]
    ], 1), note: marked ? EV_MARKED_NOTE : "", glossary: true });
    var straddle = plainObject(plan.ac_straddling_corrections);
    if (straddle.count) {
      m.notes.push("AC is a minimum: " + (typeof straddle.count === "number" ? count(straddle.count) : evText(straddle.count)) + " correction(s) issued after " + asOf +
        " cover records on both sides of it. Requests: " + evList(straddle.request_ids).map(evText).join(", ") + ".");
    }
    m.parts.push({ caption: "Tasks", table: evTable(label + "tasks",
      ["Task", "Status", "Budget (USD)", "Planned Start", "Planned Finish", "PV (USD)", "AC (USD)", "AC Bound",
        "Deciding Acceptance"],
      evList(plan.tasks).map(function (t) {
        var spent = evSpend(t.ac);
        return [evText(t.task), evStatus(t), evPlaces(t.budget_usd), evText(t.planned_start),
          evText(t.planned_finish), evPlaces(t.pv), spent[0], spent[1], evAcceptance(t.acceptance)];
      }), 2, EV_TASKS_NOWRAP), phone: EV_TASKS_PRIMARY });
    evShareNotes(m, plan);
    var byTag = plainObject(plan.by_tag);
    var tagRows = [];
    EV_TAG_KEYS.forEach(function (pair) {
      evList(byTag[pair[0]]).forEach(function (r) {
        var row = plainObject(r);
        tagRows.push([pair[1], row.value === null ? "(none planned)" : evText(row.value),
          typeof row.tasks === "number" ? count(row.tasks) : evText(row.tasks),
          evPlaces(row.budget_usd)].concat(evSpend(row.ac)));
      });
    });
    if (tagRows.length) {
      m.parts.push({ caption: "Planned Budget Beside AC, By Client, Cost Center And Type Of Work",
        table: evTable(label + "plan against actual by tag", ["Key", "Planned Value", "Tasks",
          "Budget (USD)", "AC (USD)", "AC Bound", "AC Records"], tagRows, 2),
        note: EV_BY_TAG_NOTE });
    }
    var split = plainObject(plan.ac_split);
    var splitRows = [["Unassigned (no task: tag)"].concat(evSpend(split.unassigned)),
      ["Ambiguous (two task: values)"].concat(evSpend(split.ambiguous))];
    evList(split.unplanned).forEach(function (u) {
      var drop = u.dropped ? " (dropped in version " + evText(u.dropped.plan_version) + ": " +
        evText(u.dropped.change) + ")" : "";
      splitRows.push(["Unplanned: task " + evText(u.task) + drop].concat(evSpend(u)));
    });
    m.parts.push({ caption: "AC In No Planned Task", table: evTable(label + "AC in no task",
      ["Why", "AC (USD)", "Bound", "Records"], splitRows, 1) });
    var accepted = evList(plan.unplanned_acceptances);
    if (accepted.length) {
      m.parts.push({ caption: "Acceptances Of Tasks Not In The Plan In Force (They Earn Nothing)",
        table: evTable(label + "unplanned acceptances", ["Task", "Accepted"], accepted.map(function (u) {
          return [evText(u.task), u.accepted === true ? "yes" : "no"];
        }), 2) });
    }
    m.parts.push({ caption: "PV, EV And AC Over Time", table: evTable(label + "over time",
      ["As Of", "PV (USD)", "EV (USD)", "AC (USD)", "AC Bound"],
      [[asOf, evPlaces(plan.pv), evPlaces(plan.ev), ac[0], ac[1]]], 1),
      note: "This is one snapshot. To see a trend, build the dashboard on several dates." });
    var first = plainObject(plan.first_plan);
    if (first.available === true) {
      var moved = evList(first.moved).map(function (x) {
        var changes = evList(x.changes).map(function (c) {
          return evText(c.change) + " in version " + evText(c.plan_version) + (c.dropped === true ? " (dropped)" : "");
        }).join(", ");
        return [evText(x.task), evPlaces(x.budget_v1), evPlaces(x.budget_in_force), changes || "no change stated"];
      });
      m.parts.push({ caption: "Against The First Plan (Version 1's Budgets)",
        table: evTable(label + "first plan", ["Figure", "At Version 1", "Bound"], [
          ["BAC (USD)", evPlaces(first.bac), ""],
          ["EV (USD)", evPlaces(first.ev), ""],
          ["CPI", evRatio(first.cpi, evCpiWhy(plan.ac)), evBound(first.cpi_upper_bound, EV_UPPER)]
        ], 1) });
      m.parts.push({ caption: "Tasks Whose Budget Moved Since Version 1",
        table: evTable(label + "moved tasks", ["Task", "Budget At Version 1 (USD)", "Budget In Force (USD)", "Changes"],
          moved, 1),
        note: moved.length ? "" : EV_NOTHING_MOVED });
    } else {
      m.notes.push("Version 1 is not held: no first-plan comparison.");
    }
    var worth = plainObject(plan.worth);
    var worthRows = evList(worth.tasks).map(function (w) {
      var spent = evSpend(w.ac);
      return [evText(w.task), evPlaces(w.baseline_usd),
        w.no_human_effort === true ? "yes (stated zero)" : "no",
        evText(w.baseline_method) + (w.estimate === true ? " (an estimate)" : ""),
        spent[0], spent[1], evLeverage(w.leverage), evBound(w.leverage_upper_bound, EV_UPPER)];
    });
    if (worthRows.length) {
      var whole = evSpend(worth.ac);
      worthRows.push(["All accepted tasks with a baseline", evPlaces(worth.baseline_usd), "",
        evList(worth.baseline_methods).map(evText).join(", ") + (worth.estimate === true ? " (includes an estimate)" : ""),
        whole[0], whole[1], evRatio(worth.leverage, EV_NO_SPEND), evBound(worth.leverage_upper_bound, EV_UPPER)]);
    }
    m.parts.push({ caption: "Worth It: Human Baseline Beside AC, Accepted Tasks",
      table: evTable(label + "worth it", ["Task", "Baseline Value (USD)", "No Human Effort", "Baseline Method",
        "AC (USD)", "AC Bound", "Leverage (Baseline / AC)", "Leverage Bound"], worthRows, 1),
      phone: EV_WORTH_PRIMARY,
      note: worthRows.length ? "The human baseline is what the work would have cost done by people. It is shown for " +
        "comparison and never added to cost." :
        "No accepted task carries a human baseline." });
    return m;
  }

  /* One shell word, as POSIX sh reads it back (Python's shlex.quote): a word of safe
   * characters only as it is, any other in single quotes, a quote inside as '"'"'. */
  function shellWord(text) {
    var s = String(text);
    if (s !== "" && /^[A-Za-z0-9_@%+=:,.\/-]+$/.test(s)) { return s; }
    return "'" + s.replace(/'/g, "'\"'\"'") + "'";
  }

  /* The `alr plan` commands that would create a plan for a project with none (plain text):
   * one per basis the project's spend holds (both when it holds neither or both), never a
   * `|` a shell reads as a pipe. The project goes as `--project=<P>`, so a project that
   * starts with `-` is never read as a flag. No `--by`: who issues the plan is
   * `$ALR_PRINCIPAL`, else alr refuses and asks, so a line pasted as it is never issues a
   * plan under a stand-in name. A redacted build names a project by its token, which no
   * plan can be issued for: it prints no command and no hint. */
  function evPlanCommands(entry, redacted) {
    if (redacted) { return []; }
    var spend = plainObject(entry.spend);
    var held = ["metered", "api-equivalent"].filter(function (b) {
      return Object.prototype.hasOwnProperty.call(spend, b);
    });
    return (held.length === 1 ? held : ["metered", "api-equivalent"]).map(function (basis) {
      return "alr plan new " + shellWord("--project=" + evText(entry.project)) +
        " --basis " + basis + " --from plan.json";
    });
  }

  function evSpendRows(byBasis) {
    var spend = plainObject(byBasis);
    return ["metered", "api-equivalent", "unstated"].filter(function (b) {
      return Object.prototype.hasOwnProperty.call(spend, b);
    }).map(function (b) { return [basisShown(b)].concat(evSpend(spend[b])); });
  }

  function evModel(doc) {
    var ev = doc && doc.ev;
    if (ev === null || typeof ev !== "object" || Array.isArray(ev)) {
      throw new Error("the data document holds no earned-value report");
    }
    var asOf = evText(zonedInstant(ev.as_of));
    var redacted = plainObject(doc.header).redact === true;
    var model = {
      as_of: asOf, notes: EV_NOTES.slice(),
      plans: evList(ev.plans).map(function (plan, i) { return evPlanModel(plainObject(plan), i + 1, asOf); }),
      no_plan: evList(ev.no_plan).map(function (entry, i) {
        var e = plainObject(entry);
        return {
          title: "Project " + evText(e.project), project: e.project, line: "no plan on record",
          /* a count, its thousands grouped; a missing one reads as evText says */
          acceptances: e.acceptances === null || e.acceptances === undefined ? evText(e.acceptances)
            : count(e.acceptances),
          spend: evTable("Earned value project with no plan " + (i + 1) + ": spend",
            ["Basis", "Spend (USD)", "Bound", "Records"], evSpendRows(e.spend), 1),
          commands: evPlanCommands(e, redacted)
        };
      }),
      outside: [
        { caption: "In No Plan: Records With Two project: Values",
          table: evTable("Earned value: spend with two projects", ["Basis", "Spend (USD)", "Bound", "Records"],
            evSpendRows(ev.ambiguous_project_spend), 1) },
        { caption: "In No Plan: Records With No project: Tag",
          table: evTable("Earned value: spend with no project", ["Basis", "Spend (USD)", "Bound", "Records"],
            evSpendRows(ev.unplanned_spend), 1) }
      ]
    };
    return model;
  }

  /* takeId: no Figures heading carries the page's one Figures id yet. The first Figures heading
   * drawn (the part that links to the Glossary, which only a plan in force has) takes it, the
   * target of the Glossary's way back; true when this part took it. more: the notes (paragraphs)
   * that join this part's own in the list under its table. */
  function evPart(host, part, takeId, more) {
    var caption = el("h3", part.caption);
    var took = takeId === true && part.glossary === true;
    if (took) { caption.setAttribute("id", EV_FIGURES_ID); }
    host.appendChild(caption);
    host.appendChild(tableWrap(part.table.label, part.table, part.phone, true));
    notesBelow(host, [part.note ? el("p", part.note, "note") : null,
      part.glossary === true ? glossaryLink() : null].concat(more || []));
    return took;
  }

  function evScreen(app, doc) {
    var root = el("section", null, "panel");
    var heading = sectionHeading("Earned Value", EV_ID, true);
    root.appendChild(heading);
    root.appendChild(worthItBackLink());
    app.appendChild(root);
    var model;
    try {
      model = evModel(doc);
    } catch (refusal) {
      root.appendChild(el("p", "This screen cannot be shown: " + refusal.message, "bad"));
      return null;
    }
    function notesOf(texts) { return texts.map(function (text) { return el("p", text, "note"); }); }
    /* The as-of line and the notes that explain a plan's figures (shown only when there is a
     * plan) go in the list under the first Figures table drawn; else under the first plan's last
     * table, else under the first table outside any plan; with no table, here. */
    var general = [el("p", "As of " + model.as_of + ".", "note")].concat(model.plans.length ? notesOf(model.notes) : []);
    var target = null;
    model.plans.forEach(function (plan, i) {
      plan.parts.forEach(function (part, j) { if (target === null && part.glossary === true) { target = [i, j]; } });
    });
    model.plans.forEach(function (plan, i) {
      if (target === null && plan.parts.length) { target = [i, plan.parts.length - 1]; }
    });
    var outside = target === null && model.outside.some(function (part) { return part.table.body.length > 0; });
    if (target === null && !outside) { general.forEach(function (p) { root.appendChild(p); }); }
    if (!model.plans.length && !model.no_plan.length) {
      root.appendChild(el("p", "No plan and no project spend as of " + model.as_of + ".", "note"));
    }
    model.figuresId = false;
    model.plans.forEach(function (plan, i) {
      var block = el("div");
      block.appendChild(el("h3", plan.title));
      var own = notesOf(plan.notes);
      if (!plan.parts.length) { own.forEach(function (p) { block.appendChild(p); }); }
      plan.parts.forEach(function (part, j) {
        var more = j === plan.parts.length - 1 ? own : [];
        if (target !== null && target[0] === i && target[1] === j) { more = more.concat(general); }
        if (evPart(block, part, !model.figuresId, more)) { model.figuresId = true; }
      });
      root.appendChild(block);
    });
    model.no_plan.forEach(function (entry) {
      var block = el("div");
      block.appendChild(el("h3", entry.title));
      block.appendChild(el("p", entry.line, "bad"));
      var notes = [el("p", "Acceptances naming it: " + entry.acceptances + ".", "note")];
      if (entry.spend.body.length) { block.appendChild(tableWrap(entry.spend.label, entry.spend)); }
      if (entry.commands.length) {
        notes.push(el("p", (entry.commands.length === 1 ? "The command that would create one" :
          "The commands that would create one, one per basis") +
          " (from a plan file; alr plan template writes one):", "note"));
      }
      if (entry.spend.body.length) {
        notesBelow(block, notes);
      } else {
        notes.forEach(function (p) { block.appendChild(p); });
      }
      entry.commands.forEach(function (command) { block.appendChild(el("p", command)); });
      root.appendChild(block);
    });
    model.outside.forEach(function (part) {
      if (part.table.body.length) {
        evPart(root, part, false, outside ? general : []);
        outside = false;
      }
    });
    return model;
  }

  /* ---- the Glossary: the Earned value terms, in the page so it works offline ----
   * One line per term: its name, its formula and what it means. This script's own words only. */
  var GLOSSARY_ID = "glossary";
  var GLOSSARY = [
    ["BAC", "Budget At Completion", "BAC = sum of task budgets",
      "the plan's whole budget: every task's budget added up."],
    ["PV", "Planned Value", "PV = sum of (task budget × share of its planned time that has passed)",
      "how much of the budget the plan says should be used by now; a task with no planned dates leaves " +
      "the plan with no PV."],
    ["EV", "Earned Value", "EV = sum of the budgets of accepted tasks",
      "the budget of the work that is finished; a task earns its whole budget when it is accepted, and " +
      "nothing before that (the 0/100 rule)."],
    ["AC", "Actual Cost", "AC = sum of the costs booked under the plan's project, in its cost basis, on a planned task or not",
      "what the work has cost so far, including spend on no planned task (shown under AC in no planned task)."],
    ["CPI", "Cost Performance Index", "CPI = EV ÷ AC",
      "value earned for each dollar spent; above 1 is under budget, below 1 is over budget."],
    ["SPI", "Schedule Performance Index", "SPI = EV ÷ PV",
      "work done against work planned; above 1 is ahead of schedule, below 1 is behind."]
  ];

  function glossaryLine(term) {
    return term[0] + " (" + term[1] + "): " + term[2] + ": " + term[3];
  }

  function glossarySection(app) {
    var root = el("section", null, "panel");
    var heading = sectionHeading("Glossary", GLOSSARY_ID);
    root.appendChild(heading);
    /* The way back only when a Figures heading on the page carries the id it goes back to. */
    if (evShown !== null && evShown.figuresId === true) { root.appendChild(figuresBackLink()); }
    var list = el("ul");
    GLOSSARY.forEach(function (term) { list.appendChild(el("li", glossaryLine(term))); });
    root.appendChild(list);
    app.appendChild(root);
  }

  /* ---- Build Details' facts: what makes a screenshot citable ----
   * Every value is read from the data document's header or health counts as it is; none is
   * worked out here. A value that is not a plain one is said to be so, never drawn as markup. */

  var BUILD_COUNTS = ["records_read", "records_current", "records_superseded", "synthetic_left_out", "rows",
    "grades", "cost_corrections", "tag_events", "problems"];
  var NOT_STATED = "not stated";
  var BUILD_RULE ="OpenALR keeps three kinds of cost apart: Metered (what an API key was charged), API-Equivalent " +
    "(what subscription use would cost at API prices; not money paid) and Unstated (the record didn't say which). " +
    "Every total names its kind.";

  function plainValue(value) {
    if (value === null || value === undefined) { return NOT_STATED; }
    if (typeof value === "string") { return value; }
    if (typeof value === "number" || typeof value === "boolean") { return String(value); }
    return "not a plain value";
  }

  /* A count the document states, its thousands grouped; any other value as plainValue says it. */
  function plainCount(value) {
    return typeof value === "number" ? grouped(value) : plainValue(value);
  }

  function plainList(value) {
    if (!Array.isArray(value)) { return NOT_STATED; }
    return value.length ? value.map(plainValue).join(", ") : "none";
  }

  function plainObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  /* The facts Build Details lists: the build's versions, time zone and schemas, and the price
   * book in use (its label and version, format, dates, origin, models, sha256 and signing key);
   * then the document's record counts and each input with its sha256 and size. */
  function buildDetailsModel(doc) {
    var h = plainObject(doc && doc.header);
    var book = plainObject(h.price_book);
    var health = plainObject(doc && doc.health);
    var counts = plainObject(health.counts);
    var versions = plainValue(doc && doc.data_version);
    if (h.data_version !== undefined && h.data_version !== (doc && doc.data_version)) {
      versions += " (the header states " + plainValue(h.data_version) + ")";
    }
    var facts = [
      ["Data Version", versions],
      ["Engine Version", plainValue(h.engine_version)],
      ["Document Schemas Read", plainList(h.schemas)],
      ["Time Zone", plainValue(h.tz)],
      ["Redacted Build", h.redact === true ? "yes" : (h.redact === false ? "no" : NOT_STATED)],
      ["Price Book Label", plainValue(book.label)],
      ["Price Book Version", plainValue(book.version)],
      ["Price Book Format", plainValue(book.format)],
      ["Price Book As Of", plainValue(book.as_of)],
      ["Price Book Published At", plainValue(zonedInstant(book.published_at))],
      ["Price Book Origin", plainValue(book.origin)],
      ["Price Book Models", plainCount(book.models)],
      ["Price Book SHA-256", plainValue(book.sha256)],
      ["Price Book Signing Key", signingKeyText(book)]
    ];
    /* Synthetic records are named only when the loaded files hold some. */
    var synthetic = syntheticShown !== null && syntheticShown.any;
    if (synthetic) {
      facts.splice(5, 0, ["Synthetic Records",
        h.include_synthetic === true ? "included" : (h.include_synthetic === false ? "left out" : NOT_STATED)]);
    }
    var inputs = Array.isArray(h.inputs) ? h.inputs : null;
    return {
      facts: facts,
      counts: BUILD_COUNTS.filter(function (key) { return synthetic || key !== "synthetic_left_out"; }).map(function (key) {
        return [key, Object.prototype.hasOwnProperty.call(counts, key) ? plainCount(counts[key]) : NOT_STATED];
      }),
      inputs: inputs === null ? null : inputs.map(function (input) {
        var entry = plainObject(input);
        return [plainValue(entry.path), entry.sha256 === null ? "not read" : plainValue(entry.sha256),
          entry.bytes === null ? "not read" : plainCount(entry.bytes)];
      })
    };
  }

  var screen = null;
  var breakdownView = null;
  var breakdownData = null;
  var sessionsView = null;
  var drillView = null;
  var qualityViewScreen = null;
  var detailsDoc = null;
  var detailsShown = null;
  var evDoc = null;
  var evShown = null;
  var syntheticShown = null;

  function render(app, doc) {
    var table = decode(doc);
    var t = totals(table);
    syntheticShown = syntheticHeld(table, doc);
    header(app, doc);
    contentsNav(app);
    detailsDoc = doc;
    detailsShown = buildDetails(app, doc);
    screen = overviewScreen(app, table, doc);
    breakdownView = breakdownScreen(app, table, doc);
    breakdownData = table;
    breakdownView.start();
    sessionsView = sessionsScreen(app, table, doc);
    sessionsView.start();
    drillView = drillScreen(app, table, doc);
    drillView.start();
    evDoc = doc;
    evShown = evScreen(app, doc);
    app.appendChild(sectionHeading("Reference", "reference", true));
    glossarySection(app);
    totalsSection(app, t);
    healthSection(app, doc.health || {}, notExactRecords(table), syntheticShown, incompleteCounts(table));
    qualityViewScreen = qualityScreen(app, table, doc);
    qualityViewScreen.start();
  }

  window.ALR_DASH = {
    decode: decode,
    totals: totals,
    overview: overview,
    healthItems: function () { return healthItems((window.ALR_DASHBOARD_DATA || {}).health || {}); },
    periodRange: periodRange,
    pivot: function (config) { return pivot(breakdownData, config); },
    breakdown: function (config) { return breakdown(breakdownData, config); },
    showBreakdown: function (config) { return breakdownView.show(config); },
    currentBreakdown: function () { return breakdownView.current(); },
    decodeView: function (raw) { return breakdownView.decode(raw); },
    sessionList: function (config) { return sessionList(breakdownData, config); },
    showSessions: function (config) { return sessionsView.show(config); },
    currentSessions: function () { return sessionsView.current(); },
    decodeDrill: function (raw) { return decodeDrill(raw, breakdownData); },
    drill: function (arg) { return drill(breakdownData, arg.code, arg.includeSynthetic === true); },
    showDrill: function (code, includeSynthetic) { return drillView.show(code, includeSynthetic); },
    currentDrill: function () { return drillView.current(); },
    csvField: csvField,
    quality: function () { return qualityView(breakdownData); },
    currentQuality: function () { return qualityViewScreen.current(); },
    buildDetails: function () { return buildDetailsModel(detailsDoc); },
    currentBuildDetails: function () { return detailsShown; },
    ev: function () { return evModel(evDoc); },
    currentEv: function () { return evShown; },
    apply: function (spec) { return screen.apply(spec); },
    current: function () { return screen.last(); }
  };

  if (typeof document !== "undefined") {
    themeChoice = storedTheme();
    if (themeChoice !== null) { setRootTheme(themeChoice === "dark"); }
    followSystem();
    var app = document.getElementById("app");
    app.textContent = "";
    try {
      render(app, window.ALR_DASHBOARD_DATA);
    } catch (problem) {
      app.textContent = "";
      app.appendChild(el("p", "This data cannot be shown: " + problem.message, "fatal"));
    }
  }
})();
