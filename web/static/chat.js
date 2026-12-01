"use strict";
const stream = document.querySelector("#stream");
const draftBox = document.querySelector("#draft");
const notice = document.querySelector("#notice");
const form = document.querySelector("#message-form");
const textBox = document.querySelector("#message");
const jumpButton = document.querySelector("#jump-to-message");
const fieldNames = {degree:"学历",major:"专业",graduate_class:"毕业届别",certificates:"证书及成绩",experience_years:"工作年限",experiences:"经历",direction:"求职方向",required_cities:"只看城市",preferred_cities:"优先城市",student_status:"是否在读",days_per_week:"每周可到岗天数",office_proficiency:"是否熟练使用 Office",self_assessments:"本人确认的条件"};
const errors = {format:"仅支持 PDF，可换文件或直接粘贴文字。",no_text:"未提取到文字，请上传文字版 PDF，或粘贴文字。",damaged_pdf:"PDF 损坏或有密码，请换文件或粘贴文字。",model_unavailable:"解析服务暂时不可用，可稍后重试。"};
const counts = new Set(["graduate_class","experience_years","days_per_week"]);
const arrays = new Set(["experiences","required_cities","preferred_cities"]);
const maps = new Set(["certificates","self_assessments"]);
const flags = new Set(["student_status","office_proficiency"]);
let cid = null, busy = false, retry = null;

// 创建仅含纯文本的页面元素，保留岗位与学生输入的原文。
function node(tag, text, css) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = text;
  if (css) element.className = css;
  return element;
}

// 读取 API 并将登录过期和后端错误转成可恢复的界面状态。
async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (response.status === 401) { location.assign("/login"); throw new Error("请重新登录"); }
  if (response.status === 204) return null;
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.text || errors[data.detail] || (typeof data.detail === "string" ? data.detail : "请求失败，请重试。"));
    error.status = response.status;
    throw error;
  }
  return data;
}

// 生成统一的 JSON 请求选项。
function body(method, payload) {
  return {method, headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)};
}

// 将结构化的资料转成学生可读的中文文本。
function valueText(value) {
  if (Array.isArray(value)) return value.join("、");
  if (value && typeof value === "object") return Object.entries(value).map(formatEntry).join("、");
  if (typeof value === "boolean") return value ? "是" : "否";
  return String(value ?? "");
}

// 将证书名称与分数等映射项排成单行。
function formatEntry([key, value]) { return key + " · " + valueText(value); }

// 仅为可核对的 HTTP 或 HTTPS 地址创建新窗口链接。
function sourceLink(label, value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (!["http:", "https:"].includes(url.protocol)) return null;
    const link = node("a", label);
    link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer";
    return link;
  } catch { return null; }
}

// 展示一个岗位的报名条件、职责双向引文和可用的外部链接。
function showCard(card) {
  const article = node("article", null, "job-card");
  article.dataset.jobId = card.job_id;
  article.append(node("h3", card.title), node("p", [card.company, valueText(card.locations)].filter(Boolean).join(" · ")));
  article.append(node("p", "可报名 · " + (card.deadline_label || "期限待核实")));
  if (card.status_checked_at) {
    const checked = new Date(card.status_checked_at);
    const time = node("time", "最近核实 · " + checked.toLocaleString("zh-CN", {timeZone: "Asia/Shanghai", hour12: false}) + "（北京时间）", "hint");
    time.dateTime = card.status_checked_at;
    article.append(time);
  }
  const qualifies = node("details"); qualifies.open = true;
  qualifies.append(node("summary", "报名资格依据"));
  for (const item of card.eligibility_evidence || []) {
    const quote = node("blockquote", item.quote);
    const ref = sourceLink(" 来源", item.url || item.source_url);
    if (ref) quote.append(ref);
    qualifies.append(quote);
  }
  article.append(qualifies, node("p", card.match_label));
  for (const item of card.matches || []) {
    const detail = node("details"); detail.open = true;
    detail.append(node("summary", {direct:"直接支持",partial:"部分支持",insufficient:"证据不足"}[item.grade] || "职责依据"));
    if (item.duty_quote) detail.append(node("blockquote", "岗位原文 · " + item.duty_quote));
    if (item.experience_quote) detail.append(node("blockquote", "你的经历 · " + item.experience_quote));
    if (item.gap) detail.append(node("p", item.gap, "hint"));
    article.append(detail);
  }
  const links = node("div", null, "links");
  for (const link of [sourceLink("查看公告", card.source_url),sourceLink("去报名", card.apply_url)]) if (link) links.append(link);
  article.append(links); stream.append(article);
}

// 忽略内部工具消息并按原展示顺序渲染可见答复、卡片和引文。
function showMessage(message) {
  if (message.role === "tool") return;
  const data = message.content || {};
  stream.append(node("p", data.text || "", "message " + (message.role === "user" ? "from-user" : "from-assistant")));
  for (const card of data.cards || []) showCard(card);
  for (const item of data.citations || []) {
    const cite = node("blockquote", item.quote || item.text);
    const link = sourceLink(" 查看出处", item.url || item.source_url);
    if (link) cite.append(link);
    stream.append(cite);
  }
}

// 从服务器恢复资料和完整的对话记录。
async function refreshChat() {
  const data = await api("/api/chats/" + cid);
  document.querySelector("#chat-title").textContent = data.title === "新会话" ? "岗位推荐" : data.title;
  stream.replaceChildren();
  if (!data.messages.length) stream.append(node("p", "说说你是哪一届、学什么专业、想找哪类岗位，也可以上传文字版 PDF 简历。", "empty"));
  for (const msg of data.messages) showMessage(msg);
  jumpButton.hidden = !stream.querySelector(".job-card");
  const fields = document.querySelector("#profile-fields"); fields.replaceChildren();
  if (!Object.keys(data.profile).length) fields.append(node("dd", "还没有已确认的资料", "hint"));
  for (const [key,val] of Object.entries(data.profile)) fields.append(node("dt", fieldNames[key] || key), node("dd", valueText(val)));
}

// 导航至指定会话，并让浏览器重载后仍能恢复同一会话。
function chooseChat(id) { location.assign("/chat?id=" + encodeURIComponent(id)); }

// 展示本账号的会话列表，并提供切换入口。
async function loadList() {
  const chats = await api("/api/chats");
  const list = document.querySelector("#chat-list"); list.replaceChildren();
  for (const chat of chats) {
    const entry = node("button", chat.title, "history-link");
    entry.setAttribute("aria-current", String(chat.id === cid));
    // 点击历史条目时恢复它对应的会话。
    entry.addEventListener("click", () => chooseChat(chat.id));
    list.append(entry);
  }
  return chats;
}

// 创建新会话并打开它。
async function createChat() {
  try { const made = await api("/api/chats", {method:"POST"}); chooseChat(made.id); }
  catch (error) { notice.textContent = error.message; }
}

// 禁止重复发送或切换上传文件，确保每轮只有一个在途请求。
function lock(value) {
  busy = value; form.querySelector("button").disabled = value;
  document.querySelector("#resume").disabled = value;
}

// 在纯 HTTP 环境中也使用加密随机值生成同格式的 UUID v4。
function newRequestId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

// 从岗位列表中的任意位置返回输入区并开始追问。
function focusComposer() {
  form.scrollIntoView({block: "center"});
  textBox.focus({preventScroll: true});
}

// 发送新消息或用同一请求号重试失败的推荐。
async function send(event) {
  event.preventDefault();
  if (busy || !cid || !textBox.value.trim()) return;
  const text = textBox.value;
  lock(true); notice.textContent = "正在核对岗位与公告…";
  try {
    if (!retry || retry.text !== text) retry = {text, request_id: newRequestId()};
    await api("/api/chats/" + cid + "/messages", body("POST", retry));
    retry = null; textBox.value = ""; notice.textContent = "";
    await refreshChat(); await loadList();
  } catch (error) {
    if (error.status === 409) {
      retry = null;
      notice.textContent = error.message;
    } else {
      notice.textContent = error.message + " 重新发送可重试。";
    }
  }
  finally { lock(false); }
}

// 按资料类型编码可编辑的草稿值。
function editValue(key, value) {
  if (arrays.has(key)) return (value || []).join("\n");
  if (maps.has(key)) return JSON.stringify(value || {}, null, 2);
  return value === undefined ? "" : String(value);
}

// 根据字段语义转换确认表单保留的值。
function readField(key, raw) {
  if (counts.has(key)) { const n = Number(raw); if (!Number.isFinite(n)) throw new Error("请输入数字"); return n; }
  if (arrays.has(key)) return raw.split("\n").map(trimLine).filter(Boolean);
  if (maps.has(key)) return JSON.parse(raw);
  if (flags.has(key)) return raw === "true";
  return raw;
}

// 去除分行资料边缘的空白。
function trimLine(line) { return line.trim(); }

// 允许核对及更正草稿，只有确认后才写入会话资料。
function renderDraft(data) {
  draftBox.replaceChildren(node("h2", "核对简历资料"), node("p", data.filename));
  const controls = new Map();
  for (const [key,label] of Object.entries(fieldNames)) {
    if (!(key in data.fields) && !["degree","major","graduate_class","experiences"].includes(key)) continue;
    const field = node("label", label);
    const input = node(flags.has(key) ? "select" : (arrays.has(key) || maps.has(key) ? "textarea" : "input"));
    if (flags.has(key)) {
      for (const [v,t] of [["","未填写"],["true","是"],["false","否"]]) { const option = node("option",t); option.value=v; input.append(option); }
    }
    input.value = editValue(key, data.fields[key]); field.append(input); draftBox.append(field);
    if (data.extracts[key]) draftBox.append(node("p", "原文 · " + data.extracts[key], "hint"));
    controls.set(key, input);
  }
  const confirm = node("button", "确认资料", "primary");
  // 保存核对后的本会话草稿，失败时允许直接更正并再次确认。
  confirm.addEventListener("click", async () => {
    const fields = {}; confirm.disabled = true;
    try {
      for (const [key,input] of controls) if (input.value.trim()) fields[key] = readField(key, input.value);
      await api("/api/chats/" + cid + "/resumes/" + data.draft_id + "/confirm", body("POST", {fields}));
      draftBox.hidden = true; notice.textContent = "资料已确认，可以开始推荐。"; await refreshChat();
    } catch (error) { notice.textContent = error.message; }
    finally { confirm.disabled = false; }
  });
  draftBox.append(confirm); draftBox.hidden = false;
}

// 提交真实文件并保留可切换到文字输入的恢复路径。
async function upload(event) {
  const file = event.target.files[0]; if (!file || !cid || busy) return;
  notice.textContent = "正在解析 " + file.name; draftBox.hidden = true; lock(true);
  const data = new FormData(); data.append("file", file);
  try { renderDraft(await api("/api/chats/" + cid + "/resumes", {method:"POST", body:data})); notice.textContent = ""; }
  catch (error) { notice.textContent = file.name + " · " + error.message; }
  finally { event.target.value = ""; lock(false); }
}

// 注销当前会话令牌并返回公开登录入口。
async function logout() {
  try { await api("/api/auth/logout", {method:"POST"}); location.assign("/login"); }
  catch (error) { notice.textContent = error.message; }
}

// 首次打开时恢复历史、指定会话，或为新账号自动建立第一场对话。
async function start() {
  try {
    const isHistory = document.querySelector(".workspace").dataset.history === "true";
    cid = new URLSearchParams(location.search).get("id");
    const chats = await loadList();
    if (isHistory) {
      document.querySelector("#chat-title").textContent = "历史会话";
      form.hidden = true; stream.append(node("p", chats.length ? "选择一条会话，可继续核对岗位或更正资料。" : "还没有历史会话。", "empty")); return;
    }
    if (!cid) {
      cid = chats[0]?.id || (await api("/api/chats", {method:"POST"})).id;
      history.replaceState(null, "", "/chat?id=" + cid);
      await loadList();
    }
    await refreshChat();
  } catch (error) { notice.textContent = error.message; }
}
form.addEventListener("submit", send);
jumpButton.addEventListener("click", focusComposer);
document.querySelector("#resume").addEventListener("change", upload);
document.querySelector("#new-chat").addEventListener("click", createChat);
document.querySelector("#logout").addEventListener("click", logout);
start();
