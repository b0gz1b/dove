// The logic of the guide, without the page: tests/unit/test_site.py runs it with node.
"use strict";

const DoveBuilder = (() => {
  // The methods for the three answers, or null while one is missing.
  function suggest(data, answers) {
    const ids = data.table[data.questions.map((question) => answers[question.key]).join("|")];
    return ids ? ids.map((id) => data.advice[id]) : null;
  }

  function method(data, key) {
    return data.methods.find((item) => item.key === key);
  }

  // The settings that apply to the method and to the choices made so far.
  function visibleSettings(data, state) {
    const needs = method(data, state.method).needs;
    const hidden = new Set(["title", "rule", "candidates"]);
    for (const name of ["k", "points", "max_grade"]) if (!needs.includes(name)) hidden.add(name);
    if (state.open_submissions) {
      hidden.add("start_at");
      hidden.add("manual_start");
    } else {
      hidden.add("max_suggestions");
    }
    if (state.manual_start) hidden.add("start_at");
    if (!text(state.duration_minutes)) hidden.add("reminder_minutes");
    return data.settings.filter((name) => !hidden.has(name));
  }

  function text(value) {
    return String(value ?? "").replace(/\s+/g, " ").trim();
  }

  // Invisible characters, which the bot removes from names
  const INVISIBLE =
    /[\p{Cc}\p{Cf}\p{Variation_Selector}\u034f\u115f\u1160\u17b4\u17b5\u2065\u3164\uffa0\ufff0-\ufff8\u{e0000}-\u{e0fff}]/gu;

  // What two names must not share. At least as strict as name_key() in voting.py.
  function nameKey(name) {
    return text(name.replace(INVISIBLE, "").replace(/\u2800/g, " ")).toUpperCase().toLowerCase();
  }

  function readOptions(data, raw, openSubmissions, fail) {
    const limits = data.limits;
    const names = String(raw ?? "").split(/[\n,]/).map(text).filter(Boolean)
      .map((name) => name.normalize("NFC"));
    const [minimum, maximum] = limits.options;
    if (names.length > maximum || (!openSubmissions && names.length < minimum)) {
      fail("options_count");
    }
    const seen = new Set();
    for (const name of names) {
      const key = nameKey(name);
      const characters = [...limits.forbidden_characters].filter((c) => name.includes(c));
      if (!key) fail("option_unnamed");
      else if ([...name].length > limits.option_length) {
        fail("option_long", { name: [...name].slice(0, 20).join("") });
      } else if (/^\p{Nd}+$/u.test(key)) fail("option_numeric", { name });
      else if (characters.length) {
        fail("option_characters", { name, characters: characters.join(" ") });
      } else if (seen.has(key)) fail("option_twice", { name });
      seen.add(key);
    }
    return names;
  }

  // A whole number within the limits, null if the field is empty or wrong.
  function readNumber(data, state, name, fail) {
    const written = text(state[name]);
    if (!written) return null;
    const [minimum, maximum] = data.limits[name];
    const number = /^\d+$/.test(written) ? Number(written) : NaN;
    if (number >= minimum && number <= maximum) return number;
    fail("number", { name, minimum, maximum });
    return null;
  }

  function readPoints(data, written, count, fail) {
    if (!written) return fail("points_missing");
    const parts = written.split(/[\s,;]+/).filter(Boolean);
    if (!parts.length) return fail("points_empty");
    if (parts.some((part) => !/^-?\d+$/.test(part))) return fail("points_whole");
    const points = parts.map(Number);
    if (points.length > count) return fail("points_many");
    if (points.some((p, i) => p < 0 || (i > 0 && p > points[i - 1]))) return fail("points_order");
    if (points[0] > data.limits.points_max) return fail("points_big");
    const scale = points.concat(Array(count - points.length).fill(0));
    if (new Set(scale).size === 1) {
      return fail("points_same", { count, points: points.join(",") });
    }
    return points.join(",");
  }

  // "2027-01-31T18:00" in the visitor's time zone, with its offset
  function readStart(written, now, fail) {
    const match = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)$/.exec(written);
    if (!match) return fail("start_format");
    const [year, month, day, hour, minute] = match.slice(1).map(Number);
    const date = new Date(year, month - 1, day, hour, minute);
    if (date.getMonth() !== month - 1 || date.getDate() !== day || hour > 23 || minute > 59) {
      return fail("start_format");
    }
    if (!(date.getTime() > now)) return fail("start_past");
    const offset = -date.getTimezoneOffset();
    const two = (number) => String(number).padStart(2, "0");
    const sign = offset < 0 ? "-" : "+";
    const away = Math.abs(offset);
    return `${written}${sign}${two(Math.floor(away / 60))}:${two(away % 60)}`;
  }

  // Returns {command, errors, long}: the command is null while the bot would refuse it.
  function build(data, state, now = Date.now()) {
    const errors = [];
    const fail = (code, values = {}) => {
      errors.push({ code, values });
      return null;
    };
    const limits = data.limits;
    const visible = new Set(visibleSettings(data, state));
    const open = Boolean(state.open_submissions);
    const values = {};

    values.title = text(state.title);
    const reserved = new RegExp(`(?:^| )(${data.settings.join("|")}|eligible_role|time_zone|more_settings):`, "i")
      .exec(values.title);
    if (!values.title) fail("title_missing");
    else if (values.title.length > limits.title_length) {
      fail("title_long", { maximum: limits.title_length });
    } else if (reserved) fail("title_setting", { name: reserved[1] });
    values.rule = method(data, state.method).choice;
    const names = readOptions(data, state.candidates, open, fail);
    if (names.length) values.candidates = names.join(", ");
    // Members add options later: the bot then checks settings against the largest number.
    const count = open ? limits.options[1] : Math.max(names.length, limits.options[0]);

    if (open) values.open_submissions = "True";
    if (visible.has("k")) {
      values.k = readNumber(data, state, "k", fail);
      if (state.method === "phragmen" && !text(state.k)) fail("k_missing");
      else if ((values.k ?? 1) >= count) fail("k_too_big", { count });
    }
    if (visible.has("points")) {
      values.points = readPoints(data, text(state.points), count, fail);
    }
    for (const name of ["max_grade", "duration_minutes", "max_suggestions", "reminder_minutes"]) {
      if (visible.has(name)) values[name] = readNumber(data, state, name, fail);
    }
    if (values.reminder_minutes && values.duration_minutes
        && values.reminder_minutes >= values.duration_minutes) {
      fail("reminder_late");
    }
    if (state.public_ballots) values.public_ballots = "True";
    if (state.dummy) values.dummy = "True";
    if (visible.has("manual_start") && state.manual_start) values.manual_start = "True";
    if (visible.has("start_at") && text(state.start_at)) {
      values.start_at = readStart(text(state.start_at), now, fail);
    }

    if (errors.length) return { command: null, errors, long: false };
    const settings = data.settings
      .filter((name) => values[name] !== undefined && values[name] !== null)
      .map((name) => `${name}:${values[name]}`);
    const command = ["/election create", ...settings].join(" ");
    return { command, errors, long: command.length > limits.message_length };
  }

  return { suggest, method, visibleSettings, build };
})();

if (typeof module !== "undefined") module.exports = DoveBuilder;
