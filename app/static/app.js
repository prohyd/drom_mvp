"use strict";

const SOURCE_LABELS = {
  fedresurs: "Федресурс / ЕФРСБ",
  sudrf: "Судебные дела",
  fssp: "ФССП России",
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

const form = document.querySelector("#seller-form");
const formPanel = document.querySelector("#check-panel");
const report = document.querySelector("#report");
const sourcesElement = document.querySelector("#sources");
const formError = document.querySelector("#form-error");
const submitButton = document.querySelector("#submit-button");
let activeCheckId = null;
let pollTimer = null;
let lastPayload = "";
let requestSerial = 0;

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
    inn: data.get("inn"),
    vehicle_id: data.get("vehicle_id"),
    city: data.get("city"),
    consent: data.get("consent") === "on",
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
    report.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    if (error.validation) {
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
  activeCheckId = result.id;
  lastPayload = "";
  formPanel.hidden = true;
  document.querySelector("#intro").hidden = true;
  report.hidden = false;
  render(result);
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
    showFormError(error.status === 404
      ? "Отчёт недоступен или срок его хранения истёк. Запустите новую проверку."
      : error.message);
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (!activeCheckId) return;
  pollTimer = setTimeout(async () => {
    const serial = requestSerial;
    try {
      const result = await api(`/api/checks/${activeCheckId}`);
      if (serial !== requestSerial) return;
      render(result);
      if (result.status === "running") schedulePoll();
    } catch (error) {
      if (serial !== requestSerial) return;
      showFormError(error.message);
      report.prepend(element("div", "notice notice-neutral", error.message));
    }
  }, 600);
}

function render(result) {
  const payload = JSON.stringify(result);
  if (payload === lastPayload) return;
  lastPayload = payload;
  renderRisk(result);
  renderSources(result.sources);
}

function renderRisk(result) {
  const card = document.querySelector("#risk-card");
  card.className = `risk-card ${result.risk.level}`;
  document.querySelector("#risk-label").textContent = result.risk.label;
  document.querySelector("#risk-status").textContent = result.status === "running"
    ? "Проверка ещё выполняется"
    : result.status === "waiting_manual"
      ? "Нужно действие в окне Edge"
      : result.risk.complete ? "Проверка завершена" : "Проверка неполная";
  const triggers = document.querySelector("#risk-triggers");
  triggers.replaceChildren(...result.risk.triggers.map((trigger) => element("li", "", trigger)));
}

function renderSources(states) {
  sourcesElement.replaceChildren();
  Object.values(states).forEach((state) => sourcesElement.append(renderSource(state)));
}

function renderSource(state) {
  const card = element("article", "source-card");
  const header = element("div", "source-header");
  const titleBlock = element("div");
  const isRegionalCourtSearch = state.source === "sudrf" && !state.demo;
  titleBlock.append(element("h3", "", SOURCE_LABELS[state.source] || state.source));
  header.append(titleBlock, element("span", `status-pill ${state.status}`, STATUS_LABELS[state.status] || state.status));
  card.append(header, element("p", "source-message", state.message));

  if (state.status === "captcha_required" && state.captcha_image) {
    card.append(renderCaptcha(state));
  } else if (state.source === "fssp" && ["error", "unavailable"].includes(state.status)) {
    card.append(createCaptchaRetry());
  }
  if (state.status === "manual_required" && state.action_token) {
    card.append(renderManualBrowser(state));
  }
  if (state.findings.length) {
    card.append(renderFindings(state.findings));
  } else if (state.status === "not_found") {
    card.append(element("p", "notice notice-neutral", "Источник сообщил об отсутствии находок."));
  }

  const footer = element("div", "source-footer");
  footer.append(element("span", "", state.finished_at ? `Получено: ${new Date(state.finished_at).toLocaleTimeString("ru-RU")}` : "Ожидаем ответ"));
  const linkLabel = isRegionalCourtSearch ? "Официальный портал Москвы ↗" : "Проверить на официальном сайте ↗";
  const link = safeLink(state.manual_url, linkLabel);
  if (link) footer.append(link);
  if (isRegionalCourtSearch) {
    const aggregatorLink = safeLink("https://reputation.su/search", "Открыть сторонний агрегатор ↗");
    if (aggregatorLink) footer.append(aggregatorLink);
  }
  card.append(footer);
  return card;
}

function createCaptchaRetry() {
  const button = element("button", "secondary-button captcha-retry", "Запустить проверку заново");
  button.type = "button";
  button.dataset.action = "retry-fssp-captcha";
  button.addEventListener("click", () => {
    if (submitButton.disabled) return;
    formPanel.hidden = false;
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
    button.disabled = true;
    retryButton.disabled = true;
    errorBox.hidden = true;
    try {
      const result = await api(`/api/checks/${activeCheckId}/sources/${state.source}/captcha`, {
        method: "POST",
        body: JSON.stringify({ token: state.captcha_token, answer: input.value }),
      });
      render(result);
      schedulePoll();
    } catch (error) {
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
    button.disabled = true;
    errorBox.hidden = true;
    try {
      const result = await api(`/api/checks/${activeCheckId}/sources/${state.source}/manual`, {
        method: "POST",
        body: JSON.stringify({ token: state.action_token }),
      });
      render(result);
      schedulePoll();
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
  box.append(steps, button, errorBox);
  return box;
}


function renderFindings(findings) {
  const wrap = element("div", "table-wrap");
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const headRow = document.createElement("tr");
  ["Сведения", "Дата", "Сумма / статус", "Орган и номер", "Совпадение", "Источник"].forEach((label) => headRow.append(element("th", "", label)));
  head.append(headRow);
  const body = document.createElement("tbody");
  findings.forEach((finding) => {
    const row = document.createElement("tr");
    const title = element("td", "finding-title");
    title.append(element("div", "", finding.title), element("small", "muted", KIND_LABELS[finding.kind] || finding.kind));
    row.append(title);
    row.append(element("td", "", finding.date ? new Date(`${finding.date}T00:00:00`).toLocaleDateString("ru-RU") : "—"));
    const amountStatus = element("td");
    if (finding.amount !== null) amountStatus.append(element("div", "", `${finding.amount.toLocaleString("ru-RU")} ₽`));
    amountStatus.append(element("div", "", finding.status || "—"));
    row.append(amountStatus);
    const authority = element("td");
    authority.append(element("div", "", finding.court_or_authority || "—"), element("small", "muted", finding.case_number || ""));
    row.append(authority);
    row.append(element("td", "", ""));
    row.lastElementChild.append(element("span", "confidence", CONFIDENCE_LABELS[finding.match_confidence] || finding.match_confidence));
    const sourceCell = element("td");
    const link = safeLink(finding.url, "Открыть ↗");
    if (link) sourceCell.append(link);
    row.append(sourceCell);
    body.append(row);
  });
  table.append(head, body);
  wrap.append(table);
  return wrap;
}

document.querySelector("#new-check").addEventListener("click", () => {
  ++requestSerial;
  clearTimeout(pollTimer);
  activeCheckId = null;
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
  document.querySelector("#intro").hidden = false;
  window.scrollTo({ top: 0, behavior: "smooth" });
});

loadRegions();
loadLinkedReport();
