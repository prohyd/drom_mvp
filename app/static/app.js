"use strict";

const SOURCE_LABELS = {
  fedresurs: "Федресурс / ЕФРСБ",
  fssp: "ФССП России",
  sudrf: "Судебные дела",
};
const STATUS_LABELS = {
  pending: "Выполняется",
  ok: "Данные получены",
  not_found: "Находок нет",
  captcha_required: "Нужна капча",
  manual_required: "Нужен поиск в Edge",
  auth_required: "Нужна авторизация",
  insufficient_input: "Нужны данные",
  unavailable: "Недоступен",
  error: "Ошибка",
};
const CONFIDENCE_LABELS = {
  high: "Высокая уверенность",
  medium: "Вероятное совпадение",
  low: "Возможный тёзка",
};
const KIND_LABELS = {
  bankruptcy_notice: "Банкротство",
  court_case_general: "Суд общей юрисдикции",
  court_case_arbitration: "Арбитражное дело",
  enforcement_proceeding: "Исполнительное производство",
  other: "Другое",
};
const VERDICT_TONES = {
  avoid: "red",
  clarify: "yellow",
  proceed: "green",
};

const form = document.querySelector("#seller-form");
const formPanel = document.querySelector("#check-panel");
const landingInfo = document.querySelector("#landing-info");
const report = document.querySelector("#report");
const reportError = document.querySelector("#report-error");
const sourcesElement = document.querySelector("#sources");
const formError = document.querySelector("#form-error");
const submitButton = document.querySelector("#submit-button");
const basisButton = document.querySelector("#risk-basis");
const feedback = document.querySelector("#feedback");
const feedbackForm = document.querySelector("#feedback-form");
const feedbackError = document.querySelector("#feedback-error");
const feedbackSubmit = document.querySelector("#feedback-submit");
const feedbackThanks = document.querySelector("#feedback-thanks");
let activeCheckId = null;
let pollTimer = null;
let lastPayload = "";
let requestSerial = 0;
let currentBasis = null;
let pendingFeedback = null;

const scrollBehavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function safeLink(url, label) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:") return null;
    const link = element("a", "", label);
    link.href = parsed.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return null;
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail : "Не удалось выполнить запрос. Попробуйте ещё раз.");
    if (response.status === 422 && Array.isArray(data.detail)) error.validation = data.detail;
    error.status = response.status;
    throw error;
  }
  return data;
}

const regionSearch = document.querySelector("#region-search");
const birthDateInput = form.querySelector('[name="birth_date"]');

function normalizeRegionSearch(value) {
  return value.toLocaleLowerCase("ru-RU").replace(/ё/g, "е").replace(/\s+/g, " ").trim();
}

function filterRegions() {
  const query = normalizeRegionSearch(regionSearch.value);
  const options = [...document.querySelectorAll("#region-options .region-option")];
  let visible = 0;
  options.forEach((option) => {
    const matches = normalizeRegionSearch(option.dataset.search || "").includes(query);
    option.hidden = !matches;
    if (matches) visible += 1;
  });
  document.querySelector("#region-empty").hidden = visible !== 0;
}

async function loadRegions() {
  const container = document.querySelector("#region-options");
  try {
    const regions = await api("/api/regions");
    container.replaceChildren();
    regions.forEach((region) => {
      const label = element("label", "region-option");
      const caption = String(region.code) === "-1" ? region.name : `${region.name} (${region.code})`;
      label.dataset.search = caption;
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "regions";
      checkbox.value = region.code;
      checkbox.addEventListener("change", () => handleRegionChange(checkbox));
      label.append(checkbox, element("span", "", caption));
      container.append(label);
    });
    regionSearch.disabled = false;
    filterRegions();
  } catch (error) {
    regionSearch.disabled = true;
    document.querySelector("#region-empty").hidden = true;
    container.replaceChildren(element("span", "muted", error.message));
  }
}

regionSearch.addEventListener("input", filterRegions);
regionSearch.addEventListener("keydown", (event) => {
  if (event.key === "Enter") event.preventDefault();
  if (event.key === "Escape") {
    document.querySelector("#region-picker").open = false;
    document.querySelector("#region-picker summary").focus();
  }
});
document.querySelector("#region-picker").addEventListener("toggle", (event) => {
  if (event.currentTarget.open) regionSearch.focus();
});

function formatBirthDate(value) {
  const digits = value.replace(/\D/g, "").slice(0, 8);
  if (digits.length <= 2) return digits;
  if (digits.length <= 4) return `${digits.slice(0, 2)}.${digits.slice(2)}`;
  return `${digits.slice(0, 2)}.${digits.slice(2, 4)}.${digits.slice(4)}`;
}

function applyBirthDateMask(caret) {
  const digitsBeforeCaret = birthDateInput.value.slice(0, caret).replace(/\D/g, "").length;
  birthDateInput.value = formatBirthDate(birthDateInput.value);
  if (!digitsBeforeCaret) {
    birthDateInput.setSelectionRange(0, 0);
    return;
  }
  let seen = 0;
  let position = birthDateInput.value.length;
  for (let index = 0; index < birthDateInput.value.length; index += 1) {
    if (/\d/.test(birthDateInput.value[index])) seen += 1;
    if (seen === digitsBeforeCaret) {
      position = index + 1;
      break;
    }
  }
  birthDateInput.setSelectionRange(position, position);
}

birthDateInput.addEventListener("input", () => {
  applyBirthDateMask(birthDateInput.selectionStart ?? birthDateInput.value.length);
});
birthDateInput.addEventListener("keydown", (event) => {
  const start = birthDateInput.selectionStart;
  const end = birthDateInput.selectionEnd;
  if (start === null || start !== end) return;
  const value = birthDateInput.value;
  let removeAt = -1;
  let caret = start;
  if (event.key === "Backspace" && value[start - 1] === ".") {
    removeAt = start - 2;
    caret = start - 2;
  } else if (event.key === "Delete" && value[start] === ".") {
    removeAt = start + 1;
  }
  if (removeAt < 0) return;
  event.preventDefault();
  birthDateInput.value = value.slice(0, removeAt) + value.slice(removeAt + 1);
  applyBirthDateMask(caret);
});

function handleRegionChange(changed) {
  const boxes = [...document.querySelectorAll('input[name="regions"]')];
  if (changed.value === "-1" && changed.checked) {
    boxes.forEach((box) => { if (box !== changed) box.checked = false; });
  } else if (changed.checked) {
    const all = boxes.find((box) => box.value === "-1");
    if (all) all.checked = false;
  }
  const selected = boxes.filter((box) => box.checked);
  document.querySelector("#region-summary").textContent = selected.length
    ? `Выбрано: ${selected.length}`
    : "Выберите регионы";
}

function selectedRegions() {
  return [...document.querySelectorAll('input[name="regions"]:checked')].map((box) => box.value);
}

function queryFromForm() {
  const data = new FormData(form);
  return {
    last_name: data.get("last_name"),
    first_name: data.get("first_name"),
    patronymic: data.get("patronymic"),
    birth_date: data.get("birth_date"),
    regions: selectedRegions(),
  };
}

const regionPicker = document.querySelector("#region-picker");
const regionControl = regionPicker.querySelector("summary");

document.addEventListener("click", (event) => {
  if (!regionPicker.contains(event.target)) regionPicker.open = false;
});

function showInvalidFields(fields) {
  fields.forEach((field) => field?.setAttribute("aria-invalid", "true"));
  showFormError("Некорректные данные ввода");
}

function clearInvalidFields() {
  form.querySelectorAll('[aria-invalid="true"]').forEach((field) => {
    field.removeAttribute("aria-invalid");
  });
}

form.addEventListener("input", (event) => {
  const field = event.target.name === "regions" ? regionControl : event.target;
  field.removeAttribute("aria-invalid");
});

function validateClient(query) {
  const invalid = [...form.elements].filter((field) => field.validity && !field.validity.valid);
  if (!query.regions.length) invalid.push(regionControl);
  if (!invalid.length) return true;
  showInvalidFields(invalid);
  invalid[0].focus();
  return false;
}

function showFormError(message) {
  formError.textContent = message;
  formError.hidden = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  formError.hidden = true;
  clearInvalidFields();
  const query = queryFromForm();
  if (!validateClient(query)) return;
  submitButton.disabled = true;
  const serial = ++requestSerial;
  try {
    const result = await api("/api/checks", { method: "POST", body: JSON.stringify(query) });
    if (serial !== requestSerial) return;
    const url = new URL(window.location.href);
    url.searchParams.set("report", result.id);
    history.replaceState(null, "", url);
    openReport(result);
  } catch (error) {
    if (serial !== requestSerial) return;
    if (!report.hidden) {
      reportError.textContent = error.validation
        ? "Не удалось запустить новую проверку. Вернитесь к форме и проверьте данные."
        : error.message;
      reportError.hidden = false;
    } else if (error.validation) {
      showInvalidFields(error.validation.map(({ loc }) => {
        const name = loc?.[1];
        return name === "regions" ? regionControl : form.elements.namedItem(name);
      }));
    } else {
      showFormError(error.message);
    }
  } finally {
    submitButton.disabled = false;
  }
});

function openReport(result) {
  clearTimeout(pollTimer);
  activeCheckId = result.id;
  lastPayload = "";
  sourcesElement.replaceChildren();
  resetFeedback();
  reportError.hidden = true;
  formPanel.hidden = true;
  landingInfo.hidden = true;
  report.hidden = false;
  render(result);
  document.querySelector("#report-title").focus({ preventScroll: true });
  report.scrollIntoView({ behavior: scrollBehavior, block: "start" });
  if (result.status === "running") schedulePoll();
}

async function loadLinkedReport() {
  const id = new URLSearchParams(window.location.search).get("report");
  if (!id) return;
  const serial = ++requestSerial;
  try {
    const result = await api("/api/checks/" + encodeURIComponent(id));
    if (serial === requestSerial) openReport(result);
  } catch (error) {
    if (serial !== requestSerial) return;
    showFormError([404, 410].includes(error.status)
      ? "Отчёт недоступен или срок его хранения истёк. Запустите новую проверку."
      : error.message);
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (!activeCheckId) return;
  const checkId = activeCheckId;
  pollTimer = setTimeout(async () => {
    const serial = requestSerial;
    try {
      const result = await api(`/api/checks/${encodeURIComponent(checkId)}`);
      if (serial !== requestSerial) return;
      reportError.hidden = true;
      render(result);
      if (result.status === "running") schedulePoll();
    } catch (error) {
      if (serial !== requestSerial) return;
      reportError.textContent = [404, 410].includes(error.status)
        ? "Отчёт недоступен или срок его хранения истёк. Запустите новую проверку."
        : "Не удалось обновить отчёт. Перезагрузите страницу, чтобы повторить запрос.";
      reportError.hidden = false;
      if ([404, 410].includes(error.status)) {
        feedback.hidden = true;
        document.querySelector("#risk-card").hidden = true;
        document.querySelector(".sources-heading").hidden = true;
        sourcesElement.hidden = true;
      }
    }
  }, 600);
}

function render(result) {
  const payload = JSON.stringify(result);
  if (payload === lastPayload) return;
  lastPayload = payload;
  renderRisk(result);
  renderSources(result.sources);
  feedback.hidden = result.status !== "done";
  document.querySelector("#risk-card").hidden = false;
  document.querySelector(".sources-heading").hidden = false;
  sourcesElement.hidden = false;
}

function renderRisk(result) {
  const risk = result.risk;
  const recommendation = risk.recommendation;
  const card = document.querySelector("#risk-card");
  card.className = `risk-card ${VERDICT_TONES[recommendation] || "neutral"}`;
  document.querySelector("#risk-label").textContent = risk.label;
  document.querySelector("#risk-status").textContent = recommendation === "demo"
    ? "Демонстрационный отчёт"
    : recommendation === "pending" ? "Проверка продавца" : "Рекомендация SellerCheck";
  const action = {
    waiting_captcha: "Введите код с картинки в карточке ФССП, чтобы продолжить проверку.",
    waiting_manual: "Завершите поиск в окне Edge и считайте результат в карточке Федресурса.",
  }[result.status];
  const serverReason = risk.reason || risk.triggers?.[0];
  const reason = document.querySelector("#risk-reason");
  reason.textContent = recommendation === "pending" && action
    ? action : serverReason || "";
  const completeness = document.querySelector("#risk-completeness");
  completeness.textContent = [risk.incomplete_reason, recommendation !== "pending" ? action : null]
    .filter((message) => message && message !== reason.textContent).join(" ");
  completeness.hidden = !completeness.textContent;
  const basis = risk.basis;
  currentBasis = result.sources[basis?.source]?.findings?.[basis?.finding_index] ? basis : null;
  basisButton.hidden = !currentBasis;
}

basisButton.addEventListener("click", () => {
  if (!currentBasis) return;
  const target = document.getElementById(findingId(currentBasis.source, currentBasis.finding_index));
  if (!target) return;
  target.closest(".source-details").open = true;
  target.open = true;
  target.querySelector("summary").focus({ preventScroll: true });
  target.scrollIntoView({ behavior: scrollBehavior, block: "center" });
});

function renderSources(states) {
  for (const source of Object.keys(SOURCE_LABELS)) {
    const previous = document.getElementById(`source-${source}`);
    const state = states[source];
    if (!state) {
      previous?.remove();
      continue;
    }
    const payload = JSON.stringify(state);
    if (previous?.sourcePayload === payload) continue;
    const card = renderSource(state);
    card.sourcePayload = payload;
    if (!previous) {
      sourcesElement.append(card);
      continue;
    }
    const openIds = new Set([...previous.querySelectorAll("details[open]")].map((node) => node.id));
    const focusedId = previous.contains(document.activeElement)
      ? document.activeElement.closest("summary")?.parentElement.id : null;
    previous.replaceWith(card);
    for (const id of openIds) {
      const node = document.getElementById(id);
      if (node) node.open = true;
    }
    if (focusedId) document.getElementById(focusedId)?.querySelector("summary")?.focus({ preventScroll: true });
  }
}

function renderSource(state) {
  const card = element("article", "source-card");
  card.id = `source-${state.source}`;
  const header = element("div", "source-header");
  const isRegionalCourtSearch = state.source === "sudrf" && !state.demo;
  const labels = element("div", "source-labels");
  labels.append(element("span", `status-pill ${state.status}`, STATUS_LABELS[state.status] || state.status));
  if (state.demo) labels.append(element("span", "status-pill", "Демонстрационные данные"));
  header.append(element("h3", "", SOURCE_LABELS[state.source]), labels);
  card.append(header);
  if (state.message) card.append(element("p", "source-message", state.message));

  if (state.status === "captcha_required" && state.captcha_image) {
    card.append(renderCaptcha(state));
  } else if (state.source === "fssp" && ["error", "unavailable"].includes(state.status)) {
    card.append(createCaptchaRetry());
  }
  if (state.status === "manual_required" && state.action_token) {
    card.append(renderManualBrowser(state));
  }
  const details = element("details", "source-details");
  details.id = `source-details-${state.source}`;
  const findings = state.findings || [];
  details.append(element("summary", "", findings.length
    ? `Найденные записи (${findings.length})` : "Условия поиска и источник"));
  if (state.coverage) details.append(element("p", "coverage", state.coverage));
  if (state.partial_coverage) {
    details.append(element("p", "coverage", "Охват поиска ограничен."));
  }
  if (findings.length) details.append(renderFindings(state.source, findings));
  const footer = element("div", "source-footer");
  if (state.finished_at) footer.append(element("span", "", `Получено в ${new Date(state.finished_at).toLocaleTimeString("ru-RU")}`));
  const linkLabel = isRegionalCourtSearch ? "Официальный портал Москвы ↗" : "Проверить на официальном сайте ↗";
  const link = safeLink(state.manual_url, linkLabel);
  if (link) footer.append(link);
  if (isRegionalCourtSearch) {
    const aggregatorLink = safeLink("https://reputation.su/search", "Репутация, сторонний источник ↗");
    if (aggregatorLink) footer.append(aggregatorLink);
  }
  if (footer.childElementCount) details.append(footer);
  card.append(details);
  return card;
}

function createCaptchaRetry() {
  const button = element("button", "secondary-button captcha-retry", "Запустить проверку заново");
  button.type = "button";
  button.dataset.action = "retry-fssp-captcha";
  button.addEventListener("click", () => {
    if (submitButton.disabled) return;
    if (!form.checkValidity() || !selectedRegions().length) {
      showNewCheck();
      return;
    }
    form.requestSubmit();
  });
  return button;
}

function renderCaptcha(state) {
  const box = element("div", "captcha-box");
  const image = document.createElement("img");
  image.src = state.captcha_image;
  image.alt = state.demo ? "Демонстрационная капча ФССП с кодом 1234" : "Капча официального сайта ФССП";
  const captchaForm = element("form", "captcha-form");
  const input = document.createElement("input");
  input.name = "answer";
  input.required = true;
  input.maxLength = 64;
  input.autocomplete = "off";
  input.inputMode = state.demo ? "numeric" : "text";
  input.spellcheck = false;
  input.setAttribute("aria-label", "Код с картинки");
  input.placeholder = "Код с картинки";
  const button = element("button", "primary-button", "Продолжить");
  button.type = "submit";
  const retryButton = createCaptchaRetry();
  const errorBox = element("p", "form-error", "");
  errorBox.hidden = true;
  errorBox.setAttribute("role", "alert");
  captchaForm.append(input, button, retryButton);
  captchaForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const serial = requestSerial;
    button.disabled = true;
    retryButton.disabled = true;
    errorBox.hidden = true;
    try {
      const result = await api(`/api/checks/${activeCheckId}/sources/${state.source}/captcha`, {
        method: "POST",
        body: JSON.stringify({ token: state.captcha_token, answer: input.value }),
      });
      if (serial !== requestSerial) return;
      reportError.hidden = true;
      render(result);
      if (result.status === "running") schedulePoll();
    } catch (error) {
      if (serial !== requestSerial) return;
      errorBox.textContent = error.status === 404
        ? "Срок хранения отчёта истёк. Запустите проверку заново, чтобы получить новую капчу."
        : error.message;
      errorBox.hidden = false;
      input.setAttribute("aria-invalid", "true");
    } finally {
      button.disabled = false;
      retryButton.disabled = false;
    }
  });
  box.append(image, captchaForm, errorBox);
  return box;
}

function renderManualBrowser(state) {
  const box = element("div", "manual-box");
  const steps = element("ol", "manual-steps");
  [
    "Переключитесь в открытое окно Edge и при необходимости пройдите проверку сайта.",
    "Проверьте ФИО или ИНН, нажмите поиск и дождитесь ответа ЕФРСБ.",
    "Вернитесь в SellerCheck и считайте полученный результат.",
  ].forEach((text) => steps.append(element("li", "", text)));
  const button = element("button", "secondary-button manual-button", "Считать результаты");
  button.type = "button";
  const errorBox = element("p", "form-error", "");
  errorBox.hidden = true;
  errorBox.setAttribute("role", "alert");
  button.addEventListener("click", async () => {
    const serial = requestSerial;
    button.disabled = true;
    errorBox.hidden = true;
    try {
      const result = await api(`/api/checks/${activeCheckId}/sources/${state.source}/manual`, {
        method: "POST",
        body: JSON.stringify({ token: state.action_token }),
      });
      if (serial !== requestSerial) return;
      reportError.hidden = true;
      render(result);
      if (result.status === "running") schedulePoll();
    } catch (error) {
      if (serial !== requestSerial) return;
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
  box.append(steps, button, errorBox);
  return box;
}


function findingId(source, index) {
  return `finding-${source}-${index}`;
}

function findingStatus(source, finding) {
  if (source === "fedresurs") {
    if (finding.bankruptcy_status === "active") {
      return finding.bankruptcy_status_verified ? "Действующая процедура подтверждена" : "Источник указал действующую процедуру";
    }
    if (finding.bankruptcy_status === "closed") {
      return finding.bankruptcy_status_verified
        ? "Процедура завершена или прекращена"
        : "Источник указал завершение или прекращение процедуры";
    }
    return "Статус процедуры не установлен";
  }
  if (source === "fssp") {
    if (finding.enforcement_ended === true) {
      const debt = { true: "Долг погашен", false: "Задолженность сохраняется" }[finding.debt_paid]
        || "Погашение долга не подтверждено";
      return `Производство окончено. ${debt}.`;
    }
    if (finding.enforcement_ended === false) return "Производство продолжается";
    return "Статус производства не установлен";
  }
  return finding.status;
}

function courtFindingRows(finding, date) {
  return [
    ["Суд", finding.court_or_authority],
    ["Предмет требования", finding.court_subject],
    ["Состояние дела", finding.status],
    ["Стадия", finding.stage !== finding.status ? finding.stage : null],
    [finding.court_hearing ? "Заседание по данным суда" : finding.court_date_label || "Дата",
      finding.court_hearing || date],
    ["Решение первой инстанции", finding.court_first_decision],
    ["Решение апелляции", finding.court_appeal_decision],
    ["Результат рассмотрения", finding.court_outcome !== finding.status ? finding.court_outcome : null],
    ["Роль участника", finding.court_role || "Роль в деле не установлена"],
    ["Почему найдено дело", finding.match_basis || CONFIDENCE_LABELS[finding.match_confidence]],
    ["Источник", finding.origin],
  ];
}

function renderCourtContext(finding) {
  const context = element("div", "court-context");
  if (/^судебный приказ\s*\.?$/iu.test(finding.status?.trim() || "")) {
    context.append(element("p", "", "Судебный приказ — постановление о взыскании денег или истребовании движимого имущества."));
    if (!finding.court_subject) {
      context.append(element("p", "", "В этой записи предмет требования не указан."));
    }
    context.append(element("p", "", "На сайте суда по номеру дела сверьте участника и проверьте, о чём был приказ и не отменён ли он."));
  } else {
    if (!finding.court_subject) {
      context.append(element("p", "", "В этой записи предмет требования не указан."));
    }
    context.append(element("p", "", "Сверьте участника и предмет требования по номеру дела на сайте суда."));
  }
  return context;
}

function renderFindings(source, findings) {
  const records = element("div", "records");
  findings.forEach((finding, index) => {
    const record = element("details", "record");
    record.id = findingId(source, index);
    const isCourt = source === "sudrf";
    const number = finding.case_number;
    const heading = number ? (/^№\s*/.test(number) ? number : `№ ${number}`) : finding.title;
    const summary = element("summary", "", heading);
    if (isCourt && finding.category) summary.append(element("span", "record-category", finding.category));
    record.append(summary);
    const body = element("dl", "record-fields");
    const date = finding.date ? new Date(`${finding.date}T00:00:00`).toLocaleDateString("ru-RU") : null;
    const rows = isCourt ? courtFindingRows(finding, date) : [
      ["Сведения", finding.case_number ? finding.title : null],
      ["Вид записи", KIND_LABELS[finding.kind]],
      ["Дата", date],
      ["Сумма по данным источника", finding.amount_text
        || (typeof finding.amount === "number" ? `${finding.amount.toLocaleString("ru-RU")} ₽` : null)],
      ["Статус", findingStatus(source, finding)],
      ["Сведения о статусе", finding.status],
      ["Орган", finding.court_or_authority],
      ["Совпадение", finding.match_basis || CONFIDENCE_LABELS[finding.match_confidence]],
      ["Источник", finding.origin],
    ];
    for (const [label, value] of rows) {
      if (value) body.append(element("dt", "", label), element("dd", "", value));
    }
    record.append(body);
    if (isCourt && finding.origin) record.append(renderCourtContext(finding));
    const link = safeLink(finding.url, isCourt ? "Открыть карточку дела ↗" : "Открыть запись в источнике ↗");
    if (link) record.append(link);
    records.append(record);
  });
  return records;
}

function submissionId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

function resetFeedback() {
  pendingFeedback = null;
  feedbackForm.reset();
  feedbackForm.hidden = false;
  feedbackError.hidden = true;
  feedbackSubmit.disabled = false;
  feedbackThanks.hidden = true;
}

feedbackForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (feedbackSubmit.disabled || feedbackForm.hidden || feedback.hidden) return;
  const checkId = activeCheckId;
  const serial = requestSerial;
  const payload = Object.fromEntries(new FormData(feedbackForm));
  const serialized = JSON.stringify(payload);
  if (pendingFeedback?.serialized !== serialized) {
    pendingFeedback = { serialized, id: submissionId() };
  }
  feedbackSubmit.disabled = true;
  feedbackError.hidden = true;
  const isCurrent = () => checkId === activeCheckId && serial === requestSerial;
  try {
    const saved = await api("/api/feedback", {
      method: "POST",
      body: JSON.stringify({ ...payload, submission_id: pendingFeedback.id }),
    });
    if (!isCurrent()) return;
    if (saved?.saved !== true) throw new Error();
    feedbackForm.hidden = true;
    feedbackThanks.hidden = false;
    feedbackThanks.focus();
  } catch (error) {
    if (!isCurrent()) return;
    feedbackError.textContent = error.status === 429
      ? "Слишком много попыток. Подождите немного и попробуйте снова."
      : "Не удалось сохранить отзыв. Ваши ответы на месте, попробуйте отправить их снова.";
    feedbackError.hidden = false;
  } finally {
    if (isCurrent()) feedbackSubmit.disabled = false;
  }
});

function showNewCheck() {
  ++requestSerial;
  clearTimeout(pollTimer);
  activeCheckId = null;
  currentBasis = null;
  sourcesElement.replaceChildren();
  resetFeedback();
  submitButton.disabled = false;
  const url = new URL(window.location.href);
  url.searchParams.delete("report");
  history.replaceState(null, "", url);
  form.reset();
  clearInvalidFields();
  regionSearch.value = "";
  filterRegions();
  document.querySelector("#region-picker").open = false;
  document.querySelectorAll('input[name="regions"]').forEach((box) => { box.checked = false; });
  document.querySelector("#region-summary").textContent = "Выберите регионы";
  formError.hidden = true;
  report.hidden = true;
  formPanel.hidden = false;
  landingInfo.hidden = false;
  document.querySelector("#form-title").focus({ preventScroll: true });
  window.scrollTo({ top: 0, behavior: scrollBehavior });
}

document.querySelector("#new-check").addEventListener("click", showNewCheck);

loadRegions();
loadLinkedReport();
