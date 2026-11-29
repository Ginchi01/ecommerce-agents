/* 电商三 Agent 工作台前端交互 */

const state = {
  account: null,
  conversations: [],
  currentConv: null,
  agent: "cs",
};

const $ = (id) => document.getElementById(id);

const AGENT_META = {
  cs: { title: "智能客服", quick: ["我的订单有哪些", "JD20261112002 物流到哪了", "JD20261126005 我想退货", "退货运费谁承担", "售后保修政策是什么"] },
  guide: { title: "选购导购", quick: ["推荐一款 500 元以内的耳机", "无线降噪耳机 AirBuds Pro 和机械键盘 87 键对比", "显示器有哪些"] },
  analytics: { title: "数据分析", quick: ["总销售额多少", "各类目销售分布", "热销商品排行", "退货率多少", "客单价多少"] },
};

const TICKET_STATUS = { pending: "待处理", processing: "处理中", resolved: "已解决" };
const SENTIMENT_LABEL = { positive: "满意", neutral: "中性", negative: "负面" };

// ---------- 接口封装 ----------
const API_BASE = "/api/v1";

async function api(path, options = {}) {
  // 兼容旧的 /api 前缀，统一归一到版本化前缀
  const url = API_BASE + path.replace(/^\/api(\/v1)?/, "");
  const headers = { "Content-Type": "application/json" };
  const token = state.account?.token;
  if (token) headers.Authorization = `Bearer ${token}`;
  const resp = await fetch(url, { headers, ...options });
  if (resp.status === 401) {
    logout();
    throw new Error("登录已过期，请重新登录");
  }
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || "请求失败");
  }
  return resp.json();
}

function escapeHtml(str) {
  return String(str ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// ---------- 登录 ----------
async function loadAccounts() {
  const data = await api("/api/accounts");
  const wrap = $("accountCards");
  wrap.innerHTML = "";
  data.accounts.forEach((acc) => {
    const card = document.createElement("div");
    card.className = "account-card";
    card.innerHTML = `
      <div>
        <div class="acc-name">${escapeHtml(acc.display_name)}</div>
        <div class="acc-meta">${escapeHtml(acc.username)} · ${escapeHtml(acc.level)}</div>
      </div>
      <span class="tag">${acc.level === "管理员" ? "坐席" : "买家"}</span>`;
    card.addEventListener("click", () => doLogin(acc.username));
    wrap.appendChild(card);
  });
}

async function doLogin(username) {
  try {
    const account = await api("/api/login", { method: "POST", body: JSON.stringify({ username }) });
    state.account = account;
    enterMain();
  } catch (err) {
    alert(err.message);
  }
}

function enterMain() {
  $("view-login").classList.add("hidden");
  $("view-main").classList.remove("hidden");
  $("userName").textContent = state.account.display_name;
  $("userLevel").textContent = state.account.level;
  switchAgent("cs");
}

function logout() {
  state.account = null;
  state.conversations = [];
  state.currentConv = null;
  $("view-main").classList.add("hidden");
  $("view-login").classList.remove("hidden");
  loadAccounts();
}

// ---------- Agent 切换 ----------
function switchAgent(agent) {
  state.agent = agent;
  state.currentConv = null;
  document.querySelectorAll(".nav-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.agent === agent));
  renderQuickRow();
  renderSidePanel();
  loadConversations();
}

function renderQuickRow() {
  const wrap = $("quickRow");
  wrap.innerHTML = "";
  AGENT_META[state.agent].quick.forEach((q) => {
    const chip = document.createElement("button");
    chip.className = "quick-chip";
    chip.textContent = q;
    chip.addEventListener("click", () => { $("answerInput").value = q; $("answerInput").focus(); });
    wrap.appendChild(chip);
  });
}

// ---------- 会话 ----------
async function loadConversations() {
  const data = await api(`/api/conversations?account_id=${state.account.id}&agent_type=${state.agent}`);
  state.conversations = data.conversations;
  renderConvList();
  $("messageList").innerHTML = '<div class="empty">选择或新建一个会话开始咨询</div>';
  if (state.agent === "analytics") loadDashboard();
}

function renderConvList() {
  const wrap = $("convList");
  wrap.innerHTML = "";
  if (!state.conversations.length) {
    wrap.innerHTML = '<div class="empty">暂无会话记录</div>';
    return;
  }
  state.conversations.forEach((c) => {
    const item = document.createElement("div");
    item.className = "conv-item" + (state.currentConv === c.id ? " active" : "");
    item.innerHTML = `
      <div class="conv-title">${escapeHtml(c.title)}</div>
      <div class="conv-meta">${c.msg_count} 条消息 · ${escapeHtml(c.created_at)}</div>`;
    item.addEventListener("click", () => selectConversation(c.id));
    wrap.appendChild(item);
  });
}

async function selectConversation(convId) {
  state.currentConv = convId;
  renderConvList();
  await loadMessages(convId);
}

async function newConversation() {
  const data = await api("/api/conversations", {
    method: "POST",
    body: JSON.stringify({ account_id: state.account.id, agent_type: state.agent }),
  });
  state.currentConv = data.conversation_id;
  await loadConversations();
  await loadMessages(data.conversation_id);
}

// ---------- 消息 ----------
async function loadMessages(convId) {
  const data = await api(`/api/conversations/${convId}/messages`);
  const wrap = $("messageList");
  wrap.innerHTML = "";
  if (!data.messages.length) {
    wrap.innerHTML = '<div class="empty">还没有消息，输入问题开始吧</div>';
    return;
  }
  data.messages.forEach((m) => wrap.appendChild(renderMessage(m, null)));
  wrap.scrollTop = wrap.scrollHeight;
}

function renderMessage(m, livePayload) {
  const row = document.createElement("div");
  row.className = "msg " + (m.role === "user" ? "user" : "assistant");

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = m.role === "user" ? "我" : "AI";

  const wrap = document.createElement("div");
  wrap.className = "bubble-wrap";

  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = m.content;
  wrap.appendChild(bubble);

  // 标签：意图 / 情绪
  const tags = [];
  if (livePayload?.intent_label) tags.push(`<span class="tag outline">${escapeHtml(livePayload.intent_label)}</span>`);
  if (m.sentiment && m.role === "assistant") {
    const cls = m.sentiment === "negative" ? "red" : m.sentiment === "positive" ? "green" : "outline";
    tags.push(`<span class="tag ${cls}">${SENTIMENT_LABEL[m.sentiment] || m.sentiment}</span>`);
  }
  if (tags.length) {
    const tagBar = document.createElement("div");
    tagBar.className = "msg-tags";
    tagBar.innerHTML = tags.join("");
    wrap.appendChild(tagBar);
  }

  // 来源（政策 RAG）
  const sources = livePayload?.sources || (Array.isArray(m.sources) ? m.sources : []);
  if (sources?.length) {
    const src = document.createElement("div");
    src.className = "sources";
    src.innerHTML = sources.map((s) =>
      `<span class="source-chip">📄 ${escapeHtml(s.title || s)}</span>`).join("");
    wrap.appendChild(src);
  }

  // 工具调用
  const tools = livePayload?.tool_calls || (Array.isArray(m.tool_calls) ? m.tool_calls : []);
  if (tools?.length) {
    const tc = document.createElement("div");
    tc.className = "tool-call";
    tc.innerHTML = tools.map((t) =>
      `<div><span class="tool-name">🔧 ${escapeHtml(t.label || t.tool)}</span>：${escapeHtml(t.result || "")}</div>`).join("");
    wrap.appendChild(tc);
  }

  // 富卡片（仅当轮响应携带结构化数据）
  if (livePayload) appendLiveCards(wrap, livePayload);

  // 反馈（仅助手消息）
  if (m.role === "assistant" && m.id) {
    const fb = document.createElement("div");
    fb.className = "feedback";
    const up = document.createElement("button");
    up.className = "fb-btn" + (m.feedback === "up" ? " on" : "");
    up.textContent = "👍";
    const down = document.createElement("button");
    down.className = "fb-btn" + (m.feedback === "down" ? " on" : "");
    down.textContent = "👎";
    up.addEventListener("click", () => sendFeedback(m.id, "up", up, down));
    down.addEventListener("click", () => sendFeedback(m.id, "down", up, down));
    fb.append(up, down);
    wrap.appendChild(fb);
  }

  row.append(avatar, wrap);
  return row;
}

function appendLiveCards(wrap, p) {
  // 客服：升级横幅 / 工单
  if (p.escalated) {
    const banner = document.createElement("div");
    banner.className = "escalate";
    banner.textContent = "⚠️ 已为你转接人工客服，工单已生成并优先跟进。";
    wrap.appendChild(banner);
  }
  if (p.ticket) {
    wrap.appendChild(renderTicketCard(p.ticket));
  }
  // 客服：订单列表 / 单订单 / 物流
  if (p.orders?.length) wrap.appendChild(renderOrderList(p.orders));
  if (p.order && !p.orders) wrap.appendChild(renderOrderCard(p.order));
  if (p.logistics?.length && p.order) wrap.appendChild(renderLogistics(p.order, p.logistics));
  // 客服/导购：商品
  if (p.products?.length) wrap.appendChild(renderProductGrid(p.products));
  // 导购：预算内无货时的同类目最接近款
  if (!p.products?.length && p.nearest) wrap.appendChild(renderNearest(p.nearest));
  // 导购：对比表
  if (p.compare?.table) wrap.appendChild(renderCompare(p.compare));
  // 分析：SQL + 表格
  if (p.sql) wrap.appendChild(renderSql(p.sql, p.label));
  if (p.rows?.length) wrap.appendChild(renderDataTable(p.columns, p.rows));
}

async function sendFeedback(messageId, feedback, upBtn, downBtn) {
  await api(`/api/messages/${messageId}/feedback`, { method: "POST", body: JSON.stringify({ feedback }) });
  upBtn.classList.toggle("on", feedback === "up");
  downBtn.classList.toggle("on", feedback === "down");
}

// ---------- 卡片渲染 ----------
function renderOrderCard(o) {
  const card = document.createElement("div");
  card.className = "order-card";
  card.innerHTML = `
    <div class="oc-head">
      <div>
        <div class="oc-name">${escapeHtml(o.product_name)}</div>
        <div class="oc-no">${escapeHtml(o.order_no)}</div>
      </div>
      <span class="tag ${statusTag(o.status)}">${escapeHtml(o.status)}</span>
    </div>
    <div class="oc-row"><span class="k">金额</span><span>¥${escapeHtml(o.amount)} ×${o.quantity}</span></div>
    <div class="oc-row"><span class="k">下单日期</span><span>${escapeHtml(o.order_date)}</span></div>
    <div class="oc-row"><span class="k">收货地</span><span>${escapeHtml(o.city)}</span></div>`;
  return card;
}

function statusTag(status) {
  if (status === "已完成") return "green";
  if (status === "退货中" || status === "已取消") return "red";
  if (status === "配送中") return "amber";
  return "outline";
}

function renderOrderList(orders) {
  const box = document.createElement("div");
  box.className = "order-list";
  orders.forEach((o) => box.appendChild(renderOrderCard(o)));
  return box;
}

function renderLogistics(order, logistics) {
  const box = document.createElement("div");
  box.className = "logi-box";
  const nodes = logistics.map((n, i) => {
    const old = i < logistics.length - 1;
    return `<div class="logi-node ${old ? "old" : ""}">
      <div class="logi-dot"></div>
      <div><div class="logi-time">${escapeHtml(n.time)}</div>
      <div class="logi-node-text">${escapeHtml(n.node)}</div></div>
    </div>`;
  }).join("");
  box.innerHTML = `<div class="logi-title">🚚 物流轨迹 · ${escapeHtml(order.order_no)}</div><div class="logi-track">${nodes}</div>`;
  return box;
}

function renderProductGrid(products) {
  const grid = document.createElement("div");
  grid.className = "product-grid";
  products.forEach((p) => {
    const card = document.createElement("div");
    card.className = "product-card";
    const tags = (p.tags || []).map((t) => `<span class="p-tag">${escapeHtml(t)}</span>`).join("");
    const score = p.recommend_score ? `<div class="p-score">推荐分 ${p.recommend_score}</div>` : "";
    card.innerHTML = `
      <div class="p-name">${escapeHtml(p.name)}</div>
      <div class="p-price">¥${escapeHtml(p.price)}</div>
      <div class="p-meta">评分 ${p.rating} · 销量 ${p.sales} · 库存 ${p.stock}</div>
      <div class="p-tags">${tags}</div>${score}`;
    grid.appendChild(card);
  });
  return grid;
}

function renderNearest(n) {
  const grid = document.createElement("div");
  grid.className = "product-grid";
  const card = document.createElement("div");
  card.className = "product-card";
  const tags = (n.tags || []).map((t) => `<span class="p-tag">${escapeHtml(t)}</span>`).join("");
  card.innerHTML = `
    <div class="p-name">${escapeHtml(n.name)}</div>
    <div class="p-price">¥${escapeHtml(n.price)}</div>
    <div class="p-meta">评分 ${n.rating} · 销量 ${n.sales} · 库存 ${n.stock}</div>
    <div class="p-tags">${tags}</div>`;
  grid.appendChild(card);
  return grid;
}

function renderCompare(compare) {
  const box = document.createElement("div");
  box.className = "compare-table";
  const heads = compare.products.map((p) => `<th>${escapeHtml(p.name)}</th>`).join("");
  const rows = compare.table.map((r) =>
    `<tr><th>${escapeHtml(r.key)}</th>${r.values.map((v) => `<td>${escapeHtml(v)}</td>`).join("")}</tr>`).join("");
  box.innerHTML = `<table><thead><tr><th>参数</th>${heads}</tr></thead><tbody>${rows}</tbody></table>`;
  return box;
}

function renderSql(sql, label) {
  const box = document.createElement("div");
  box.className = "sql-block";
  box.innerHTML = `<span class="sql-label">SQL · ${escapeHtml(label || "受控查询模板")}</span>${escapeHtml(sql)}`;
  return box;
}

function renderDataTable(columns, rows) {
  const box = document.createElement("div");
  box.className = "data-table";
  const cols = columns.length ? columns : Object.keys(rows[0] || {});
  const head = `<tr>${cols.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr>`;
  const body = rows.map((r) =>
    `<tr>${cols.map((c) => `<td>${escapeHtml(r[c])}</td>`).join("")}</tr>`).join("");
  box.innerHTML = `<table><thead>${head}</thead><tbody>${body}</tbody></table>`;
  return box;
}

function renderTicketCard(t) {
  const card = document.createElement("div");
  card.className = "ticket-card";
  card.innerHTML = `
    <div class="t-summary">🎫 售后工单 #${t.ticket_id}（${TICKET_STATUS[t.status] || t.status}）</div>
    <div class="t-meta">
      <span class="tag ${t.priority === "high" ? "red" : "amber"}">${t.priority === "high" ? "高优先级" : "普通"}</span>
    </div>
    <div class="t-summary">${escapeHtml(t.summary)}</div>`;
  return card;
}

// ---------- 侧面板：工单 / 分析历史 ----------
async function renderSidePanel() {
  const wrap = $("sidePanel");
  wrap.innerHTML = "";
  if (state.agent === "cs") {
    wrap.innerHTML = "<h3>售后工单台账</h3>";
    try {
      const data = await api("/api/tickets");
      if (!data.tickets.length) {
        wrap.innerHTML += '<div class="empty">暂无工单</div>';
        return;
      }
      data.tickets.forEach((t) => wrap.appendChild(buildTicketPanelCard(t)));
    } catch (e) { /* 忽略 */ }
  } else if (state.agent === "analytics") {
    wrap.innerHTML = "<h3>最近分析查询</h3>";
    try {
      const data = await api(`/api/analytics/history?user_id=${state.account.id}`);
      if (!data.history.length) {
        wrap.innerHTML += '<div class="empty">暂无查询历史</div>';
        return;
      }
      data.history.forEach((h) => {
        const card = document.createElement("div");
        card.className = "hist-card";
        card.innerHTML = `<div class="h-q">${escapeHtml(h.question)}</div>
          <div class="h-meta">${escapeHtml(h.summary || "")} · ${escapeHtml(h.created_at)}</div>`;
        wrap.appendChild(card);
      });
    } catch (e) { /* 忽略 */ }
  } else {
    wrap.innerHTML = "<h3>导购说明</h3>";
    wrap.innerHTML += '<div class="empty">支持关键词检索、两款参数对比，以及按预算/评分/销量综合推荐。</div>';
  }
}

function buildTicketPanelCard(t) {
  const card = document.createElement("div");
  card.className = "ticket-card";
  const sel = document.createElement("select");
  Object.entries(TICKET_STATUS).forEach(([k, v]) => {
    const opt = document.createElement("option");
    opt.value = k; opt.textContent = v;
    opt.selected = t.status === k;
    sel.appendChild(opt);
  });
  sel.addEventListener("change", async () => {
    await api(`/api/tickets/${t.id}?status=${sel.value}`, { method: "PUT" });
    renderSidePanel();
  });
  card.innerHTML = `
    <div class="t-summary">🎫 工单 #${t.id} · <span class="tag ${t.priority === "high" ? "red" : "amber"}">${t.priority === "high" ? "高" : "普通"}</span></div>
    <div class="t-summary">${escapeHtml(t.summary)}</div>
    <div class="t-meta"></div>`;
  card.querySelector(".t-meta").appendChild(sel);
  return card;
}

// ---------- 分析看板 ----------
async function loadDashboard() {
  const box = $("dashBoard");
  try {
    const d = await api("/api/analytics/dashboard");
    box.classList.remove("hidden");
    box.innerHTML = `
      <div class="stat-card"><div class="stat-num">¥${d.total_sales}</div><div class="stat-label">总销售额</div></div>
      <div class="stat-card"><div class="stat-num">${d.order_count}</div><div class="stat-label">订单总量</div></div>
      <div class="stat-card"><div class="stat-num">¥${d.avg_order}</div><div class="stat-label">客单价</div></div>
      <div class="stat-card"><div class="stat-num">${d.refund_rate}%</div><div class="stat-label">退款/取消占比</div></div>`;
  } catch (e) {
    box.classList.add("hidden");
  }
}

// ---------- 发送 ----------
async function sendMessage() {
  const input = $("answerInput");
  const content = input.value.trim();
  if (!content) return;
  if (!state.currentConv) {
    await newConversation();
  }
  // 用户消息先上屏
  const userMsg = { role: "user", content, sentiment: "neutral" };
  $("messageList").appendChild(renderMessage(userMsg, null));
  input.value = "";

  try {
    const res = await api("/api/messages", {
      method: "POST",
      body: JSON.stringify({ conversation_id: state.currentConv, content }),
    });
    const assistantMsg = {
      id: res.message_id, role: "assistant", content: res.reply,
      sentiment: res.sentiment?.polarity || "neutral",
      intent: res.intent, feedback: null,
    };
    $("messageList").appendChild(renderMessage(assistantMsg, res));
    $("messageList").scrollTop = $("messageList").scrollHeight;
    // 刷新会话标题与侧面板
    loadConversationsKeepCurrent();
    if (state.agent === "cs") renderSidePanel();
    if (state.agent === "analytics") renderSidePanel();
  } catch (err) {
    const errMsg = { role: "assistant", content: "请求失败：" + err.message, sentiment: "neutral" };
    $("messageList").appendChild(renderMessage(errMsg, null));
  }
}

async function loadConversationsKeepCurrent() {
  const current = state.currentConv;
  const data = await api(`/api/conversations?account_id=${state.account.id}&agent_type=${state.agent}`);
  state.conversations = data.conversations;
  state.currentConv = current;
  renderConvList();
}

// ---------- 事件绑定 ----------
$("btnSend").addEventListener("click", sendMessage);
$("btnNewConv").addEventListener("click", newConversation);
$("btnLogout").addEventListener("click", logout);
document.querySelectorAll(".nav-btn").forEach((b) =>
  b.addEventListener("click", () => switchAgent(b.dataset.agent)));
$("answerInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) sendMessage();
});

loadAccounts();
