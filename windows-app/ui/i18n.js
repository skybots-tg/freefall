/* Strings in Russian and English, and plain-language names for agent commands.
   Shared by the panel (index.html) and the overlay (overlay.html). */
(function () {
  "use strict";

  const STRINGS = {
    ru: {
      "status.idle": "Ждёт задачу",
      "status.starting": "Запускается",
      "status.thinking": "Думает",
      "status.working": "Работает",
      "status.confirm": "Ждёт решения",
      "status.paused": "Пауза",
      "status.done": "Готово",
      "status.stopped": "Остановлено",
      "status.error": "Ошибка",
      "placeholder.task": "Что сделать на компьютере?",
      "mode.dry": "Проба",
      "mode.live": "Вживую",
      "hint.dry": "Модель смотрит на экран и составляет план. Ничего не нажимается",
      "hint.live": "Двигает мышь и печатает. Esc дважды останавливает",
      "hint.hotkey.busy": "Это сочетание занято другой программой. Выберите другое в настройках",
      "btn.run": "Запустить (Enter)",
      "btn.stop": "Стоп",
      "btn.history": "История",
      "btn.settings": "Настройки",
      "btn.pin": "Не прятать при клике мимо",
      "btn.back": "Назад",
      "btn.save": "Сохранить",
      "btn.delete": "Удалить",
      "btn.check": "Проверить систему",
      "btn.quit": "Выйти из Freefall",
      "btn.log": "Журнал",
      "btn.clear": "Очистить",
      "empty.examples": "Например",
      "empty.recent": "Недавние",
      "hint.enter": "запустить",
      "hint.open": "открыть отовсюду",
      "ex.1": "Открой Блокнот и напиши «Привет»",
      "ex.2": "Открой калькулятор и посчитай 17 × 23",
      "ex.3": "Открой параметры экрана",
      "step.looking": "Смотрит на экран",
      "step.turn": "ход",
      "chip.free": "бесплатно",
      "confirm.title": "Агент спрашивает разрешения",
      "confirm.allow": "Разрешить",
      "confirm.deny": "Запретить",
      "confirm.auto": "Без ответа запрет через",
      "live.title": "Режим «Вживую»",
      "live.body": "Freefall будет двигать мышь и печатать на этом компьютере. Пока он работает, не трогайте мышь: любое ваше движение ставит его на паузу. Остановить в любой момент: Esc дважды подряд.",
      "live.ok": "Понятно, запускаем",
      "live.cancel": "Отмена",
      "history.title": "История",
      "history.empty": "Здесь появятся ваши задачи",
      "settings.title": "Настройки",
      "settings.model": "Модель",
      "settings.model.note": "Скриншот уходит в выбранную модель на каждом ходу",
      "settings.custom": "Своя: vendor:model",
      "settings.via.proxy": "свой прокси, OpenAI-совместимый",
      "settings.compat": "Адрес OpenAI-совместимого сервиса",
      "settings.keys": "Ключи API",
      "settings.keys.note": "Хранятся в диспетчере учётных данных Windows. Приложение показывает только последние 4 символа",
      "settings.key.saved": "сохранён",
      "result.dry": "Проба: план готов, ничего не нажато. Чтобы выполнить, включите «Вживую»",
      "settings.keys.more": "Ключи других сервисов",
      "settings.key.none": "нет ключа",
      "settings.key.placeholder": "Вставьте ключ",
      "settings.safety": "Безопасность",
      "settings.decider": "Проверка рискованных действий",
      "settings.decider.local": "На этом компьютере, бесплатно",
      "settings.decider.luna": "GPT-6 Luna, точнее (нужен ключ OpenAI)",
      "settings.turns": "Ходов на задачу, не больше",
      "settings.app": "Приложение",
      "settings.hotkey": "Горячая клавиша",
      "settings.autostart": "Запускать вместе с Windows",
      "settings.lang": "Язык",
      "settings.lang.auto": "Как в системе",
      "settings.path": "Где freefall.exe",
      "settings.path.auto": "Найден автоматически",
      "settings.saved": "Сохранено",
      "banner.nobrain": "Не найден freefall.exe. Установите его командой scripts\\install.ps1 или укажите путь в настройках",
      "banner.nokey": "Добавьте ключ для модели",
      "banner.open": "Открыть настройки",
      "err.exit": "Агент завершился с ошибкой",
      "overlay.dry": "Проба, ничего не нажимается",
      "overlay.live": "Вживую, Esc дважды остановит",
      "overlay.confirm": "Ждёт вашего решения в панели",
      "overlay.paused": "Пауза: вы двигаете мышь",
      "time.s": "с",
      "time.ago": "назад",
    },
    en: {
      "status.idle": "Waiting for you",
      "status.starting": "Starting",
      "status.thinking": "Thinking",
      "status.working": "Working",
      "status.confirm": "Needs you",
      "status.paused": "Paused",
      "status.done": "Done",
      "status.stopped": "Stopped",
      "status.error": "Error",
      "placeholder.task": "What should I do on this PC?",
      "mode.dry": "Dry run",
      "mode.live": "Live",
      "hint.dry": "The model looks at the screen and plans. Nothing is clicked",
      "hint.live": "Moves the mouse and types. Esc twice stops it",
      "hint.hotkey.busy": "Another program uses this shortcut. Pick another one in Settings",
      "btn.run": "Run (Enter)",
      "btn.stop": "Stop",
      "btn.history": "History",
      "btn.settings": "Settings",
      "btn.pin": "Keep open when clicking away",
      "btn.back": "Back",
      "btn.save": "Save",
      "btn.delete": "Delete",
      "btn.check": "Check this computer",
      "btn.quit": "Quit Freefall",
      "btn.log": "Log",
      "btn.clear": "Clear",
      "empty.examples": "Try",
      "empty.recent": "Recent",
      "hint.enter": "run",
      "hint.open": "open from anywhere",
      "ex.1": "Open Notepad and type “Hello”",
      "ex.2": "Open Calculator and work out 17 × 23",
      "ex.3": "Open the display settings",
      "step.looking": "Looking at the screen",
      "step.turn": "turn",
      "chip.free": "free",
      "confirm.title": "The agent asks for permission",
      "confirm.allow": "Allow",
      "confirm.deny": "Deny",
      "confirm.auto": "Denied without an answer in",
      "live.title": "Live mode",
      "live.body": "Freefall will move the mouse and type on this computer. Keep your hands off while it works: any move of yours pauses it. Stop it any time: press Esc twice.",
      "live.ok": "Got it, run",
      "live.cancel": "Cancel",
      "history.title": "History",
      "history.empty": "Your tasks will show up here",
      "settings.title": "Settings",
      "settings.model": "Model",
      "settings.model.note": "Each turn sends a screenshot to the model you pick",
      "settings.custom": "Custom: vendor:model",
      "settings.via.proxy": "your OpenAI-compatible proxy",
      "settings.compat": "OpenAI-compatible base URL",
      "settings.keys": "API keys",
      "settings.keys.note": "Stored in Windows Credential Manager. The app only shows the last 4 characters",
      "settings.key.saved": "saved",
      "result.dry": "Dry run: the plan is ready, nothing was pressed. Switch to Live to do it",
      "settings.keys.more": "Keys for other services",
      "settings.key.none": "no key",
      "settings.key.placeholder": "Paste a key",
      "settings.safety": "Safety",
      "settings.decider": "Risk check before actions",
      "settings.decider.local": "On this computer, free",
      "settings.decider.luna": "GPT-6 Luna, sharper (needs an OpenAI key)",
      "settings.turns": "Turns per task, at most",
      "settings.app": "App",
      "settings.hotkey": "Shortcut",
      "settings.autostart": "Start with Windows",
      "settings.lang": "Language",
      "settings.lang.auto": "System",
      "settings.path": "Where freefall.exe is",
      "settings.path.auto": "Found automatically",
      "settings.saved": "Saved",
      "banner.nobrain": "freefall.exe was not found. Install it with scripts\\install.ps1 or set its path in Settings",
      "banner.nokey": "Add a key for the model",
      "banner.open": "Open Settings",
      "err.exit": "The agent quit with an error",
      "overlay.dry": "Dry run, nothing is clicked",
      "overlay.live": "Live, Esc twice stops it",
      "overlay.confirm": "Waiting for your answer in the panel",
      "overlay.paused": "Paused: you are using the mouse",
      "time.s": "s",
      "time.ago": "ago",
    },
  };

  let lang = (navigator.language || "en").toLowerCase().startsWith("ru") ? "ru" : "en";

  function setLang(pref) {
    if (pref === "ru" || pref === "en") lang = pref;
    else lang = (navigator.language || "en").toLowerCase().startsWith("ru") ? "ru" : "en";
    document.documentElement.lang = lang;
    return lang;
  }

  function t(key) {
    return (STRINGS[lang] && STRINGS[lang][key]) || STRINGS.en[key] || key;
  }

  function apply(root) {
    (root || document).querySelectorAll("[data-i18n]").forEach((el) => (el.textContent = t(el.dataset.i18n)));
    (root || document).querySelectorAll("[data-i18n-placeholder]").forEach((el) => (el.placeholder = t(el.dataset.i18nPlaceholder)));
    (root || document).querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
      el.setAttribute("aria-label", el.title);
    });
  }

  const KEY_NAMES = {
    cmd: "Win", win: "Win", command: "Win", super: "Win", meta: "Win",
    option: "Alt", alt: "Alt", control: "Ctrl", ctrl: "Ctrl", shift: "Shift",
    enter: "Enter", return: "Enter", esc: "Esc", escape: "Esc", tab: "Tab", space: "Space",
    backspace: "Backspace", delete: "Del", up: "↑", down: "↓", left: "←", right: "→",
    pageup: "PgUp", pagedown: "PgDn", home: "Home", end: "End",
  };

  function prettyKeys(spec) {
    return spec
      .split("+")
      .map((k) => KEY_NAMES[k.toLowerCase()] || (k.length === 1 ? k.toUpperCase() : k.charAt(0).toUpperCase() + k.slice(1)))
      .join(" + ");
  }

  function quoted(raw) {
    const m = raw.match(/"((?:[^"\\]|\\.)*)"/);
    return m ? m[1].replace(/\\"/g, '"') : "";
  }

  function clip(s, n) {
    s = String(s || "");
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }

  const VERB_ALIAS = {
    doubleclick: "double", double_click: "double", dblclick: "double", rightclick: "click", right_click: "click",
    mouse_move: "move", hover: "move", key: "press", hotkey: "press", keypress: "press", sleep: "wait",
    finish: "done", write: "type",
  };

  /* "click 640 360" -> {verb: "click", label: "Click"} in the current language. */
  function describe(raw) {
    raw = String(raw || "").trim();
    const first = (raw.split(/\s+/)[0] || "").toLowerCase();
    const verb = VERB_ALIAS[first] || first;
    const rest = raw.slice(first.length).trim();
    const q = quoted(raw);
    const ru = lang === "ru";
    let label;
    switch (verb) {
      case "click":
        label = /\bright\b/.test(rest) || first.startsWith("right") ? (ru ? "Клик правой кнопкой" : "Right-click") : ru ? "Клик" : "Click";
        break;
      case "double": label = ru ? "Двойной клик" : "Double-click"; break;
      case "move": label = ru ? "Ведёт курсор" : "Moves the pointer"; break;
      case "drag": label = ru ? "Перетаскивает" : "Drags"; break;
      case "type": label = (ru ? "Печатает «" : "Types “") + clip(q, 48) + (ru ? "»" : "”"); break;
      case "press": label = (ru ? "Нажимает " : "Presses ") + prettyKeys(rest.split(/\s+/)[0] || ""); break;
      case "hold": label = (ru ? "Удерживает " : "Holds ") + prettyKeys(rest.split(/\s+/)[0] || ""); break;
      case "scroll": {
        const dir = /\b(up|вверх)\b/i.test(rest) ? (ru ? " вверх" : " up") : /\b(down|вниз)\b/i.test(rest) ? (ru ? " вниз" : " down") : "";
        label = (ru ? "Прокручивает" : "Scrolls") + dir;
        break;
      }
      case "wait": {
        const ms = parseInt(rest, 10);
        const s = isFinite(ms) ? (ms / 1000).toLocaleString(ru ? "ru" : "en", { maximumFractionDigits: 1 }) : "";
        label = (ru ? "Ждёт " : "Waits ") + s + " " + t("time.s");
        break;
      }
      case "done": label = (ru ? "Готово" : "Done") + (q ? ": " + clip(q, 60) : ""); break;
      case "say": label = clip(q, 80); break;
      case "note": label = ru ? "Записывает заметку" : "Takes a note"; break;
      case "task": label = ru ? "Обновляет список задач" : "Updates the task list"; break;
      case "inspect": label = ru ? "Осматривает элемент" : "Inspects an element"; break;
      case "point": label = (ru ? "Наводится: " : "Aims at: ") + clip(q, 48); break;
      case "el_press": label = ru ? "Нажимает элемент" : "Presses an element"; break;
      case "el_type": label = (ru ? "Печатает в поле «" : "Types into a field “") + clip(q, 40) + (ru ? "»" : "”"); break;
      case "el_focus": label = ru ? "Переходит к элементу" : "Focuses an element"; break;
      default: label = clip(raw, 60);
    }
    return { verb, label };
  }

  function money(usd) {
    if (usd == null) return null;
    if (usd === 0) return t("chip.free");
    if (usd < 0.0001) return "< $0.0001";
    return "$" + (usd < 0.01 ? usd.toFixed(4) : usd.toFixed(3));
  }

  // Russian has three plural forms: 1 ход, 2 хода, 5 ходов.
  const FORMS = {
    ru: { turns: ["ход", "хода", "ходов"], tokens: ["токен", "токена", "токенов"] },
    en: { turns: ["turn", "turns"], tokens: ["token", "tokens"] },
  };
  function plural(n, key) {
    const f = (FORMS[lang] || FORMS.en)[key];
    const rule = new Intl.PluralRules(lang === "ru" ? "ru" : "en").select(Number(n));
    if (lang === "ru") return f[{ one: 0, few: 1 }[rule] ?? 2];
    return f[rule === "one" ? 0 : 1];
  }

  function num(n) {
    return Number(n || 0).toLocaleString(lang === "ru" ? "ru" : "en");
  }

  window.FF = { t, apply, setLang, describe, prettyKeys, money, num, plural, clip, get lang() { return lang; } };
})();
