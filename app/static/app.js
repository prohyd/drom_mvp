"use strict";

const SOURCE_LABELS = {
  fedresurs: "Федресурс / ЕФРСБ",
  sudrf: "ГАС РФ «Правосудие»",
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

function updateMode(mode) {
  const live = Object.values(mode).includes("live");
  document.querySelector("#mode-badge").textContent = live ? "MVP · смешанный" : "MVP · демо";
  const liveDetails = [];
  if (mode.fedresurs === "live") {
    liveDetails.push("Для Федресурса откроется отдельное окно Edge: поиск запускается вручную, затем SellerCheck считывает полученный сайтом ответ.");
  }
  if (mode.fssp === "live") {
    liveDetails.push("При проверке ФССП введённые ФИО, дата рождения и регионы передаются на официальный сайт ФССП.");
  }
  if (mode.sudrf === "live") {
    liveDetails.push("Судебные дела проверяются только по гражданским делам первой инстанции Москвы; это не общероссийская проверка.");
  }
  [document.querySelector("#intro-mode-notice"), document.querySelector("#report-mode-notice")].forEach((notice) => {
    const title = element("strong", "", live ? "Смешанный режим." : "Демонстрационный режим.");
    const text = live
      ? ` Реальные запросы выполняются только к источникам с пометкой «Официальный ответ». Остальные блоки демонстрационные. ${liveDetails.join(" ")}`
      : " Сейчас используются мок-адаптеры без обращения к источникам. Показанные находки не относятся к введённому человеку. Код демо-капчи — 1234.";
    notice.replaceChildren(title, document.createTextNode(text));
  });
}

async function loadMode() {
  try {
    updateMode(await api("/api/mode"));
  } catch {
    // The report repeats mode information after a successful check.
  }
}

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
    const validation = Array.isArray(data.detail)
      ? data.detail.map((item) => item.msg).join("; ")
      : data.detail;
    throw new Error(validation || "Не удалось выполнить запрос. Попробуйте ещё раз.");
  }
  return data;
}

async function loadRegions() {
  const container = document.querySelector("#region-options");
  try {
    const regions = await api("/api/regions");
    container.replaceChildren();
    regions.forEach((region) => {
      const label = element("label", "region-option");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "regions";
      checkbox.value = region.code;
      checkbox.addEventListener("change", () => handleRegionChange(checkbox));
      label.append(checkbox, element("span", "", `${region.name} (${region.code})`));
      container.append(label);
    });
  } catch (error) {
    container.replaceChildren(element("span", "muted", error.message));
  }
}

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

function validateClient(query) {
  if (!form.checkValidity()) {
    form.reportValidity();
    return false;
  }
  if (!query.regions.length) {
    showFormError("Выберите хотя бы один регион поиска.");
    return false;
  }
  return true;
}

function showFormError(message) {
  formError.textContent = message;
  formError.hidden = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  formError.hidden = true;
  const query = queryFromForm();
  if (!validateClient(query)) return;
  submitButton.disabled = true;
  const serial = ++requestSerial;
  try {
    const result = await api("/api/checks", { method: "POST", body: JSON.stringify(query) });
    if (serial !== requestSerial) return;
    activeCheckId = result.id;
    lastPayload = "";
    formPanel.hidden = true;
    document.querySelector("#intro").hidden = true;
    document.querySelector("#source-explainer").hidden = true;
    report.hidden = false;
    render(result);
    report.scrollIntoView({ behavior: "smooth", block: "start" });
    schedulePoll();
  } catch (error) {
    showFormError(error.message);
  } finally {
    submitButton.disabled = false;
  }
});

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
      showFormError(error.message);
      report.prepend(element("div", "notice notice-demo", error.message));
    }
  }, 600);
}

function render(result) {
  const payload = JSON.stringify(result);
  if (payload === lastPayload) return;
  lastPayload = payload;
  updateMode(Object.fromEntries(Object.entries(result.sources).map(([name, state]) => [name, state.demo ? "demo" : "live"])));
  renderRisk(result);
  renderSources(result.sources);
  const nextSteps = document.querySelector("#next-steps");
  nextSteps.replaceChildren(...result.next_steps.map((step) => element("li", "", step)));
}

function renderRisk(result) {
  const card = document.querySelector("#risk-card");
  card.className = `risk-card ${result.risk.level}`;
  document.querySelector("#risk-label").textContent = result.risk.label;
  document.querySelector("#risk-status").textContent = result.status === "running"
    ? "Проверка ещё выполняется"
    : result.status === "waiting_manual"
      ? "Нужно действие в окне Edge"
      : result.risk.complete ? "Проверка завершена" : "Проверка неполна";
  document.querySelector("#risk-expiry").textContent = `Результат будет удалён из памяти: ${new Date(result.expires_at).toLocaleString("ru-RU")}`;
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
  titleBlock.append(
    element("h3", "", SOURCE_LABELS[state.source] || state.source),
    element("p", "source-coverage", state.coverage),
    element("p", state.demo ? "source-mode" : "source-mode live", state.demo ? "Демонстрационный адаптер" : "Официальный ответ источника"),
  );
  header.append(titleBlock, element("span", `status-pill ${state.status}`, STATUS_LABELS[state.status] || state.status));
  card.append(header, element("p", "source-message", state.message));

  if (state.status === "captcha_required" && state.captcha_image) {
    card.append(renderCaptcha(state));
  }
  if (state.status === "manual_required" && state.action_token) {
    card.append(renderManualBrowser(state));
  }
  if (state.findings.length) {
    card.append(renderFindings(state.findings));
  } else if (state.status === "not_found") {
    card.append(element("p", "notice notice-neutral", "Источник сообщил об отсутствии находок. Это не исключает неполноту данных."));
  }

  const footer = element("div", "source-footer");
  footer.append(element("span", "", state.finished_at ? `Получено: ${new Date(state.finished_at).toLocaleTimeString("ru-RU")}` : "Ожидаем ответ"));
  const link = safeLink(state.manual_url, "Проверить на официальном сайте ↗");
  if (link) footer.append(link);
  card.append(footer);
  return card;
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
  captchaForm.append(input, button);
  captchaForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    try {
      const result = await api(`/api/checks/${activeCheckId}/sources/${state.source}/captcha`, {
        method: "POST",
        body: JSON.stringify({ token: state.captcha_token, answer: input.value }),
      });
      render(result);
      schedulePoll();
    } catch (error) {
      box.append(element("p", "form-error", error.message));
    } finally {
      button.disabled = false;
    }
  });
  box.append(image, captchaForm);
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

document.querySelector("#new-check").addEventListener("click", async () => {
  ++requestSerial;
  clearTimeout(pollTimer);
  const oldId = activeCheckId;
  activeCheckId = null;
  if (oldId) await api(`/api/checks/${oldId}`, { method: "DELETE" }).catch(() => null);
  form.reset();
  document.querySelectorAll('input[name="regions"]').forEach((box) => { box.checked = false; });
  document.querySelector("#region-summary").textContent = "Выберите регионы";
  formError.hidden = true;
  report.hidden = true;
  formPanel.hidden = false;
  document.querySelector("#intro").hidden = false;
  document.querySelector("#source-explainer").hidden = false;
  window.scrollTo({ top: 0, behavior: "smooth" });
});

loadMode();
loadRegions();
