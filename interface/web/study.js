import { $, el, open, confirmAction } from "./ui.js";
import { cells, labels, denominators, code, cellLabel, checkSlots, groups, merge, newAttempt, question, report, tally, validateCell } from "./reviews.js";

let rows = [], current, prepared, judge;
const participant = code();
$("participant").value = participant;
$("run").value = code();
$("rubric").textContent = question;
for (const [rule, title] of Object.entries(denominators)) {
  $("denominator").add(new Option(title, rule));
}

function updateCount() {
  $("count").hidden = !rows.length;
  $("count").textContent = rows.length;
}

export function begin(model, mode, pi) {
  if (!current) {
    current = newAttempt({model, mode, pi, participant, cell: prepared});
    rows.push(current);
    updateCount();
  }
  judge?.remove();
  current.status = "running";
  current.turns++;
  current.judgment = "unrated";
}
export function thinking(level) { current.thinking = level; }
export function called() { current.calls++; }
export function finish(status) {
  if (!current) return;
  current.status = status;
  renderJudge();
}
export function reset(cell = null) {
  current = judge = null;
  prepared = cell;
  $("prepared").hidden = !cell;
  if (cell) $("prepared").firstElementChild.textContent = cellLabel(cell);
}
function renderJudge() {
  if (!current || current.status === "running") return;
  judge?.remove();
  judge = el("div", undefined, "judge");
  judge.append(el("span", question));
  for (const key of ["yes", "no", "unsure"]) {
    const b = el("button", labels[key]);
    b.setAttribute("aria-pressed", key === current.judgment);
    b.onclick = () => {
      current.judgment = key === current.judgment ? "unrated" : key;
      renderJudge();
    };
    judge.append(b);
  }
  $("chat").append(judge);
}

function table(id, headings, data) {
  const host = $(id);
  host.replaceChildren();
  if (data.length === 0) return host.append(el("p", "No attempts yet."));
  const t = el("table");
  const head = t.createTHead().insertRow();
  for (const title of headings) head.append(el("th", title));
  const body = t.createTBody();
  for (const values of data) {
    const tr = body.insertRow();
    for (const v of values) tr.insertCell().append(v);
  }
  host.append(t);
}
function identity(r) {
  const mode = r.mode === "live" ? "Live" : "Mock";
  const node = el("div", r.provider + " / " + r.model);
  const detail = [mode, r.revision, r.run, r.role, r.phase, r.slots && r.slots + " tasks",
    "Pi " + r.pi, "thinking " + r.thinking];
  node.append(el("small", detail.filter(Boolean).join(" · ")));
  return node;
}
function render() {
  $("preview").hidden = true;
  $("preview").firstElementChild.textContent = "";
  $("reviewError").textContent = "";
  updateCount();
  const rule = $("denominator").value;
  const split = $("byParticipant").checked;
  const rate = rule ? ["Rate"] : [];
  table("summary", ["Workspace & model", ...(split ? ["Participant"] : []), "Yes", "No", "Unsure", "Unrated", ...rate],
    groups(rows, split).map(group => {
      const t = tally(group, rule);
      return [identity(group[0]), ...(split ? [group[0].participant] : []), t.yes, t.no, t.unsure, t.unrated, ...(rule ? [t.rate] : [])];
    }));
  table("outcomes", ["Workspace & model", "Participant / task", "Attempt", "Judgment"],
    [...rows].reverse().map(row => {
      const select = el("select");
      select.setAttribute("aria-label", "Judgment for " + row.attempt.slice(0, 8));
      for (const [key, title] of Object.entries(labels)) select.add(new Option(title, key));
      select.value = row.judgment;
      select.onchange = () => { row.judgment = select.value; renderJudge(); render(); };
      const id = el("div", row.participant);
      id.append(el("small", cellLabel(row)));
      const meta = el("div", row.status === "completed" ? "Response received" : row.status);
      meta.append(el("small", row.turns + (row.turns === 1 ? " turn" : " turns") + " · " +
        row.calls + (row.calls === 1 ? " call" : " calls") + " · " + row.attempt.slice(0, 8)));
      return [identity(row), id, meta, select];
    }));
  $("inspect").disabled = $("clear").disabled = !rows.length;
}

const error = message => {
  $("reviewError").textContent = message;
  $("reviewError").scrollIntoView({block: "nearest"});
};
export function openStudy(models, start) {
  const previous = [...$("cellList").querySelectorAll(".grid")];
  $("cellList").replaceChildren();
  cells.forEach(([role, phase], i) => {
    const node = el("div", undefined, "grid");
    const title = role + " · " + phase;
    const select = el("select");
    select.setAttribute("aria-label", title + " model");
    select.add(new Option("Choose a model", ""));
    for (const m of models) {
      select.add(new Option(m.provider + " / " + m.id, JSON.stringify(m)));
    }
    select.value = previous[i]?.querySelector("select").value || "";
    const revision = el("input");
    revision.placeholder = "Revision";
    revision.maxLength = 24;
    revision.setAttribute("aria-label", title + " revision");
    revision.value = previous[i]?.querySelector("input").value || "";
    const button = el("button", "Start");
    button.setAttribute("aria-label", "Start " + title);
    button.onclick = async () => {
      try {
        if (!select.value) return error("Choose a model for this cell.");
        const cell = validateCell({role, phase, revision:revision.value.trim(),
          run:$("run").value.trim(), participant:$("participant").value.trim(),
          slot:$("slot").valueAsNumber, slots:$("slots").valueAsNumber});
        checkSlots([...rows, cell]);
        await start(JSON.parse(select.value), cell);
      } catch (e) { error(e.message); }
    };
    node.append(el("span", title), select, revision, button);
    $("cellList").append(node);
  });
  render();
  open($("review"));
}

$("denominator").onchange = render;
$("byParticipant").onchange = render;
$("import").onclick = () => $("upload").click();
$("upload").onchange = async event => {
  try {
    const file = event.target.files[0];
    if (file.size > 5000000) return error("Choose a file under 5 MB.");
    const text = await file.text();
    const combined = merge(rows, text);
    if (prepared && !current) checkSlots([...combined, prepared]);
    rows = combined;
    render();
  } catch (e) {
    // Never display raw input from a parse error.
    error(e.constructor === Error ? e.message : "Invalid outcomes file.");
  }
  finally { event.target.value = ""; }
};
$("inspect").onclick = () => {
  $("preview").hidden = false;
  $("preview").firstElementChild.textContent = report(rows, $("denominator").value, $("byParticipant").checked);
  $("preview").scrollIntoView({block:"nearest"});
};
$("download").onclick = () => {
  const blob = new Blob([$("preview").firstElementChild.textContent], {type:"application/json"});
  const link = el("a");
  link.download = "outcomes-" + code() + ".json";
  link.href = URL.createObjectURL(blob);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
$("clear").onclick = async () => {
  if (await confirmAction("Clear all outcomes?", "This removes the judgments in the current tab. Downloaded files stay on disk.", "Clear")) {
    rows = [];
    judge?.remove();
    reset();
    render();
  }
};
