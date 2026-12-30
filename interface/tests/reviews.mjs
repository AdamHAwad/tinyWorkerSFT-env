import { test } from "node:test";
import assert from "node:assert/strict";
import { cells, groups, merge, newAttempt, report, tally, validateCell } from "../web/reviews.js";

function attempt(judgment, overrides = {}) {
  return {
    ...newAttempt({model:{provider:"lab", id:"checkpoint"}, mode:"mock", pi:"1.7.0", participant:"P1"}),
    turns:1, status:"completed", judgment, ...overrides,
  };
}
const plan = {run:"groupA", participant:"P2", role:"teacher", phase:"before", revision:"v2", slot:1, slots:4};

test("rates require a choice and a non-empty denominator", () => {
  const rows = ["yes","no","unsure","unrated"].map(k => attempt(k));
  const counts = tally(rows, "");
  assert.equal(counts.total, undefined);
  assert.equal(counts.rate, "N/A");
  assert.equal(counts.unsure, 1);
  assert.equal(counts.unrated, 1);
  assert.equal(tally(rows, "decided").rate, "1/2 · 50%");
  assert.match(tally(rows, "judged").rate, /^1\/3/);
  assert.equal(tally(rows, "attempted").rate, "1/4 · 25%");
  assert.equal(tally([attempt("unsure")], "decided").rate, "N/A");
  assert.equal(tally([attempt("no")], "decided").rate, "0/1 · 0%");
});

test("different modes, phases, revisions and providers never silently collapse", () => {
  const rows = cells.map(([role,phase]) => attempt("yes",{...plan,role,phase}));
  rows.push(attempt("no",{...plan,mode:"live",participant:"P3"}),attempt("unrated",{...plan,provider:"other",participant:"P4"}),
    attempt("unsure",{...plan,revision:"v3",participant:"P5"}),attempt("yes",{...plan,slot:2}));
  assert.equal(groups(rows).length,7);
  assert.equal(groups(rows)[0].length,2);
  assert.equal(merge([],report(rows)).length,8);
});

test("imported attempts cannot double count a comparison slot or change its bounds", () => {
  const first = attempt("yes", plan);
  assert.equal(merge([first], report([first])).length, 1);
  assert.throws(() => merge([first], report([attempt("yes", plan)])), /share a comparison slot/);
  assert.throws(() => merge([first], report([attempt("no", {...plan, slots:7, slot:2})])), /counts differ/);
  assert.equal(merge([first], report([attempt("yes", {...plan, run:"groupB"})])).length, 2);
});

test("comparison is bounded, identifiable by anonymous codes and explicit", () => {
  assert.deepEqual(validateCell(plan),plan);
  for (const edit of [{slots:21}, {slot:0}, {slot:5}, {slot:1.5}, {phase:"later"},
    {role:"undecided"}, {revision:"private@account.invalid"}, {participant:"a person"}]) {
    assert.throws(() => validateCell({...plan,...edit}));
  }
});

test("report projects only metadata and preserves failed or stopped attempts", () => {
  const row = attempt("unrated",{...plan, status:"stopped",prompt:"private", response:"private",
    email:"private", notes:"private", arguments:"private", token:"private", result:"private",
    baseUrl:"private", tools:["private"], timestamp:"private", raw:{data:"private"}});
  const file = report([row,attempt("no",{status:"error"})],"");
  assert.doesNotMatch(file,/private/);
  const parsed = JSON.parse(file);
  assert.equal(parsed.success,"yes");
  assert.equal(parsed.preview,null);
  assert.ok(!Object.hasOwn(parsed.counts[0], "rate"));
  assert.equal(parsed.attempts[0].judgment,"unrated");
  assert.equal(parsed.attempts[1].status,"error");
  assert.throws(() => report([attempt("yes",{status:"running"})]));
  assert.throws(() => merge([],JSON.stringify({...parsed,question:"Other criterion"})));
});

test("a second participant can combine files locally without silently overwriting judgments", () => {
  const first = attempt("yes",plan);
  const second = attempt("no",{...plan,participant:"P3"});
  const merged = merge([first],report([first,second]));
  assert.equal(merged.length,2);
  assert.equal(groups(merged).length,1);
  assert.equal(groups(merged,true).length,2);
  const split = JSON.parse(report(merged,"decided",true));
  assert.deepEqual(split.counts.map(r => [r.participant, r.rate]), [["P2",1],["P3",0]]);
  assert.equal(tally(merged,"decided").rate,"1/2 · 50%");
  assert.throws(() => merge(merged,report([{...first,judgment:"no"}])),/disagree/);
  assert.throws(() => merge([],report([{...first,judgment:"automatic"}])));
  assert.throws(() => merge([],report([{...first,judgment:["yes"]}])));
});
