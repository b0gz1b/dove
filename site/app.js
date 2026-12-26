// The page. Everything that comes from the visitor is inserted as text, never as HTML.
"use strict";

(() => {
  // Texts of the page itself. What the bot also says comes from data.js.
  const TEXTS = {
    en: {
      page: "DOVE: choose a voting method",
      skip: "Skip to the content",
      heading: "Choose a voting method",
      intro: "Answer three questions, then copy a command that creates your poll with DOVE, a Discord bot. Nothing you type leaves this page.",
      questions: "1. Three questions",
      builder: "2. Your poll",
      result: "3. Your command",
      title: "Title",
      method: "Voting method",
      wikipedia: "Wikipedia article",
      options: "Options, one per line",
      options_hint: "2 to 25 options. A comma also separates two options.",
      open_submissions: "Let members suggest options before voting opens",
      max_suggestions: "Suggestions a member can have waiting for approval (5 if empty)",
      k: "k: top choices that get a point (1 if empty), or number of winners for Phragmén",
      points: "Points for each rank, from first to last, such as 5,3,1",
      max_grade: "Highest grade (if empty: 10, or words for Majority Judgment)",
      time: "Time",
      duration_minutes: "How long voting lasts, in minutes (empty: until you close the poll)",
      reminder_minutes: "Reminder, in minutes before the end",
      manual_start: "Open voting later with /election start",
      start_at: "Opening time, in your time zone (empty: now)",
      public_ballots: "Allow publishing ballots with names",
      dummy: "Test poll: one person can vote several times",
      role: "To limit voting to a role, add eligible_role in Discord.",
      command: "Command to paste in Discord",
      copy: "Copy the command",
      paste: "If Discord doesn't fill in the settings from the pasted text, type /election create and choose each setting with the same values.",
      suggestion: "Suggestion",
      alternative: "Alternative",
      why: "Why",
      drawback: "Drawback",
      use: "Use {method}",
      answer_all: "Answer the three questions to see two methods.",
      ready: "The command is ready.",
      not_ready: "To finish the command:",
      copied: "Command copied.",
      copy_failed: "Select the command and copy it.",
      long: "The command is longer than 2,000 characters: Discord may not accept it pasted. Shorten the option names.",
      title_missing: "Write a title.",
      title_long: "The title can't be longer than {maximum} characters.",
      title_setting: "Remove “{name}:” from the title: Discord would read it as a setting.",
      written_by: "Written by an AI agent, Claude Code, at the request of DOVE's owner.",
      number: "{name}: write a whole number from {minimum} to {maximum}.",
    },
    fr: {
      page: "DOVE : choisir une méthode de vote",
      skip: "Aller au contenu",
      heading: "Choisir une méthode de vote",
      intro: "Répondez à trois questions, puis copiez une commande qui crée votre sondage avec DOVE, un bot Discord. Rien de ce que vous écrivez ne quitte cette page.",
      questions: "1. Trois questions",
      builder: "2. Votre sondage",
      result: "3. Votre commande",
      title: "Titre",
      method: "Méthode de vote",
      wikipedia: "Article Wikipédia (en anglais)",
      options: "Options, une par ligne",
      options_hint: "De 2 à 25 options. Une virgule sépare aussi deux options.",
      open_submissions: "Laisser les membres proposer des options avant l'ouverture du vote",
      max_suggestions: "Propositions qu'un membre peut avoir en attente de validation (5 si vide)",
      k: "k : premiers choix qui reçoivent un point (1 si vide), ou nombre d'élus pour Phragmén",
      points: "Points de chaque rang, du premier au dernier, par exemple 5,3,1",
      max_grade: "Note maximale (si vide : 10, ou des mentions pour le jugement majoritaire)",
      time: "Durée et horaires",
      duration_minutes: "Durée du vote en minutes (vide : jusqu'à ce que vous clôturiez le sondage)",
      reminder_minutes: "Rappel, en minutes avant la fin",
      manual_start: "Ouvrir le vote plus tard avec /election start",
      start_at: "Heure d'ouverture, dans votre fuseau horaire (vide : maintenant)",
      public_ballots: "Autoriser la publication des bulletins avec les noms",
      dummy: "Sondage de test : une même personne peut voter plusieurs fois",
      role: "Pour réserver le vote à un rôle, ajoutez eligible_role dans Discord.",
      command: "Commande à coller dans Discord",
      copy: "Copier la commande",
      paste: "Si Discord ne remplit pas les réglages à partir du texte collé, tapez /election create et choisissez chaque réglage avec les mêmes valeurs.",
      suggestion: "Suggestion",
      alternative: "Autre possibilité",
      why: "Pourquoi",
      drawback: "Inconvénient",
      use: "Utiliser : {method}",
      answer_all: "Répondez aux trois questions pour voir deux méthodes.",
      ready: "La commande est prête.",
      not_ready: "Pour terminer la commande :",
      copied: "Commande copiée.",
      copy_failed: "Sélectionnez la commande et copiez-la.",
      long: "La commande dépasse 2 000 caractères : Discord risque de ne pas l'accepter collée. Raccourcissez les noms des options.",
      title_missing: "Écrivez un titre.",
      title_long: "Le titre ne peut pas dépasser {maximum} caractères.",
      title_setting: "Retirez « {name}: » du titre : Discord le lirait comme un réglage.",
      written_by: "Écrit par un agent d'IA, Claude Code, à la demande du propriétaire de DOVE.",
      number: "{name} : écrivez un nombre entier de {minimum} à {maximum}.",
    },
  };

  const data = DOVE_DATA;
  const $ = (id) => document.getElementById(id);
  const builder = $("builder");
  const questions = $("questions");
  const asked = new URLSearchParams(location.search).get("lang");
  let language = asked in TEXTS
    ? asked
    : (navigator.language || "en").toLowerCase().startsWith("fr") ? "fr" : "en";

  function fill(template, values = {}) {
    return template.replace(/\{(\w+)\}/g, (all, name) => (name in values ? values[name] : all));
  }

  const say = (key, values) => fill(TEXTS[language][key], values);

  function element(tag, content, attributes = {}) {
    const node = document.createElement(tag);
    if (content !== undefined) node.textContent = content;
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    return node;
  }

  // Only changes what differs, so that screen readers don't hear the same text at every key.
  function setText(node, content) {
    if (node.textContent !== content) node.textContent = content;
  }

  function createQuestions() {
    for (const question of data.questions) {
      const group = element("fieldset");
      group.append(element("legend", "", { "data-question": question.key }));
      for (const answer of question.answers) {
        const id = `${question.key}-${answer.value}`;
        const row = element("div", undefined, { class: "field check" });
        row.append(
          element("input", undefined, { type: "radio", name: question.key, id, value: answer.value }),
          element("label", "", { for: id }),
        );
        group.append(row);
      }
      questions.append(group);
    }
    for (const item of data.methods) {
      builder.elements.method.append(element("option", "", { value: item.key }));
    }
  }

  function translate() {
    document.documentElement.lang = language;
    document.title = say("page");
    for (const node of document.querySelectorAll("[data-i18n]")) {
      node.textContent = say(node.dataset.i18n);
    }
    for (const button of document.querySelectorAll("[data-language]")) {
      button.setAttribute("aria-pressed", String(button.dataset.language === language));
    }
    for (const question of data.questions) {
      questions.querySelector(`[data-question="${question.key}"]`).textContent = question[language];
      for (const answer of question.answers) {
        questions.querySelector(`label[for="${question.key}-${answer.value}"]`).textContent =
          answer[language];
      }
    }
    for (const option of builder.elements.method.options) {
      option.textContent = DoveBuilder.method(data, option.value)[language].name;
    }
    $("copied").textContent = "";
    showSuggestions();
    update();
  }

  function useAdvice(advice) {
    builder.elements.method.value = advice.method;
    builder.elements.max_grade.value = advice.max_grade ?? "";
    update();
    $("builder-heading").scrollIntoView();
    builder.elements.title.focus({ preventScroll: true });
  }

  function showSuggestions() {
    const answers = Object.fromEntries(new FormData(questions));
    const found = DoveBuilder.suggest(data, answers);
    const box = $("suggestions");
    if (!found) {
      box.replaceChildren(element("p", say("answer_all"), { class: "hint" }));
      return;
    }
    box.replaceChildren(...found.map((advice, i) => {
      const name = DoveBuilder.method(data, advice.method)[language].name;
      const card = element("article");
      card.append(element("h3", `${say(i ? "alternative" : "suggestion")}${language === "fr" ? " : " : ": "}${name}`));
      for (const [key, label] of [["reason", "why"], ["drawback", "drawback"]]) {
        const line = element("p");
        line.append(element("strong", say(label)), document.createElement("br"), advice[language][key]);
        card.append(line);
      }
      const button = element("button", say("use", { method: name }), { type: "button" });
      button.addEventListener("click", () => useAdvice(advice));
      card.append(button);
      return card;
    }));
  }

  function state() {
    const values = {};
    for (const field of builder.elements) {
      if (field.name) values[field.name] = field.type === "checkbox" ? field.checked : field.value;
    }
    return values;
  }

  function explain({ code, values }) {
    if (code in data.errors) return fill(data.errors[code][language], values);
    const shown = code === "number" ? { ...values, name: say(values.name).replace(/ \(.*\)$/, "") } : values;
    return say(code, shown);
  }

  function update() {
    const current = state();
    const visible = new Set(DoveBuilder.visibleSettings(data, current));
    for (const node of document.querySelectorAll("[data-setting]")) {
      node.hidden = !visible.has(node.dataset.setting);
    }
    const chosen = DoveBuilder.method(data, current.method);
    setText($("method-about"), chosen[language].blurb);
    $("method-more").href = chosen.wikipedia;

    const { command, errors, long } = DoveBuilder.build(data, current);
    setText($("ready"), say(command ? (long ? "long" : "ready") : "not_ready"));
    const lines = errors.map(explain);
    const list = $("errors");
    if ([...list.children].map((node) => node.textContent).join("\n") !== lines.join("\n")) {
      list.replaceChildren(...lines.map((line) => element("li", line)));
    }
    $("command").value = command ?? "";
    $("copy").disabled = !command;
  }

  async function copy() {
    const field = $("command");
    try {
      await navigator.clipboard.writeText(field.value);
      $("copied").textContent = say("copied");
    } catch {
      field.focus();
      field.select();
      $("copied").textContent = say("copy_failed");
    }
  }

  createQuestions();
  questions.addEventListener("change", showSuggestions);
  questions.addEventListener("submit", (event) => event.preventDefault());
  builder.addEventListener("submit", (event) => event.preventDefault());
  for (const type of ["input", "change"]) {
    builder.addEventListener(type, () => {
      $("copied").textContent = "";
      update();
    });
  }
  $("copy").addEventListener("click", copy);
  for (const button of document.querySelectorAll("[data-language]")) {
    button.addEventListener("click", () => {
      language = button.dataset.language;
      translate();
    });
  }
  translate();
})();
