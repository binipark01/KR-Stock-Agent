(() => {
  "use strict";

  const API_PATH = "/api/trading-journal";
  const sideLabels = {buy: "매수", sell: "매도", hold: "보유", watch: "관찰"};
  const outcomeLabels = {planned: "계획", executed: "실행", skipped: "건너뜀", closed: "청산", unknown: "미확인"};
  const numberFormat = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
  const state = {
    month: "",
    selectedDate: "",
    entries: [],
    days: {},
    summary: {},
    editingId: "",
    loadedMonths: new Set(),
    busy: false,
  };

  function localDateValue(value) {
    const year = value.getFullYear();
    const month = String(value.getMonth() + 1).padStart(2, "0");
    const day = String(value.getDate()).padStart(2, "0");
    return `${year}-${month}-${day}`;
  }

  function monthLabel(month) {
    const [year, monthValue] = month.split("-").map(Number);
    return `${year}년 ${monthValue}월`;
  }

  function dateLabel(dateValue) {
    const [year, month, day] = dateValue.split("-").map(Number);
    return `${year}년 ${month}월 ${day}일`;
  }

  function shiftedMonth(month, offset) {
    const [year, monthValue] = month.split("-").map(Number);
    const shifted = new Date(year, monthValue - 1 + offset, 1);
    return `${shifted.getFullYear()}-${String(shifted.getMonth() + 1).padStart(2, "0")}`;
  }

  function element(tag, className = "", text = "") {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function journalElement(id) {
    return document.getElementById(id);
  }

  function setStatus(message, tone = "", focus = false) {
    const status = journalElement("journalStatus");
    if (!status) return;
    status.textContent = message;
    status.dataset.tone = tone;
    if (focus) status.focus();
  }

  function setBusy(value) {
    state.busy = value;
    document.querySelectorAll("[data-journal-busy]").forEach(button => {
      button.disabled = value;
    });
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, {
      ...options,
      headers: {"Content-Type": "application/json", ...(options.headers || {})},
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(payload.message || "매매일지 요청을 처리하지 못했습니다.");
      error.fields = payload.fields || {};
      throw error;
    }
    return payload;
  }

  function formatMoney(value) {
    const amount = Number(value || 0);
    if (!Number.isFinite(amount)) return "미계산";
    const sign = amount > 0 ? "+" : "";
    return `${sign}${numberFormat.format(amount)}원`;
  }

  function formatRate(value) {
    if (value === null || value === undefined || value === "") return "";
    const rate = Number(value);
    if (!Number.isFinite(rate)) return "";
    return `${rate > 0 ? "+" : ""}${numberFormat.format(rate)}%`;
  }

  function createView() {
    const view = document.createElement("section");
    view.className = "huke-view journal-view";
    view.dataset.terminalView = "journal";
    view.innerHTML = `
      <div class="huke-panel">
        <div class="huke-section-head">
          <div><h2>매매일지</h2></div>
          <div class="journal-head-actions">
            <button class="huke-filter journal-action" type="button" data-journal-action="today" data-journal-busy>오늘</button>
            <button class="huke-filter journal-action journal-action-primary" type="button" data-journal-action="new" data-journal-busy>새 기록</button>
          </div>
        </div>
        <p id="journalStatus" class="journal-status" role="status" aria-live="polite" tabindex="-1"></p>
        <div class="journal-summary-strip" aria-label="월간 매매일지 요약">
          <div class="journal-summary-item"><span>기록</span><strong id="journalSummaryEntries">0건</strong></div>
          <div class="journal-summary-item"><span>기록일</span><strong id="journalSummaryDays">0일</strong></div>
          <div class="journal-summary-item"><span>승 / 패</span><strong id="journalSummaryWins">0 / 0</strong></div>
          <div class="journal-summary-item"><span>실현손익</span><strong id="journalSummaryPnl">0원</strong></div>
        </div>
        <div class="journal-workspace">
          <section class="journal-calendar-panel" aria-labelledby="journalMonthHeading">
            <div class="journal-calendar-toolbar">
              <h3 id="journalMonthHeading"></h3>
              <div class="journal-month-actions">
                <button class="huke-filter journal-month-button" type="button" data-journal-action="previous-month" data-journal-busy aria-label="이전 달">‹</button>
                <button class="huke-filter journal-month-button" type="button" data-journal-action="next-month" data-journal-busy aria-label="다음 달">›</button>
              </div>
            </div>
            <div class="journal-weekdays" aria-hidden="true">
              <span>일</span><span>월</span><span>화</span><span>수</span><span>목</span><span>금</span><span>토</span>
            </div>
            <div id="journalCalendar" class="journal-calendar" role="grid" aria-labelledby="journalMonthHeading"></div>
          </section>
          <aside class="journal-editor-panel" aria-labelledby="journalFormHeading">
            <div class="journal-editor-head">
              <h3 id="journalFormHeading">새 기록</h3>
              <span id="journalEditingState" class="huke-code">선택 날짜에 추가</span>
            </div>
            <form id="journalForm" class="journal-form">
              <label class="journal-field"><span>기록일</span><input name="date" type="date" required /></label>
              <label class="journal-field"><span>종목코드</span><input name="symbol" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" required /></label>
              <label class="journal-field"><span>종목명</span><input name="symbol_name" maxlength="80" required /></label>
              <label class="journal-field"><span>판단</span><select name="side" required><option value="buy">매수</option><option value="sell">매도</option><option value="hold">보유</option><option value="watch">관찰</option></select></label>
              <label class="journal-field"><span>결과</span><select name="outcome" required><option value="planned">계획</option><option value="executed">실행</option><option value="skipped">건너뜀</option><option value="closed">청산</option><option value="unknown">미확인</option></select></label>
              <label class="journal-field"><span>매매기법</span><input name="strategy" maxlength="80" /></label>
              <label class="journal-field"><span>진입가</span><input name="entry_price" type="number" min="0" step="any" inputmode="decimal" /></label>
              <label class="journal-field"><span>청산가</span><input name="exit_price" type="number" min="0" step="any" inputmode="decimal" /></label>
              <label class="journal-field"><span>수량</span><input name="quantity" type="number" min="1" step="1" inputmode="numeric" /></label>
              <label class="journal-field"><span>실현손익</span><input name="pnl_amount" type="number" step="any" inputmode="decimal" /></label>
              <label class="journal-field"><span>수익률</span><input name="pnl_rate" type="number" step="any" inputmode="decimal" /></label>
              <label class="journal-field"><span>태그</span><input name="tags" maxlength="240" placeholder="수급, 돌파" /></label>
              <label class="journal-field journal-field-wide"><span>매매 근거</span><textarea name="thesis" maxlength="2000" required></textarea></label>
              <label class="journal-field journal-field-wide"><span>실행 복기</span><textarea name="review" maxlength="2000"></textarea></label>
              <label class="journal-field journal-field-wide"><span>배운 점</span><textarea name="lesson" maxlength="2000"></textarea></label>
              <label class="journal-field journal-field-wide"><span>다음 계획</span><textarea name="next_plan" maxlength="2000"></textarea></label>
              <p id="journalFormError" class="journal-form-error" role="alert"></p>
              <div class="journal-form-actions">
                <button class="huke-filter journal-action" type="button" data-journal-action="cancel-edit">취소</button>
                <button class="huke-filter journal-action journal-action-primary" type="submit" data-journal-busy>저장</button>
              </div>
            </form>
          </aside>
        </div>
        <section class="journal-day-section" aria-labelledby="journalDayHeading">
          <div class="journal-day-head">
            <div><span class="journal-section-label">선택 날짜</span><h3 id="journalDayHeading"></h3></div>
            <span id="journalDayCount" class="huke-chip">0건</span>
          </div>
          <div id="journalDayList" class="journal-day-list"></div>
        </section>
      </div>`;
    return view;
  }

  function installView() {
    const nav = document.getElementById("hukeNav");
    const terminal = document.getElementById("hukeTerminal");
    if (!nav || !terminal || nav.querySelector('[data-terminal-tab="journal"]')) return;
    const tab = document.createElement("button");
    tab.className = "huke-tab";
    tab.type = "button";
    tab.dataset.terminalTab = "journal";
    tab.dataset.terminalDraggable = "true";
    tab.textContent = "매매일지";
    const settingsTab = nav.querySelector('[data-terminal-tab="settings"]');
    nav.insertBefore(tab, settingsTab);
    const settingsView = terminal.querySelector('[data-terminal-view="settings"]');
    terminal.insertBefore(createView(), settingsView);
    tab.addEventListener("click", () => {
      if (typeof hukeSetTab === "function") hukeSetTab("journal");
      if (!state.loadedMonths.has(state.month)) loadMonth(state.month, state.selectedDate, true);
    });
    if (typeof applyTerminalTabOrder === "function") applyTerminalTabOrder();
  }

  function renderSummary() {
    const summary = state.summary || {};
    journalElement("journalSummaryEntries").textContent = `${summary.entry_count || 0}건`;
    journalElement("journalSummaryDays").textContent = `${summary.day_count || 0}일`;
    journalElement("journalSummaryWins").textContent = `${summary.win_count || 0} / ${summary.loss_count || 0}`;
    const pnl = Number(summary.pnl_amount || 0);
    const pnlNode = journalElement("journalSummaryPnl");
    pnlNode.textContent = formatMoney(pnl);
    pnlNode.style.color = pnl > 0 ? "var(--good)" : pnl < 0 ? "var(--bad)" : "var(--text)";
  }

  function renderCalendar() {
    const calendar = journalElement("journalCalendar");
    const heading = journalElement("journalMonthHeading");
    if (!calendar || !heading) return;
    heading.textContent = monthLabel(state.month);
    calendar.replaceChildren();
    const [year, monthValue] = state.month.split("-").map(Number);
    const firstWeekday = new Date(year, monthValue - 1, 1).getDay();
    const lastDay = new Date(year, monthValue, 0).getDate();
    for (let index = 0; index < 42; index += 1) {
      const day = index - firstWeekday + 1;
      if (day < 1 || day > lastDay) {
        calendar.appendChild(element("div", "journal-day-spacer"));
        continue;
      }
      const dateValue = `${state.month}-${String(day).padStart(2, "0")}`;
      const summary = state.days[dateValue] || {};
      const entryCount = Number(summary.entry_count || 0);
      const pnl = Number(summary.pnl_amount || 0);
      const button = element("button", "journal-day-button");
      button.type = "button";
      button.dataset.journalDate = dateValue;
      button.setAttribute("role", "gridcell");
      button.setAttribute("aria-selected", String(dateValue === state.selectedDate));
      button.setAttribute("aria-label", `${dateLabel(dateValue)}, 기록 ${entryCount}건${entryCount ? `, 실현손익 ${formatMoney(pnl)}` : ""}`);
      button.classList.toggle("is-selected", dateValue === state.selectedDate);
      button.classList.toggle("is-today", dateValue === localDateValue(new Date()));
      button.classList.toggle("has-profit", pnl > 0);
      button.classList.toggle("has-loss", pnl < 0);
      button.appendChild(element("span", "journal-day-number", String(day)));
      button.appendChild(element("span", "journal-day-count", entryCount ? `${entryCount}건 · ${summary.symbol_count || 0}종목` : "기록 없음"));
      const pnlNode = element("span", `journal-day-pnl${pnl > 0 ? " is-profit" : pnl < 0 ? " is-loss" : ""}`, entryCount ? formatMoney(pnl) : "");
      button.appendChild(pnlNode);
      calendar.appendChild(button);
    }
  }

  function appendDetail(container, label, value) {
    if (!value) return;
    const paragraph = element("p", "journal-entry-detail");
    const strong = element("strong", "", `${label} `);
    paragraph.append(strong, document.createTextNode(String(value)));
    container.appendChild(paragraph);
  }

  function renderDayEntries() {
    const list = journalElement("journalDayList");
    const heading = journalElement("journalDayHeading");
    const count = journalElement("journalDayCount");
    if (!list || !heading || !count) return;
    const entries = state.entries.filter(entry => entry.date === state.selectedDate);
    heading.textContent = dateLabel(state.selectedDate);
    count.textContent = `${entries.length}건`;
    list.replaceChildren();
    if (!entries.length) {
      list.appendChild(element("p", "journal-empty", "이 날짜에 기록이 없습니다."));
      return;
    }
    entries.forEach(entry => {
      const article = element("article", "journal-entry");
      article.dataset.entryId = entry.id;
      const head = element("div", "journal-entry-head");
      const titleWrap = element("div");
      titleWrap.appendChild(element("h4", "", entry.symbol_name));
      titleWrap.appendChild(element("span", "journal-entry-code", entry.symbol));
      head.appendChild(titleWrap);
      head.appendChild(element("span", "journal-entry-updated", entry.updated_at ? `수정 ${new Date(entry.updated_at).toLocaleString("ko-KR")}` : ""));
      article.appendChild(head);
      const meta = [sideLabels[entry.side] || entry.side, outcomeLabels[entry.outcome] || entry.outcome, entry.strategy].filter(Boolean).join(" · ");
      article.appendChild(element("p", "journal-entry-meta", meta));
      const pnlClass = Number(entry.pnl_amount || 0) > 0 ? " is-profit" : Number(entry.pnl_amount || 0) < 0 ? " is-loss" : "";
      const rate = formatRate(entry.pnl_rate);
      article.appendChild(element("p", `journal-entry-pnl${pnlClass}`, `${formatMoney(entry.pnl_amount)}${rate ? ` · ${rate}` : ""}`));
      article.appendChild(element("p", "journal-entry-thesis", entry.thesis));
      const details = element("div", "journal-entry-details");
      appendDetail(details, "실행 복기", entry.review);
      appendDetail(details, "배운 점", entry.lesson);
      appendDetail(details, "다음 계획", entry.next_plan);
      if (Array.isArray(entry.tags) && entry.tags.length) appendDetail(details, "태그", entry.tags.join(", "));
      article.appendChild(details);
      const actions = element("div", "journal-entry-actions");
      const edit = element("button", "huke-filter journal-action", "편집");
      edit.type = "button";
      edit.dataset.journalEdit = entry.id;
      const remove = element("button", "huke-filter journal-action journal-action-danger", "삭제");
      remove.type = "button";
      remove.dataset.journalDelete = entry.id;
      actions.append(edit, remove);
      article.appendChild(actions);
      list.appendChild(article);
    });
  }

  function renderAll() {
    renderSummary();
    renderCalendar();
    renderDayEntries();
  }

  function clearFieldErrors() {
    const form = journalElement("journalForm");
    if (!form) return;
    form.querySelectorAll("[aria-invalid]").forEach(field => {
      field.removeAttribute("aria-invalid");
      field.removeAttribute("aria-describedby");
    });
    journalElement("journalFormError").textContent = "";
  }

  function showFieldErrors(fields) {
    clearFieldErrors();
    const form = journalElement("journalForm");
    const messages = [];
    Object.entries(fields || {}).forEach(([name, message]) => {
      messages.push(message);
      const field = form?.elements.namedItem(name);
      if (field instanceof HTMLElement) {
        field.setAttribute("aria-invalid", "true");
        field.setAttribute("aria-describedby", "journalFormError");
      }
    });
    const error = journalElement("journalFormError");
    error.textContent = messages.join(" ");
    error.focus?.();
  }

  function resetForm(dateValue = state.selectedDate) {
    const form = journalElement("journalForm");
    if (!form) return;
    form.reset();
    form.elements.namedItem("date").value = dateValue;
    form.elements.namedItem("side").value = "watch";
    form.elements.namedItem("outcome").value = "planned";
    state.editingId = "";
    journalElement("journalFormHeading").textContent = "새 기록";
    journalElement("journalEditingState").textContent = "선택 날짜에 추가";
    clearFieldErrors();
  }

  function editEntry(entryId) {
    const entry = state.entries.find(item => item.id === entryId);
    const form = journalElement("journalForm");
    if (!entry || !form) return;
    state.editingId = entry.id;
    Object.entries(entry).forEach(([key, value]) => {
      const field = form.elements.namedItem(key);
      if (!field) return;
      field.value = Array.isArray(value) ? value.join(", ") : value ?? "";
    });
    journalElement("journalFormHeading").textContent = "기록 편집";
    journalElement("journalEditingState").textContent = `${entry.symbol_name} · ${entry.date}`;
    clearFieldErrors();
    form.elements.namedItem("symbol").focus();
  }

  function numberValue(form, name) {
    const raw = form.elements.namedItem(name).value.trim();
    return raw === "" ? null : Number(raw);
  }

  function formPayload(form) {
    return {
      date: form.elements.namedItem("date").value,
      symbol: form.elements.namedItem("symbol").value.trim(),
      symbol_name: form.elements.namedItem("symbol_name").value.trim(),
      side: form.elements.namedItem("side").value,
      outcome: form.elements.namedItem("outcome").value,
      strategy: form.elements.namedItem("strategy").value.trim(),
      entry_price: numberValue(form, "entry_price"),
      exit_price: numberValue(form, "exit_price"),
      quantity: numberValue(form, "quantity"),
      pnl_amount: numberValue(form, "pnl_amount"),
      pnl_rate: numberValue(form, "pnl_rate"),
      thesis: form.elements.namedItem("thesis").value.trim(),
      review: form.elements.namedItem("review").value.trim(),
      lesson: form.elements.namedItem("lesson").value.trim(),
      next_plan: form.elements.namedItem("next_plan").value.trim(),
      tags: form.elements.namedItem("tags").value.split(",").map(value => value.trim()).filter(Boolean),
    };
  }

  async function loadMonth(month, selectedDate = "", announce = false) {
    setBusy(true);
    if (announce) setStatus(`${monthLabel(month)} 기록을 불러오는 중입니다.`);
    try {
      const payload = await requestJson(`${API_PATH}?month=${encodeURIComponent(month)}`);
      state.month = payload.month;
      state.selectedDate = selectedDate && selectedDate.startsWith(`${state.month}-`) ? selectedDate : `${state.month}-01`;
      state.entries = Array.isArray(payload.entries) ? payload.entries : [];
      state.days = payload.days || {};
      state.summary = payload.summary || {};
      state.loadedMonths.add(state.month);
      renderAll();
      resetForm(state.selectedDate);
      if (announce) setStatus(`${monthLabel(state.month)} 기록을 불러왔습니다.`, "success");
    } catch (error) {
      setStatus(error.message, "error", true);
    } finally {
      setBusy(false);
    }
  }

  async function submitForm(event) {
    event.preventDefault();
    const form = event.currentTarget;
    clearFieldErrors();
    if (!form.reportValidity() || state.busy) return;
    setBusy(true);
    setStatus("매매일지를 저장하는 중입니다.");
    try {
      const payload = formPayload(form);
      const editing = Boolean(state.editingId);
      const entry = await requestJson(editing ? `${API_PATH}/${encodeURIComponent(state.editingId)}` : API_PATH, {
        method: editing ? "PUT" : "POST",
        body: JSON.stringify(payload),
      });
      await loadMonth(entry.date.slice(0, 7), entry.date, false);
      setStatus(editing ? "매매일지를 수정했습니다." : "매매일지를 저장했습니다.", "success", true);
    } catch (error) {
      showFieldErrors(error.fields || {});
      setStatus(error.message, "error", true);
    } finally {
      setBusy(false);
    }
  }

  async function deleteEntry(entryId) {
    const entry = state.entries.find(item => item.id === entryId);
    if (!entry || state.busy) return;
    if (!window.confirm(`${dateLabel(entry.date)} ${entry.symbol_name} 기록을 삭제할까요?`)) return;
    setBusy(true);
    setStatus("매매일지를 삭제하는 중입니다.");
    try {
      await requestJson(`${API_PATH}/${encodeURIComponent(entry.id)}`, {method: "DELETE"});
      await loadMonth(state.month, state.selectedDate, false);
      setStatus("매매일지를 삭제했습니다.", "success", true);
    } catch (error) {
      setStatus(error.message, "error", true);
    } finally {
      setBusy(false);
    }
  }

  function selectDate(dateValue) {
    state.selectedDate = dateValue;
    renderCalendar();
    renderDayEntries();
    resetForm(dateValue);
  }

  function bindEvents() {
    const view = document.querySelector('[data-terminal-view="journal"]');
    const form = journalElement("journalForm");
    view.addEventListener("click", event => {
      const dateButton = event.target.closest("[data-journal-date]");
      if (dateButton) selectDate(dateButton.dataset.journalDate);
      const editButton = event.target.closest("[data-journal-edit]");
      if (editButton) editEntry(editButton.dataset.journalEdit);
      const deleteButton = event.target.closest("[data-journal-delete]");
      if (deleteButton) deleteEntry(deleteButton.dataset.journalDelete);
      const action = event.target.closest("[data-journal-action]")?.dataset.journalAction;
      if (action === "previous-month" || action === "next-month") {
        const month = shiftedMonth(state.month, action === "previous-month" ? -1 : 1);
        loadMonth(month, `${month}-01`, true);
      }
      if (action === "today") {
        const today = localDateValue(new Date());
        loadMonth(today.slice(0, 7), today, true);
      }
      if (action === "new") {
        resetForm();
        form.elements.namedItem("symbol").focus();
      }
      if (action === "cancel-edit") resetForm();
    });
    form.addEventListener("submit", submitForm);
    form.elements.namedItem("date").addEventListener("change", event => {
      const dateValue = event.target.value;
      if (!dateValue) return;
      if (dateValue.slice(0, 7) !== state.month) loadMonth(dateValue.slice(0, 7), dateValue, true);
      else selectDate(dateValue);
    });
  }

  function initialize() {
    const today = localDateValue(new Date());
    state.month = today.slice(0, 7);
    state.selectedDate = today;
    installView();
    bindEvents();
    renderCalendar();
    renderDayEntries();
    resetForm(today);
  }

  initialize();
})();
