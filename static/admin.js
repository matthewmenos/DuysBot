(() => {
  "use strict";

  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const globalError = document.getElementById("global-error");
  const isOperator = document.body.dataset.adminRole === "operator";
  let userPage = 1;
  let userQuery = "";
  let selectedSupportTicket = null;
  let tradingPaused = false;
  let environmentAllowsTrading = true;

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body) headers.set("Content-Type", "application/json");
    if (options.method && options.method !== "GET") headers.set("X-CSRF-Token", csrfToken);
    const response = await fetch(path, {
      credentials: "same-origin",
      ...options,
      headers,
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) {
      window.location.assign("/admin/login");
      throw new Error("Admin sign-in is required.");
    }
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
    return data;
  }

  function showError(error) {
    globalError.textContent = error.message || "The request could not be completed.";
    globalError.hidden = false;
  }

  function clearError() {
    globalError.hidden = true;
    globalError.textContent = "";
  }

  function makeCell(text, className = "") {
    const cell = document.createElement("td");
    cell.textContent = text == null ? "—" : String(text);
    if (className) cell.className = className;
    return cell;
  }

  function makeButton(text, action, value, className = "table-action") {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = text;
    button.dataset.action = action;
    button.dataset.value = String(value);
    return button;
  }

  function makeRow(values) {
    const row = document.createElement("tr");
    values.forEach((value) => {
      if (value instanceof Node) row.append(value);
      else row.append(makeCell(value));
    });
    return row;
  }

  function setEmptyRow(target, text, colSpan) {
    target.replaceChildren();
    const row = document.createElement("tr");
    const cell = makeCell(text, "empty-state");
    cell.colSpan = colSpan;
    row.append(cell);
    target.append(row);
  }

  function money(value, currency = "USDT") {
    const amount = Number(value || 0);
    return `${amount.toFixed(2)} ${currency}`;
  }

  function pnl(value) {
    const amount = Number(value || 0);
    return `${amount >= 0 ? "+" : ""}${amount.toFixed(2)} USDT`;
  }

  function dateLabel(value) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }

  async function loadOverview() {
    const data = await api("/admin/api/overview");
    const s = data.stats;
    const cards = [
      ["Total users", s.total_users, `${s.new_users_7d} joined in 7 days`],
      ["Active subscribers", s.active_subscribers, "Lifetime and current access"],
      ["Exchange-connected", s.connected_exchanges, "Accounts with credentials"],
      ["Trading users", s.active_traders, "Auto-trading enabled"],
      ["Open trades", s.open_trades, `${s.trades_closed_today} closed today`],
      ["Realized PnL today", pnl(s.pnl_today), `${pnl(s.total_realized_pnl)} all-time`],
      ["Pending payments", s.pending_payments, "Awaiting review"],
      ["Confirmed payments", money(s.confirmed_payment_total), "Recorded USDT amount"],
    ];
    const grid = document.getElementById("overview-cards");
    grid.replaceChildren();
    cards.forEach(([label, value, foot]) => {
      const card = document.createElement("article");
      card.className = "metric-card";
      const labelNode = document.createElement("div");
      labelNode.className = "metric-label";
      labelNode.textContent = label;
      const valueNode = document.createElement("div");
      valueNode.className = "metric-value";
      valueNode.textContent = String(value);
      const footNode = document.createElement("div");
      footNode.className = "metric-foot";
      footNode.textContent = foot;
      card.append(labelNode, valueNode, footNode);
      grid.append(card);
    });

    tradingPaused = data.global_trading_paused;
    environmentAllowsTrading = data.global_trading_allowed_by_environment;
    renderTradingGate();
    renderActivity(s.daily_activity);
    const status = document.getElementById("sidebar-status");
    const dot = document.getElementById("sidebar-status-dot");
    status.textContent = !environmentAllowsTrading
      ? "Environment trading lock is on"
      : tradingPaused ? "Live entries paused" : "Live-entry gate open";
    dot.classList.toggle("is-live", environmentAllowsTrading && !tradingPaused);
  }

  function renderActivity(activity) {
    const chart = document.getElementById("activity-chart");
    chart.replaceChildren();
    const rows = activity || [];
    const max = Math.max(1, ...rows.map((entry) => Math.abs(Number(entry.pnl || 0))));
    if (!rows.length) {
      chart.textContent = "No closed trades in this period.";
      chart.className = "activity-chart empty-state";
      return;
    }
    chart.className = "activity-chart";
    rows.forEach((entry) => {
      const bar = document.createElement("div");
      bar.className = "activity-bar";
      bar.title = `${entry.day}: ${entry.trades} trades, ${pnl(entry.pnl)}`;
      const fill = document.createElement("div");
      fill.className = `activity-bar-fill${Number(entry.pnl) < 0 ? " is-negative" : ""}`;
      fill.style.height = `${Math.max(4, Math.abs(Number(entry.pnl || 0)) / max * 95)}px`;
      const label = document.createElement("span");
      label.className = "activity-bar-label";
      label.textContent = String(entry.day || "").slice(5);
      bar.append(fill, label);
      chart.append(bar);
    });
  }

  function renderTradingGate() {
    const title = document.getElementById("trading-gate-title");
    const copy = document.getElementById("trading-gate-copy");
    const button = document.getElementById("toggle-trading");
    const overview = document.getElementById("overview-trading-state");
    const state = document.createElement("span");
    state.className = `status-pill${tradingPaused || !environmentAllowsTrading ? " is-paused" : ""}`;
    state.textContent = tradingPaused || !environmentAllowsTrading ? "PAUSED" : "LIVE ENTRIES ALLOWED";
    overview.replaceChildren(state);

    title.textContent = tradingPaused ? "New live entries are paused" : "New live entries are allowed";
    if (!environmentAllowsTrading) {
      copy.textContent = "The environment-level GLOBAL_TRADING_ENABLED setting also blocks new live entries.";
    } else {
      copy.textContent = "Pausing blocks new live entries; open positions remain open.";
    }
    button.disabled = !isOperator || (!tradingPaused && !environmentAllowsTrading);
    button.textContent = tradingPaused ? "Resume live entries" : "Pause new entries";
    button.dataset.action = tradingPaused ? "resume" : "pause";
  }

  async function loadUsers() {
    const params = new URLSearchParams({page: String(userPage), limit: "25", q: userQuery});
    const data = await api(`/admin/api/users?${params}`);
    const body = document.getElementById("users-table");
    body.replaceChildren();
    if (!data.users.length) setEmptyRow(body, "No matching accounts.", 7);
    data.users.forEach((user) => {
      const access = user.granted ? "Lifetime" : user.access_active
        ? `Until ${user.sub_expiry}` : user.sub_expiry ? "Expired" : "No access";
      const open = Number(user.open_trades || 0);
      const action = makeButton("View", "user", user.user_id);
      body.append(makeRow([
        user.user_id,
        user.username ? `@${user.username}` : "—",
        access,
        user.has_exchange ? "Connected" : "—",
        user.trading_on ? "On" : "Off",
        open,
        action,
      ]));
    });
    document.getElementById("users-page-label").textContent =
      `Page ${data.page} of ${Math.max(1, data.pages)} · ${data.total} users`;
    document.getElementById("users-prev").disabled = userPage <= 1;
    document.getElementById("users-next").disabled = userPage >= data.pages;
  }

  function addDetailItem(container, label, value) {
    const item = document.createElement("div");
    item.className = "detail-item";
    const labelNode = document.createElement("span");
    labelNode.textContent = label;
    const valueNode = document.createElement("strong");
    valueNode.textContent = value == null || value === "" ? "—" : String(value);
    item.append(labelNode, valueNode);
    container.append(item);
  }

  async function loadUserDetail(userId) {
    const data = await api(`/admin/api/users/${encodeURIComponent(userId)}`);
    const user = data.user;
    document.getElementById("user-detail-title").textContent =
      `${user.username ? `@${user.username}` : "Telegram user"} · ${user.user_id}`;
    const target = document.getElementById("user-detail-content");
    target.replaceChildren();
    const grid = document.createElement("div");
    grid.className = "detail-grid";
    [
      ["Access", user.granted ? "Lifetime" : user.access_active ? `Until ${user.sub_expiry}` : user.sub_expiry ? "Expired" : "None"],
      ["Exchange", user.has_exchange ? user.exchange || "Connected" : "Not connected"],
      ["Created", dateLabel(user.created_at)],
      ["Trial used", user.trial_used ? "Yes" : "No"],
      ["Closed trades", data.trade_stats.total || 0],
      ["Wins", data.trade_stats.wins || 0],
      ["Realized PnL", pnl(data.trade_stats.total_pnl)],
      ["Referrals", data.referrals || 0],
      ["Symbol", data.settings.symbol],
      ["Trade mode", data.settings.trade_mode],
      ["Trading", data.settings.trading_on ? "On" : "Off"],
      ["Open positions", data.open_trades.length],
    ].forEach(([label, value]) => addDetailItem(grid, label, value));
    target.append(grid);

    const actions = document.createElement("div");
    actions.className = "detail-actions";
    if (isOperator) {
      const accessButton = document.createElement("button");
      accessButton.type = "button";
      accessButton.className = `button ${user.access_active ? "button-danger" : "button-primary"}`;
      accessButton.dataset.action = user.access_active ? "revoke-access" : "grant-access";
      accessButton.dataset.value = String(user.user_id);
      accessButton.textContent = user.access_active ? "Revoke access" : "Grant lifetime access";
      actions.append(accessButton);

      const tradingButton = makeButton(
        data.settings?.trading_on ? "Pause user's trading" : "Resume user's trading",
        data.settings?.trading_on ? "pause-user-trading" : "resume-user-trading",
        user.user_id,
        "button button-outline",
      );
      actions.append(tradingButton);

      const extendButton = makeButton("Extend subscription", "extend-subscription", user.user_id, "button button-outline");
      actions.append(extendButton);
      if (user.has_exchange) {
        actions.append(makeButton("Test exchange", "test-user-exchange", user.user_id, "button button-outline"));
      }
      if (data.open_trades.length) {
        actions.append(makeButton("Queue emergency close", "close-user-trades", user.user_id, "button button-danger"));
      }
    }
    target.append(actions);

    if (data.open_trades.length) {
      const heading = document.createElement("h3");
      heading.textContent = "Open positions";
      heading.style.marginTop = "22px";
      target.append(heading);
      const list = document.createElement("div");
      list.className = "data-list";
      data.open_trades.forEach((trade) => {
        const row = document.createElement("div");
        row.className = "data-row";
        const name = document.createElement("strong");
        name.textContent = `${trade.symbol} · ${trade.side || "—"}`;
        const value = document.createElement("span");
        value.textContent = `${money(trade.amount)} · ${dateLabel(trade.opened_at)}`;
        row.append(name, value);
        list.append(row);
      });
      target.append(list);
    }
    document.getElementById("user-detail-panel").hidden = false;
  }

  async function loadPayments() {
    const status = document.getElementById("payment-status").value;
    const data = await api(`/admin/api/payments?status=${encodeURIComponent(status)}`);
    const body = document.getElementById("payments-table");
    body.replaceChildren();
    if (!data.payments.length) setEmptyRow(body, "No payments in this status.", 6);
    data.payments.forEach((payment) => {
      const actionCell = document.createElement("td");
      if (payment.status === "pending" && isOperator) {
        const actions = document.createElement("div");
        actions.className = "row-actions";
        actions.append(
          makeButton("Approve", "payment-confirm", payment.tx_hash, "button button-primary"),
          makeButton("Reject", "payment-reject", payment.tx_hash, "button button-quiet"),
        );
        actionCell.append(actions);
      } else {
        actionCell.textContent = payment.status;
      }
      body.append(makeRow([
        payment.username ? `@${payment.username} · ${payment.user_id}` : payment.user_id,
        money(payment.amount_usdt),
        `${payment.months} month(s)`,
        payment.tx_hash,
        dateLabel(payment.created_at),
        actionCell,
      ]));
    });
  }

  function renderTradeTable(targetId, rows, recent) {
    const body = document.getElementById(targetId);
    body.replaceChildren();
    if (!rows.length) {
      setEmptyRow(body, "No trades to display.", recent ? 6 : 7);
      return;
    }
    rows.forEach((trade) => {
      const who = trade.username ? `@${trade.username} · ${trade.user_id}` : trade.user_id;
      if (recent) {
        body.append(makeRow([
          who,
          trade.symbol,
          trade.status,
          trade.status === "closed" ? pnl(trade.pnl) : "—",
          dateLabel(trade.opened_at),
          dateLabel(trade.closed_at),
        ]));
      } else {
        body.append(makeRow([
          who,
          trade.symbol,
          trade.side,
          trade.entry_price,
          money(trade.amount),
          trade.exchange,
          dateLabel(trade.opened_at),
        ]));
      }
    });
  }

  async function loadTrading() {
    const data = await api("/admin/api/trading");
    tradingPaused = data.global_trading_paused;
    environmentAllowsTrading = data.global_trading_allowed_by_environment;
    renderTradingGate();
    renderTradeTable("open-trades-table", data.open_trades, false);
    renderTradeTable("recent-trades-table", data.recent_trades, true);
  }

  async function loadSystem() {
    const data = await api("/admin/api/system");
    const metrics = document.getElementById("system-metrics");
    metrics.replaceChildren();
    const snapshot = data.metrics || {};
    [
      ["Process uptime", `${Math.floor(Number(snapshot.uptime_seconds || 0) / 3600)}h ${Math.floor(Number(snapshot.uptime_seconds || 0) % 3600 / 60)}m`],
      ["Recorded counters", Object.keys(snapshot.counts || {}).length],
      ["Measured operations", Object.keys(snapshot.durations || {}).length],
    ].forEach(([label, value]) => {
      const row = document.createElement("div");
      row.className = "data-row";
      const name = document.createElement("span");
      name.textContent = label;
      const result = document.createElement("strong");
      result.textContent = String(value);
      row.append(name, result);
      metrics.append(row);
    });
    Object.entries(snapshot.counts || {}).forEach(([name, value]) => {
      const row = document.createElement("div");
      row.className = "data-row";
      const label = document.createElement("span");
      label.textContent = name;
      const count = document.createElement("strong");
      count.textContent = String(value);
      row.append(label, count);
      metrics.append(row);
    });
    const backups = document.getElementById("backup-list");
    backups.replaceChildren();
    if (!data.backups.length) {
      backups.textContent = "No local backup files were found.";
      return;
    }
    data.backups.forEach((backup) => {
      const row = document.createElement("div");
      row.className = "data-row";
      const name = document.createElement("span");
      name.textContent = backup.name;
      const detail = document.createElement("strong");
      detail.textContent = `${backup.size_kb} KB · ${backup.created}`;
      row.append(name, detail);
      backups.append(row);
    });
    await loadScheduler();
  }

  function renderMetricCards(targetId, cards) {
    const grid = document.getElementById(targetId);
    grid.replaceChildren();
    cards.forEach(([label, value, foot]) => {
      const card = document.createElement("article");
      card.className = "metric-card";
      const labelNode = document.createElement("div");
      labelNode.className = "metric-label";
      labelNode.textContent = label;
      const valueNode = document.createElement("div");
      valueNode.className = "metric-value";
      valueNode.textContent = String(value);
      const footNode = document.createElement("div");
      footNode.className = "metric-foot";
      footNode.textContent = foot || "";
      card.append(labelNode, valueNode, footNode);
      grid.append(card);
    });
  }

  async function loadRevenue() {
    const days = document.getElementById("revenue-days").value;
    const data = await api(`/admin/api/revenue?days=${encodeURIComponent(days)}`);
    renderMetricCards("revenue-cards", [
      ["Confirmed revenue", money(data.revenue), `Recorded across ${data.confirmed_count} payments`],
      ["Paying users", data.paying_users, `${data.conversion_pct}% of ${data.total_users} users`],
      ["Pending payments", data.pending_payments, "Awaiting review"],
      ["Expiring soon", data.expiring_subscriptions_7d, "Within the next 7 days"],
    ]);
    const body = document.getElementById("revenue-table");
    body.replaceChildren();
    if (!data.daily.length) setEmptyRow(body, "No confirmed revenue in this period.", 3);
    data.daily.forEach((row) => body.append(makeRow([row.day, row.payments, money(row.revenue)])));
  }

  async function loadRisk() {
    const data = await api("/admin/api/risk");
    renderMetricCards("risk-cards", [
      ["Open positions", data.positions, "Current platform-wide count"],
      ["Exposed users", data.users, "Accounts with open positions"],
      ["Total tracked exposure", money(data.exposure), "Sum of recorded trade amounts"],
    ]);
    const symbols = document.getElementById("risk-symbols");
    symbols.replaceChildren();
    if (!data.by_symbol.length) setEmptyRow(symbols, "No open positions.", 4);
    data.by_symbol.forEach((row) => symbols.append(makeRow([
      row.symbol, row.positions, row.users, money(row.exposure),
    ])));
    const users = document.getElementById("risk-users");
    users.replaceChildren();
    if (!data.top_users.length) setEmptyRow(users, "No exposed accounts.", 4);
    data.top_users.forEach((row) => users.append(makeRow([
      row.username ? `@${row.username} · ${row.user_id}` : row.user_id,
      row.positions,
      money(row.exposure),
      Number(row.max_total_exposure || 0) > 0 ? money(row.max_total_exposure) : "Not set",
    ])));
  }

  async function loadExchanges() {
    const data = await api("/admin/api/exchanges");
    const body = document.getElementById("exchange-health-table");
    body.replaceChildren();
    if (!data.exchanges.length) setEmptyRow(body, "No accounts with saved exchange credentials.", 5);
    data.exchanges.forEach((entry) => {
      const status = entry.is_healthy == null ? "Not tested" : entry.is_healthy ? "Healthy" : entry.detail || "Failed";
      const action = isOperator && entry.has_exchange
        ? makeButton("Run read-only test", "test-user-exchange", entry.user_id)
        : "—";
      body.append(makeRow([
        entry.username ? `@${entry.username} · ${entry.user_id}` : entry.user_id,
        entry.exchange || "—",
        status,
        dateLabel(entry.tested_at),
        action,
      ]));
    });
  }

  async function loadSupport() {
    const params = new URLSearchParams({
      status: document.getElementById("support-status").value,
      q: document.getElementById("support-search").value.trim(),
    });
    const data = await api(`/admin/api/support?${params}`);
    const body = document.getElementById("support-table");
    body.replaceChildren();
    if (!data.tickets.length) setEmptyRow(body, "No tickets match this filter.", 6);
    data.tickets.forEach((ticket) => {
      const user = ticket.username ? `${ticket.username} · ${ticket.user_id}` : ticket.user_id;
      body.append(makeRow([
        `#${ticket.id}`,
        user,
        ticket.status,
        ticket.reply_count,
        `${ticket.notified_admins} delivered · ${ticket.pending_admin_notifications} pending`,
        makeButton("View", "support-ticket", ticket.id),
      ]));
    });
  }

  async function loadSupportTicket(ticketId) {
    const data = await api(`/admin/api/support/${encodeURIComponent(ticketId)}`);
    const ticket = data.ticket;
    selectedSupportTicket = ticket.id;
    const thread = document.getElementById("support-thread");
    thread.replaceChildren();
    const heading = document.createElement("div");
    heading.className = "panel-heading";
    const title = document.createElement("h2");
    title.textContent = `Ticket #${ticket.id}`;
    const state = document.createElement("span");
    state.className = "status-pill";
    state.textContent = ticket.status;
    heading.append(title, state);
    thread.append(heading);

    const metadata = document.createElement("p");
    metadata.className = "muted-copy";
    metadata.textContent = `${ticket.username ? `${ticket.username} · ` : ""}${ticket.user_id} · ${dateLabel(ticket.sent_at)}`;
    thread.append(metadata);
    const initial = document.createElement("p");
    initial.className = "support-message";
    initial.textContent = ticket.message;
    thread.append(initial);
    data.replies.forEach((reply) => {
      const item = document.createElement("article");
      item.className = "support-reply";
      const label = document.createElement("strong");
      label.textContent = `Admin ${reply.admin_id} · ${dateLabel(reply.sent_at)}`;
      const content = document.createElement("p");
      content.textContent = reply.message;
      item.append(label, content);
      thread.append(item);
    });

    if (isOperator) {
      const replyForm = document.createElement("form");
      replyForm.className = "support-reply-form";
      const input = document.createElement("textarea");
      input.maxLength = 3800;
      input.rows = 4;
      input.placeholder = "Write a plain-text reply…";
      input.required = true;
      const send = document.createElement("button");
      send.className = "button button-primary";
      send.type = "submit";
      send.textContent = "Queue reply";
      replyForm.append(input, send);
      replyForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!input.value.trim()) return;
        await runLoad(async () => {
          const result = await api(`/admin/api/support/${ticket.id}/reply`, {
            method: "POST",
            body: JSON.stringify({message: input.value.trim()}),
          });
          send.disabled = true;
          await pollJob(result.job_id, statusMessage);
          await Promise.all([loadSupportTicket(ticket.id), loadSupport()]);
        });
      });
      thread.append(replyForm);

      const statusRow = document.createElement("div");
      statusRow.className = "detail-actions";
      const toggle = document.createElement("button");
      toggle.className = "button button-outline";
      toggle.type = "button";
      toggle.textContent = ticket.status === "closed" ? "Reopen ticket" : "Close ticket";
      toggle.addEventListener("click", async () => {
        await runLoad(async () => {
          await api(`/admin/api/support/${ticket.id}/status`, {
            method: "POST",
            body: JSON.stringify({status: ticket.status === "closed" ? "open" : "closed"}),
          });
          await Promise.all([loadSupportTicket(ticket.id), loadSupport()]);
        });
      });
      statusRow.append(toggle);
      thread.append(statusRow);
    }
    const statusMessage = document.createElement("p");
    statusMessage.className = "form-status";
    thread.append(statusMessage);
  }

  async function loadAlerts() {
    const status = document.getElementById("alert-status").value;
    const data = await api(`/admin/api/alerts?status=${encodeURIComponent(status)}`);
    const body = document.getElementById("alerts-table");
    body.replaceChildren();
    if (!data.alerts.length) setEmptyRow(body, "No alerts in this view.", 5);
    data.alerts.forEach((alert) => {
      const detail = document.createElement("div");
      detail.textContent = `${alert.title}: ${alert.description}`;
      const action = isOperator && alert.status === "open"
        ? makeButton("Resolve", "resolve-alert", alert.id)
        : alert.status;
      body.append(makeRow([
        alert.severity.toUpperCase(),
        detail,
        alert.source,
        dateLabel(alert.updated_at),
        action,
      ]));
    });
  }

  async function loadScheduler() {
    const data = await api("/admin/api/scheduler");
    const target = document.getElementById("scheduler-health");
    target.replaceChildren();
    [
      ["Process uptime", `${Math.floor(Number(data.uptime_seconds || 0) / 3600)}h ${Math.floor(Number(data.uptime_seconds || 0) % 3600 / 60)}m`],
      ["Scheduler ticks", data.scheduler_ticks],
      ["Recorded scheduler errors", data.scheduler_errors],
    ].forEach(([label, value]) => {
      const row = document.createElement("div");
      row.className = "data-row";
      const name = document.createElement("span");
      name.textContent = label;
      const result = document.createElement("strong");
      result.textContent = String(value);
      row.append(name, result);
      target.append(row);
    });
  }

  async function loadAudit() {
    const params = new URLSearchParams();
    const userId = document.getElementById("audit-user-filter").value.trim();
    const eventType = document.getElementById("audit-event-filter").value.trim();
    if (userId) params.set("user_id", userId);
    if (eventType) params.set("event", eventType);
    const data = await api(`/admin/api/audit?${params}`);
    const body = document.getElementById("audit-table");
    body.replaceChildren();
    if (!data.entries.length) setEmptyRow(body, "No audit entries.", 4);
    data.entries.forEach((entry) => {
      body.append(makeRow([
        dateLabel(entry.created_at),
        entry.user_id,
        entry.event_type,
        JSON.stringify(entry.details || {}),
      ]));
    });
  }

  async function runLoad(task) {
    clearError();
    try {
      await task();
    } catch (error) {
      showError(error);
    }
  }

  async function pollJob(jobId, statusElement) {
    let attempts = 0;
    const poll = async () => {
      attempts += 1;
      try {
        const job = await api(`/admin/api/jobs/${encodeURIComponent(jobId)}`);
        if (job.status === "completed") {
          statusElement.textContent = `Completed: ${JSON.stringify(job.result || {})}`;
          return;
        }
        if (job.status === "failed") {
          statusElement.textContent = job.result?.message || "The operation failed. Check server logs.";
          return;
        }
        if (attempts >= 120) {
          statusElement.textContent = "Still processing. You can refresh this page later to check again.";
          return;
        }
        statusElement.textContent = `Operation ${job.status}…`;
        window.setTimeout(poll, 1500);
      } catch (error) {
        statusElement.textContent = error.message;
      }
    };
    await poll();
  }

  document.querySelectorAll(".nav-item").forEach((button) => {
    button.addEventListener("click", () => {
      const name = button.dataset.section;
      document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("is-active", item === button));
      document.querySelectorAll(".admin-section").forEach((section) => section.classList.toggle("is-visible", section.id === `section-${name}`));
      runLoad(sectionLoaders[name] || (() => Promise.resolve()));
    });
  });

  document.querySelectorAll("[data-go]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelector(`[data-section="${button.dataset.go}"]`)?.click();
    });
  });

  const sectionLoaders = {
    overview: loadOverview,
    users: loadUsers,
    payments: loadPayments,
    revenue: loadRevenue,
    trading: loadTrading,
    risk: loadRisk,
    exchanges: loadExchanges,
    support: loadSupport,
    alerts: loadAlerts,
    system: loadSystem,
    audit: loadAudit,
  };

  document.querySelectorAll("[data-refresh]").forEach((button) => {
    button.addEventListener("click", () => {
      const current = document.querySelector(".nav-item.is-active")?.dataset.section || "overview";
      runLoad(sectionLoaders[current] || loadOverview);
    });
  });

  document.getElementById("user-search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    userPage = 1;
    userQuery = document.getElementById("user-search").value.trim();
    runLoad(loadUsers);
  });
  document.getElementById("users-prev").addEventListener("click", () => {
    userPage = Math.max(1, userPage - 1);
    runLoad(loadUsers);
  });
  document.getElementById("users-next").addEventListener("click", () => {
    userPage += 1;
    runLoad(loadUsers);
  });
  document.getElementById("users-table").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action='user']");
    if (button) runLoad(() => loadUserDetail(button.dataset.value));
  });
  document.getElementById("close-user-detail").addEventListener("click", () => {
    document.getElementById("user-detail-panel").hidden = true;
  });
  document.getElementById("user-detail-content").addEventListener("click", async (event) => {
    const button = event.target.closest(
      "[data-action='grant-access'], [data-action='revoke-access'], " +
      "[data-action='pause-user-trading'], [data-action='resume-user-trading'], " +
      "[data-action='extend-subscription'], [data-action='test-user-exchange'], " +
      "[data-action='close-user-trades']",
    );
    if (!button) return;
    const userId = button.dataset.value;
    const actionName = button.dataset.action;
    if (actionName === "grant-access" || actionName === "revoke-access") {
      const grant = actionName === "grant-access";
      if (!window.confirm(grant ? "Grant this account lifetime access?" : "Revoke access and stop this user's auto-trading?")) return;
      await runLoad(async () => {
        await api(`/admin/api/users/${encodeURIComponent(userId)}/access`, {
          method: "POST",
          body: JSON.stringify({action: grant ? "grant" : "revoke"}),
        });
        await Promise.all([loadUserDetail(userId), loadUsers(), loadOverview(), loadAudit()]);
      });
      return;
    }

    await runLoad(async () => {
      if (actionName === "pause-user-trading" || actionName === "resume-user-trading") {
        const action = actionName === "pause-user-trading" ? "pause" : "resume";
        if (!window.confirm(`${action === "pause" ? "Pause" : "Resume"} auto-trading for user ${userId}?`)) return;
        await api(`/admin/api/users/${encodeURIComponent(userId)}/trading`, {
          method: "POST",
          body: JSON.stringify({action}),
        });
        await Promise.all([loadUserDetail(userId), loadUsers(), loadAudit()]);
        return;
      }

      if (actionName === "extend-subscription") {
        const rawMonths = window.prompt("Extend access by how many months? Enter 1 to 12.", "1");
        if (rawMonths === null) return;
        const months = Number(rawMonths);
        if (!Number.isInteger(months) || months < 1 || months > 12) {
          throw new Error("Enter a whole number from 1 to 12.");
        }
        await api(`/admin/api/users/${encodeURIComponent(userId)}/subscription`, {
          method: "POST",
          body: JSON.stringify({months}),
        });
        await Promise.all([loadUserDetail(userId), loadUsers(), loadAudit()]);
        return;
      }

      if (actionName === "test-user-exchange") {
        const result = await api(`/admin/api/users/${encodeURIComponent(userId)}/exchange-test`, {
          method: "POST",
          body: "{}",
        });
        const status = document.createElement("p");
        status.className = "form-status";
        document.getElementById("user-detail-content").append(status);
        await pollJob(result.job_id, status);
        await Promise.all([loadUserDetail(userId), loadExchanges(), loadAlerts(), loadAudit()]);
        return;
      }

      if (actionName === "close-user-trades") {
        if (!window.confirm(`This will pause trading and attempt to close all open positions for user ${userId}. Continue?`)) return;
        const confirmation = window.prompt(`Type CLOSE ${userId} to confirm this emergency action.`);
        if (confirmation !== `CLOSE ${userId}`) return;
        const result = await api(`/admin/api/jobs/users/${encodeURIComponent(userId)}/close`, {
          method: "POST",
          body: JSON.stringify({confirmation}),
        });
        const status = document.createElement("p");
        status.className = "form-status";
        document.getElementById("user-detail-content").append(status);
        await pollJob(result.job_id, status);
        await Promise.all([loadUserDetail(userId), loadUsers(), loadTrading(), loadAudit()]);
      }
    });
  });

  document.getElementById("exchange-health-table").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action='test-user-exchange']");
    if (!button) return;
    await runLoad(async () => {
      const result = await api(`/admin/api/users/${encodeURIComponent(button.dataset.value)}/exchange-test`, {
        method: "POST",
        body: "{}",
      });
      const status = document.createElement("p");
      status.className = "form-status";
      document.getElementById("exchange-health-table").closest(".panel").append(status);
      await pollJob(result.job_id, status);
      await Promise.all([loadExchanges(), loadAlerts(), loadAudit()]);
    });
  });

  document.getElementById("support-table").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action='support-ticket']");
    if (button) runLoad(() => loadSupportTicket(button.dataset.value));
  });
  document.getElementById("alerts-table").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action='resolve-alert']");
    if (!button || !window.confirm("Resolve this operational alert?")) return;
    await runLoad(async () => {
      await api(`/admin/api/alerts/${encodeURIComponent(button.dataset.value)}/resolve`, {
        method: "POST",
        body: "{}",
      });
      await Promise.all([loadAlerts(), loadAudit()]);
    });
  });

  document.getElementById("payment-status").addEventListener("change", () => runLoad(loadPayments));
  document.getElementById("revenue-days").addEventListener("change", () => runLoad(loadRevenue));
  document.getElementById("alert-status").addEventListener("change", () => runLoad(loadAlerts));
  document.getElementById("support-status").addEventListener("change", () => runLoad(loadSupport));
  document.getElementById("support-search-button").addEventListener("click", () => runLoad(loadSupport));
  document.getElementById("audit-search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    runLoad(loadAudit);
  });
  document.getElementById("refresh-scheduler").addEventListener("click", () => runLoad(loadScheduler));
  document.getElementById("payments-table").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action='payment-confirm'], [data-action='payment-reject']");
    if (!button) return;
    const confirm = button.dataset.action === "payment-confirm";
    if (!window.confirm(`${confirm ? "Approve" : "Reject"} this pending crypto payment?`)) return;
    await runLoad(async () => {
      await api(`/admin/api/payments/${encodeURIComponent(button.dataset.value)}/${confirm ? "confirm" : "reject"}`, {
        method: "POST",
        body: "{}",
      });
      await Promise.all([loadPayments(), loadOverview(), loadAudit()]);
    });
  });

  document.getElementById("toggle-trading").addEventListener("click", async (event) => {
    const action = event.currentTarget.dataset.action;
    const prompt = action === "pause"
      ? "Pause all new live trade entries? Existing positions will remain open."
      : "Resume new live trade entries across the platform?";
    if (!window.confirm(prompt)) return;
    await runLoad(async () => {
      await api("/admin/api/global-trading", {
        method: "POST",
        body: JSON.stringify({action}),
      });
      await Promise.all([loadOverview(), loadTrading(), loadAudit()]);
    });
  });

  const closeInput = document.getElementById("close-all-confirm");
  const closeButton = document.getElementById("close-all-button");
  closeInput.addEventListener("input", () => { closeButton.disabled = closeInput.value !== "CLOSE ALL"; });
  closeButton.addEventListener("click", async () => {
    if (closeInput.value !== "CLOSE ALL" || !window.confirm("This attempts to close all open positions platform-wide. Continue?")) return;
    const status = document.getElementById("close-all-status");
    status.textContent = "Queueing emergency action…";
    closeButton.disabled = true;
    try {
      const result = await api("/admin/api/jobs/close-all", {
        method: "POST",
        body: JSON.stringify({confirmation: closeInput.value}),
      });
      await pollJob(result.job_id, status);
      await Promise.all([loadOverview(), loadTrading(), loadAudit()]);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      closeButton.disabled = closeInput.value !== "CLOSE ALL";
    }
  });

  const broadcastMessage = document.getElementById("broadcast-message");
  const broadcastConfirm = document.getElementById("broadcast-confirm");
  const broadcastButton = document.getElementById("broadcast-button");
  function updateBroadcastButton() {
    document.getElementById("broadcast-count").textContent = `${broadcastMessage.value.length} / 4096`;
    broadcastButton.disabled = !broadcastMessage.value.trim() || !broadcastConfirm.checked;
  }
  broadcastMessage.addEventListener("input", updateBroadcastButton);
  broadcastConfirm.addEventListener("change", updateBroadcastButton);
  if (!isOperator) {
    document.getElementById("close-all-confirm").disabled = true;
    document.getElementById("close-all-button").hidden = true;
    broadcastMessage.disabled = true;
    broadcastConfirm.disabled = true;
    broadcastButton.hidden = true;
  }
  broadcastButton.addEventListener("click", async () => {
    if (!broadcastConfirm.checked || !broadcastMessage.value.trim()) return;
    if (!window.confirm("Send this plain-text announcement to active subscribers with connected exchanges?")) return;
    const status = document.getElementById("broadcast-status");
    status.textContent = "Queueing broadcast…";
    broadcastButton.disabled = true;
    try {
      const result = await api("/admin/api/jobs/broadcast", {
        method: "POST",
        body: JSON.stringify({
          message: broadcastMessage.value.trim(),
          confirmed: true,
        }),
      });
      broadcastConfirm.checked = false;
      updateBroadcastButton();
      await pollJob(result.job_id, status);
      await loadAudit();
    } catch (error) {
      status.textContent = error.message;
    }
  });

  runLoad(loadOverview);
})();
