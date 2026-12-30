import { $, el, icon, open, confirmAction } from "./ui.js";
import { same } from "./reviews.js";
import * as study from "./study.js";

const serviceNames = { tasks:"Tasks", calendar:"Calendar", gmail:"Gmail", drive:"Drive",
  docs:"Docs", sheets:"Sheets", slides:"Slides", chat:"Chat", people:"People" };
const levels = {read:"Read only", edit:"Read and edit", draft:"Read and draft", directory:"Read + directory"};
let setup, selected, services, socket, approval, user, draft, tools, resetting, cell;
let mode = "mock", ready = false, busy = false, checking = false, ended = false;
let expired = false, expiration, disconnected = false, changingProvider = false;
const verified = new Set();
const catalogs = new Map();
const toolRows = new Map();

const isSample = () => same(selected, setup?.sample);
const nameOf = model => same(model, setup.sample) ? "Scripted sample" : model.provider + " / " + model.id;
const choices = () => mode === "live" ? setup.models : [setup.sample, ...setup.models];
const send = (type, data = {}) => socket.send(JSON.stringify({type, ...data}));
function notice(text) {
  $("notice").textContent = text ?? "";
  $("notice").hidden = !text;
}
function focusEnd() { $("stream").scrollTop = $("stream").scrollHeight; }
function resize() {
  const area = $("prompt");
  area.style.height = "auto";
  area.style.height = area.scrollHeight + "px";
  $("send").disabled = !ready || checking || changingProvider || (!busy && (!area.value.trim() || !selected || ended || (mode === "live" && expired)));
}
function paint() {
  const live = mode === "live";
  document.body.classList.toggle("live", live);
  $("workspaceLabel").textContent = live ? "Live · " + (expired ? "Expired" : verified.size ? "Google" : "Unverified") : "Mock workspace";
  $("main").classList.toggle("empty", !user);
  $("welcome").hidden = !!user;
  $("stream").hidden = !user;
  $("examples").hidden = !!user || live;
  $("setupLink").hidden = !setup || (!isSample() && !!selected && !setup.routerSession);
  $("setupLink").textContent = setup?.routerSession ? "Manage OpenRouter" : "Use OpenRouter";
  $("modelLabel").textContent = selected ? nameOf(selected) : "Choose a model";
  $("model").title = $("modelLabel").textContent;
  $("modeHint").textContent = disconnected ? "Disconnected from the local app." :
    !setup ? "Starting Pi…" : !ready ? "Check the Pi setup." :
    live ? "Live Google data · Review every call. Approved results go to your model." :
    isSample() ? "Local script with fictional data." : "Mock data · Your messages and tool results go to your model.";
  $("useMock").textContent = live ? "Use mock" : "In use";
  $("useMock").disabled = !live || checking;
  $("useLive").textContent = live ? "In use" : "Use live workspace";
  $("useLive").disabled = live || checking || expired;
  $("working").hidden = !busy;
  for (const id of ["model","new","workspace","history","leaveCell","setupLink"])
    $(id).disabled = busy || checking || !!resetting || changingProvider || ((!setup || socket?.readyState !== WebSocket.OPEN) && id !== "history");
  $("prompt").disabled = !ready || ended || !!resetting || checking || changingProvider;
  $("prompt").placeholder = ended ? "Start a new chat to continue" :
    isSample() ? "Ask about your tasks or calendar…" : "Ask about your Workspace…";
  $("send").title = busy ? "Stop" : "Send";
  $("send").setAttribute("aria-label", $("send").title);
  icon(busy ? "stop" : "up", $("send").firstElementChild);
  $("leaveCell").hidden = !!user;
  resize();
}

function clearChat(next = {}) {
  user = draft = tools = null;
  ended = busy = false;
  cell = next.cell ?? null;
  mode = next.mode || mode;
  if ("model" in next) selected = next.model;
  study.reset(cell);
  $("chat").replaceChildren();
  toolRows.clear();
  $("prompt").value = "";
  notice("");
  paint();
  $("prompt").focus();
}
async function fresh(next = {}) {
  if (resetting || busy || checking) return;
  if (user && !await confirmAction("Start a new chat?",
    "This clears the conversation and resets mock data. Ratings stay in this tab. Live changes stay in Google.", "New chat")) return;
  for (const id of ["models", "connections", "review"]) $(id).close();
  if (user && ready) {
    resetting = next;
    paint();
    send("reset");
  } else clearChat(next);
}
$("new").onclick = $("leaveCell").onclick = () => fresh();
$("history").onclick = () => study.openStudy(setup ? choices() : [], (model, plan) => fresh({model, cell:plan}));
$("model").onclick = () => openPicker(false);
$("setupLink").onclick = () => openPicker(true);
function openPicker(help) {
  $("providerHelp").open = false;
  $("routerFeedback").textContent = "";
  $("routerSetup").open = help && !setup.routerSession;
  $("search").value = "";
  drawPicker();
  open($("models"));
  if ($("routerSetup").open) $("routerKey").focus();
}
function clearKeyInput() {
  $("routerKey").value = "";
  $("useKey").disabled = true;
}
$("models").addEventListener("close", clearKeyInput);
$("routerSetup").ontoggle = () => { if (!$("routerSetup").open) clearKeyInput(); };
$("routerKey").oninput = () => { $("useKey").disabled = !$("routerKey").value.trim() || changingProvider; };
$("routerKey").onkeydown = event => {
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    $("useKey").click();
  }
};
async function changeProvider(forget) {
  if (!ready || changingProvider || busy || checking || resetting || $("refresh").disabled) return;
  if (user && !await confirmAction("Start a new chat?",
    "Changing provider access clears this conversation and resets mock data. Ratings stay in this tab. Live changes stay in Google.",
    forget ? "Forget key" : "Use in this tab")) return;
  if (!ready) return clearKeyInput();
  changingProvider = true;
  $("refresh").disabled = $("forgetKey").disabled = $("routerKey").disabled = true;
  $("routerFeedback").classList.remove("error");
  $("routerFeedback").textContent = "Loading Pi models…";
  $("modelList").replaceChildren();
  paint();
  if (forget) send("forgetOpenRouter");
  else send("useOpenRouter", {key:$("routerKey").value});
  clearKeyInput();
}
$("useKey").onclick = () => changeProvider(false);
$("forgetKey").onclick = () => changeProvider(true);
function finishProviderChange(error) {
  changingProvider = false;
  $("refresh").disabled = $("forgetKey").disabled = $("routerKey").disabled = false;
  $("routerFeedback").classList.toggle("error", !!error);
  $("routerFeedback").textContent = error || (setup.routerSession ?
    "Choose an OpenRouter model. Reloading this tab forgets your key." : "Key forgotten. Your starting profile is active.");
  if (!error) {
    $("routerSetup").open = false;
    $("search").value = "";
    clearChat({model:mode === "mock" ? setup.sample : null});
    if ($("models").open) $("search").focus();
  }
  drawPicker();
  paint();
}
function drawPicker() {
  if (changingProvider) return;
  $("routerSetup").hidden = setup.routerSession;
  $("routerActive").hidden = !setup.routerSession;
  $("providerHelp").hidden = setup.routerSession;
  const query = $("search").value.trim().toLowerCase();
  const list = $("modelList");
  list.replaceChildren();
  const matching = choices().filter(m => nameOf(m).toLowerCase().includes(query));
  for (const model of matching.slice(0, 150)) {
    const option = el("button");
    const sample = same(model, setup.sample);
    const title = el("span", sample ? "Scripted sample" : model.id);
    title.append(el("small", sample ? "Local · Mock workspace only" : model.provider));
    option.append(title);
    if (same(selected, model)) option.append(icon("done"));
    option.onclick = () => {
      if (same(selected, model)) return $("models").close();
      if (user) return fresh({model});
      selected = model;
      if (cell) { cell = null; study.reset(); }
      $("models").close();
      paint();
      $("prompt").focus();
    };
    list.append(option);
  }
  if (!matching.length) list.append(el("p", "No matching models."));
  if (matching.length > 150) list.append(el("p", "Showing the first 150. Narrow the search to find more."));
  $("modelStatus").textContent = setup.problem || (setup.models.length ?
    setup.models.length + " models listed by Pi. Access is checked when you send." : "No provider configured in the app profile yet.");
  $("piLabel").textContent = "v" + setup.version + " · " + (setup.pi ? "Pi " + setup.pi : "Pi unavailable");
  if (setup.routerSession) {
    $("piLabel").textContent += " · Temporary profile";
  } else if (typeof setup.portableProfile === "string") {
    const active = setup.portableProfile;
    const profile = active || "personal";
    const start = {win32:".\\Start.cmd", linux:"./start.sh", darwin:"./Start.command"}[setup.platform];
    $("piLabel").textContent += active ? " · Profile " + active : " · Fresh profile";
    $("providerIntro").textContent = "Use the included Pi. Run this from the extracted folder in your own terminal. Replace PROVIDER with a Pi provider ID and complete its prompt there.";
    $("providerCommand").textContent = start + " --profile " + profile + " --login PROVIDER";
    $("providerSetup").textContent = (active
      ? "Refresh models here after sign-in."
      : "This launch ignores stored profiles. Save outcomes, stop with Ctrl+C, then start the named profile with " + start + " --profile " + profile + ".") +
      " To use an existing provider variable, launch with --pass-env NAME. Never put the value in chat. For custom or fine-tuned models, see the included guide for models.json.";
  }
}
$("search").oninput = drawPicker;
$("refresh").onclick = () => { $("refresh").disabled = true; send("refresh"); };

$("workspace").onclick = () => { drawAccess(); open($("connections")); };
$("useMock").onclick = () => fresh({mode:"mock", model:selected ?? setup.sample});
$("useLive").onclick = () => {
  if (!setup.models.length || isSample() || !selected) {
    $("authError").textContent = "Choose a configured Pi model in chat before switching to live.";
    return;
  }
  fresh({mode:"live"});
};
function readServices() {
  return Object.fromEntries([...$("services").querySelectorAll("select")]
    .filter(s => s.value).map(s => [s.name, s.value]));
}
function drawScopes() {
  const active = readServices();
  const scopes = Object.entries(active).flatMap(([key, level]) => setup.scopes[key][level]);
  $("connect").disabled = !scopes.length || !setup.googleReady;
  $("scopeText").textContent = [...new Set(scopes)].map(s => "https://www.googleapis.com/auth/" + s).join("\n")
    || "Select one or more services.";
  $("signIn").hidden = true;
  $("connect").hidden = false;
  $("authError").textContent = "";
}
function buildServices() {
  $("services").replaceChildren();
  for (const [key, options] of Object.entries(setup.scopes)) {
    const label = el("label", serviceNames[key]);
    const select = el("select");
    select.name = key;
    select.add(new Option("Off", ""));
    for (const level of Object.keys(options)) select.add(new Option(levels[level], level));
    select.onchange = drawScopes;
    label.append(select);
    $("services").append(label);
  }
  drawScopes();
}
function drawAccess() {
  $("authorizing").hidden = !!services || !setup.googleReady;
  $("authorized").hidden = !services;
  $("googleHint").textContent = expired ? "Authorization expired. Disconnect, then sign in again." : services ?
    "Authorized for this session. Only a successful tool call verifies a service." :
    setup.googleReady ? "Select the minimum access needed. Your Google token stays in the local service’s memory." :
    "Start the local app with --google-client /path/to/desktop-client.json. Use a Desktop OAuth client enabled for an AI-powered agent. See the setup guide for Google Cloud steps.";
  $("access").replaceChildren();
  for (const [key, level] of Object.entries(services ?? {})) {
    const row = el("div", undefined, "row");
    const description = el("div", serviceNames[key] + " · " + levels[level]);
    description.append(el("small", verified.has(key) ? "Tool call verified" : "Unverified", verified.has(key) ? "success" : ""));
    const info = catalogs.get(key);
    if (info) description.append(el("small", info.available + " of " + info.listed + " tools exposed · "
      + info.differences + " differences · " + info.trimIssues + " trim issues"));
    row.append(description);
    if (setup.checks.includes(key)) {
      const b = el("button", "Check", "secondary");
      b.disabled = checking || expired;
      b.onclick = () => {
        checking = true;
        $("checkStatus").textContent = "Checking " + serviceNames[key] + "…";
        drawAccess();
        paint();
        send("check", {service:key});
      };
      row.append(b);
    }
    $("access").append(row);
  }
}
function expire() {
  if (!services) return;
  expired = true;
  verified.clear();
  $("checkStatus").textContent = "";
  if (mode === "live") notice("Google authorization expired. Open Workspace to disconnect and sign in again.");
  drawAccess();
  paint();
}
$("connect").onclick = () => send("connect", {services:readServices()});
$("disconnect").onclick = async () => {
  if (await confirmAction("Disconnect Google?", "This forgets the token and clears the chat. To revoke permission, use Google Account settings.", "Disconnect")) send("disconnect");
};
function appendMessage(node) {
  $("chat").append(node);
  focusEnd();
}
function logTool(event) {
  if (!tools) {
    tools = el("div", undefined, "activity");
    appendMessage(tools);
  }
  const name = event.name.replace(/^mcp__/, "").split("__").map(s =>
    serviceNames[s] || s.replaceAll("_", " ")).join(" · ");
  let row = toolRows.get(event.call);
  if (event.status === "running" || !row) {
    row = el("div", undefined, "row");
    tools.append(row);
    toolRows.set(event.call, row);
    study.called();
  }
  const badge = icon(event.status);
  badge.className = event.status;
  row.replaceChildren(badge, el("span", name), el("small", event.status));
  focusEnd();
}
function writeAnswer(event) {
  if (event.text && !draft) {
    draft = el("div", "", "answer");
    appendMessage(draft);
    tools = null;
  }
  if (!draft) return;
  if (event.type === "delta") draft.textContent += event.text;
  else {
    draft.textContent = event.text;
    if (!event.text) draft.remove();
    draft = null;
  }
  focusEnd();
}
async function approve(event) {
  approval = event.key;
  const origin = event.source === "google" ? "Google approval" : "Live tool request";
  const target = serviceNames[event.service] + " · " + event.name;
  const impact = event.readOnly ? "This reads your Google data." : "This can change your Google data.";
  const question = event.check
    ? "This read check discards the result locally. No provider will receive it."
    : impact + " The result will go to " + nameOf(selected) + ".";
  const copy = [target, question, event.question, event.preview, "Review the exact arguments below. Expires in 60 seconds."];
  const choice = confirmAction(origin, copy.filter(Boolean).join("\n\n"), "Allow once",
    JSON.stringify(event.arguments, null, 2));
  $("decline").textContent = "Don't allow";
  const allow = await choice;
  if (approval === event.key && socket.readyState === WebSocket.OPEN)
    send("decision", {key:approval, allow});
}
function finish(status, message) {
  busy = false;
  ended = status !== "completed";
  if (message) appendMessage(el("div", message, "system"));
  for (const row of toolRows.values()) {
    if (row.firstChild.classList.contains("running")) {
      row.firstChild.replaceWith(icon("error"));
      row.lastChild.textContent = "interrupted";
    }
  }
  study.finish(status);
  paint();
  focusEnd();
  if (!ended) $("prompt").focus();
}

async function submit() {
  if (busy) { send("stop"); return; }
  const message = $("prompt").value.trim();
  if (!ready || ended || checking || changingProvider || !selected || !message || resetting || (mode === "live" && expired)) return;
  if (message.startsWith("/")) return notice("Enter a task in plain language. Slash commands are disabled.");
  if (!user && !isSample()) {
    const disclosure = "Your messages and approved tool results go to this provider. Its retention policy applies and requests may cost money.";
    const scope = mode === "live" ? "This chat can access real Google data." : "This chat uses fictional Workspace data.";
    const accepted = await confirmAction("Use " + nameOf(selected) + "?", scope + "\n\n" + disclosure, "Send to model");
    if (!accepted || !ready) return;
  }
  notice("");
  study.begin(selected, mode, setup.pi);
  user = el("div", message, "user");
  busy = true;
  draft = tools = null;
  $("prompt").value = "";
  paint();
  appendMessage(user);
  const byline = el("div", undefined, "byline");
  const logo = el("img");
  logo.src = "/mark.svg";
  logo.alt = "";
  byline.append(logo, el("span", nameOf(selected)));
  appendMessage(byline);
  send("turn", {model:selected, mode, providerConsent:!isSample(),
    zone:Intl.DateTimeFormat().resolvedOptions().timeZone, message});
}
$("composer").onsubmit = e => { e.preventDefault(); submit(); };
$("prompt").oninput = resize;
$("prompt").onkeydown = event => {
  if (!event.isComposing && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    if (!busy) submit();
  }
};
for (const b of $("examples").querySelectorAll("button")) b.onclick = () => {
  $("prompt").value = b.dataset.prompt;
  resize();
  $("prompt").focus();
};
function receive(event) {
  switch (event.type) {
    case "setup":
      setup = event;
      ready = Boolean(setup.pi);
      if (changingProvider) finishProviderChange();
      if (!selected && mode === "mock") selected = setup.sample;
      if (!user && selected && !choices().some(m => same(m, selected))) selected = null;
      $("refresh").disabled = false;
      buildServices();
      drawPicker();
      paint();
      notice(setup.problem);
      break;
    case "started":
      study.thinking(event.thinking);
      if (event.thinking !== "off")
        appendMessage(el("div", "Pi selected reasoning level " + event.thinking + ".", "system"));
      break;
    case "answer":
    case "delta": writeAnswer(event); break;
    case "tool": logTool(event); break;
    case "end": finish(event.status, event.message); break;
    case "notice":
      if (changingProvider) finishProviderChange(event.message);
      else if (busy) appendMessage(el("div", event.message, "system"));
      else if ($("connections").open) $("authError").textContent = event.message;
      else notice(event.message);
      break;
    case "reset":
      { const next = resetting; resetting = null; clearChat(next); }
      break;
    case "signIn":
      $("signIn").href = event.url;
      $("signIn").hidden = false;
      $("connect").hidden = true;
      $("signIn").focus();
      break;
    case "authError":
      drawScopes();
      $("authError").textContent = event.message;
      if (!$("connections").open) notice(event.message);
      break;
    case "connected":
      services = event.services;
      expired = false;
      clearTimeout(expiration);
      expiration = setTimeout(expire, event.expiresIn * 1000);
      $("authError").textContent = "";
      drawAccess();
      if (!$("connections").open) notice("Google authorized. Choose Live in Workspace to use it.");
      break;
    case "disconnected":
      services = null;
      clearTimeout(expiration);
      expired = false;
      verified.clear();
      catalogs.clear();
      $("checkStatus").textContent = "";
      $("connections").close();
      buildServices();
      clearChat({mode:"mock", model:setup.sample});
      break;
    case "expired": expire(); break;
    case "catalog":
      catalogs.set(event.service, event);
      if (busy && (event.differences || event.trimIssues)) appendMessage(el("div",
        serviceNames[event.service] + " differs from the project capture. " + event.available +
        " of " + event.listed + " tools available. See Workspace.", "system"));
      drawAccess();
      break;
    case "verified": verified.add(event.service); drawAccess(); paint(); break;
    case "approval": approve(event); break;
    case "dismiss":
      if (approval === event.key) {
        approval = null;
        if ($("confirm").open) $("confirm").close("cancel");
      }
      break;
    case "checked":
      checking = false;
      $("checkStatus").textContent = event.message || "Read verified. No contents retained.";
      drawAccess();
      paint();
      break;
  }
}
function connect() {
  const key = location.hash.slice(1) || sessionStorage.getItem("tw-local");
  history.replaceState(null, "", "/");
  if (!key) {
    disconnected = true;
    paint();
    return notice("Open the private link printed by the local app.");
  }
  sessionStorage.setItem("tw-local", key);
  socket = new WebSocket("ws://" + location.host + "/chat");
  socket.onopen = () => socket.send(key);
  socket.onmessage = event => receive(JSON.parse(event.data));
  socket.onclose = () => {
    clearKeyInput();
    clearTimeout(expiration);
    disconnected = true;
    ready = checking = false;
    approval = null;
    $("confirm").close("cancel");
    $("connections").close();
    $("models").close();
    if (busy) finish("error", "Connection lost. Check for any changes before trying again.");
    paint();
    notice("Disconnected. Save outcomes before reloading or opening a new private link.");
  };
}
paint();
connect();
