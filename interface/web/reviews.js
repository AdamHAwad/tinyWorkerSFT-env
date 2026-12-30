// Outcome data lives only in this tab. The stream and DOM never enter an export.
export const question = "Did this chat complete the task you intended?";
export const labels = { yes: "Yes", no: "No", unsure: "Unsure", unrated: "Unrated" };
export const denominators = {
  decided: "Yes + No",
  judged: "Yes + No + Unsure",
  attempted: "All attempts, including unrated",
};
export const cells = [
  ["teacher", "before"], ["student", "before"],
  ["teacher", "after"], ["student", "after"],
];
export const code = () => crypto.randomUUID().slice(0, 8).toUpperCase();
export const same = (a, b) => a && b && a.provider === b.provider && a.id === b.id;
export const cellLabel = (r) => r.role ? [r.role, r.phase, r.slot + "/" + r.slots].join(" · ") : "Free chat";

export function tally(rows, rule) {
  const counts = { yes: 0, no: 0, unsure: 0, unrated: 0 };
  for (const r of rows) counts[r.judgment]++;
  const decided = counts.yes + counts.no;
  const total = { decided, judged: decided + counts.unsure, attempted: rows.length }[rule];
  const rate = total ? counts.yes + "/" + total + " · " +
    (100 * counts.yes / total).toLocaleString(undefined, { maximumFractionDigits: 1 }) + "%" : "N/A";
  return { ...counts, total, rate };
}

export function groups(rows, byParticipant = false) {
  const buckets = new Map();
  for (const row of rows) {
    const key = JSON.stringify([row.run, row.slots, row.mode, row.provider, row.model,
      row.revision, row.role, row.phase, row.thinking, row.pi, byParticipant && row.participant]);
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(row);
  }
  return [...buckets.values()];
}

const schema = "tinyworker-outcomes/v1";
function assert(ok) {
  if (!ok) throw new Error("Expected a tinyWorker outcomes file with valid comparison codes.");
}
const identifier = (value) => typeof value === "string" && /^[A-Za-z0-9_-]{1,24}$/.test(value);
export function validateCell({ run, participant, role, phase, revision, slot, slots }) {
  if (!identifier(run) || !identifier(participant) || (revision !== "" && !identifier(revision)))
    throw new Error("Use anonymous codes of 1–24 letters, numbers, underscores or hyphens.");
  if (!cells.some(([r, p]) => r === role && p === phase) ||
      !Number.isInteger(slot) || !Number.isInteger(slots) || slot < 1 || slot > slots || slots > 20)
    throw new Error("Choose a task number within a run of 1 to 20 tasks.");
  return { run, participant, role, phase, revision, slot, slots };
}

// Keep the same bounds when a participant resumes in another tab or imports a file.
export function checkSlots(rows) {
  const runs = new Map();
  for (const { run, participant, role, phase, slot, slots } of rows) {
    if (!role) continue;
    const key = JSON.stringify([run, participant]);
    if (!runs.has(key)) runs.set(key, { slots, taken: new Set() });
    const group = runs.get(key);
    if (group.slots !== slots)
      throw new Error("Task counts differ for this participant and run. Use the same count or a new run code.");
    const position = JSON.stringify([role, phase, slot]);
    if (group.taken.has(position))
      throw new Error("Two attempts share a comparison slot. Review them separately or use a new run code for repeats.");
    group.taken.add(position);
  }
}

export function newAttempt({ model, mode, pi, participant, cell }) {
  return {
    attempt: crypto.randomUUID(), ...cell, participant: cell?.participant ?? participant,
    mode, provider: model.provider, model: model.id, pi, thinking: "unknown",
    turns: 0, calls: 0, status: "running", judgment: "unrated",
  };
}

// Whitelist the serialization fields in both directions. Keep no free-text note,
// account identifier, task, message, argument, tool output, endpoint or timestamp.
function project(row) {
  const { attempt, participant, mode, provider, model, pi, thinking, turns, calls, status, judgment } = row;
  assert(typeof attempt === "string" && /^[0-9a-f-]{36}$/.test(attempt) && identifier(participant));
  assert(["mock", "live"].includes(mode) && ["completed", "stopped", "error"].includes(status));
  assert(typeof judgment === "string" && Object.hasOwn(labels, judgment) && identifier(thinking));
  assert(typeof pi === "string" && /^\d+\.\d+\.\d+$/.test(pi));
  for (const name of [provider, model]) {
    assert(typeof name === "string" && name.length > 0 && name.length <= 512 &&
      !/[\u0000-\u001f]/.test(name));
  }
  assert(Number.isSafeInteger(turns) && turns > 0 && Number.isSafeInteger(calls) && calls >= 0);
  const cell = row.role ? validateCell(row) : {};
  return { attempt, participant, ...cell, mode, provider, model, pi, thinking,
    turns, calls, status, judgment };
}

export function report(rows, rule, byParticipant = false) {
  const preview = Object.hasOwn(denominators, rule) ? denominators[rule] : null;
  const attempts = rows.map(project);
  const counts = groups(attempts, byParticipant).map(group => {
    const { yes, no, unsure, unrated, total } = tally(group, rule);
    const { run, slots, mode, provider, model, revision, role, phase, thinking, pi, participant } = group[0];
    return { run, slots, mode, provider, model, revision, role, phase, thinking, pi,
      ...(byParticipant ? {participant} : {}), yes, no, unsure, unrated,
      ...(preview ? {denominator:total, rate:total ? yes / total : null} : {}) };
  });
  return JSON.stringify({ schema, question, success: "yes", preview, byParticipant, counts, attempts }, null, 2);
}

export function merge(current, input) {
  const parsed = JSON.parse(input);
  assert(parsed.schema === schema && parsed.question === question && parsed.success === "yes"
    && Array.isArray(parsed.attempts) && parsed.attempts.length <= 5000);
  const records = new Map(current.map(r => [r.attempt, r]));
  for (const incoming of parsed.attempts.map(project)) {
    const previous = records.get(incoming.attempt);
    if (previous && JSON.stringify(project(previous)) !== JSON.stringify(incoming))
      throw new Error("Two files disagree on an attempt. Review them separately.");
    if (!previous) records.set(incoming.attempt, incoming);
  }
  const combined = [...records.values()];
  checkSlots(combined);
  return combined;
}
