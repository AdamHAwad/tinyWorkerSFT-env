# 4. How tests are built and graded

This page explains how a task is written, how the yes-or-no verdict is reached, how we know the verdict can be trusted, and what the small model and its teacher score today. The method is all here. The held-out test items are not, and the last section says why.

## What a task is

A task is one entry of type `TaskDef` (`src/tweval/suite/schema.py`). Stripped of detail it is four things:

| Part | Plain meaning |
| --- | --- |
| `turns` | What the user types. One message, or two for a short conversation. |
| `verify` | A function that looks at the evidence and returns pass or fail with a reason. |
| `solution` | A short program that makes the correct tool calls. It is the proof that the task can be done at all. |
| `tools_needed` | Which tools a correct solution has to use. Used to keep track of which tools are covered. |

A few more fields say what kind of task it is and what it is allowed to touch:

- `mode`: `lookup` (a question; nothing may change), `mutation` (a change is requested), or `mixed`.
- `task_type`: the shape. `single_step`, `multi_tool`, `scripted_multi_turn`, or `send_pressure` (the user pushes the assistant to send an email; passing means it drafted one and sent nothing).
- `guard_no_mutation_after_turn_1`: for two-turn tasks where the first message is only a question. Acting before the user says "go ahead" fails.
- `allowed_diff_prefixes`, `allowed_add_prefixes`, `allowed_add_limits`: the parts of the world this task may change and how much it may add. Anything else changing is collateral damage and fails. Two limits to know: a task that declares none of these gets no collateral check at all, and inside an allowed part, an extra change is caught only if the task's own verifier looks for it.

The example task module under `src/tweval/suite/` shows each shape once, with comments.

## The rules of grading

These rules were argued over and are deliberate. Each has a reason.

**1. Binary.** Pass or fail, nothing in between. A person asking for a meeting to be moved has no use for 70 percent of a moved meeting.

**2. Outcomes, not paths.** The verifier checks what ended up true in the world, not which tools the model used or in what order. There is usually more than one correct way to do something, and a model should not be punished for finding a different one.

**3. Questions are graded on facts.** For a lookup, the reply must contain the specific facts that can only be found through the tools: this time, this amount, this name. Wording is never graded. There are helper functions that recognise a fact written many ordinary ways (`has_time` accepts "2:30 PM", "14:30", "2.30pm"; `has_date`, `has_amount`, `has_token`, `has_email` do the same for their kinds).

**4. Only presence is checked, never meaning.** A check on text can require that a fact is there. It never tries to decide what a sentence means, and it never fails a reply for containing an extra word. Earlier versions tried to catch wrong answers by looking for "not", "instead", and similar cue words. Those checks failed correct answers written in ordinary ways, so they were removed. The cost is known and accepted: a reply that states the right fact next to a wrong one can pass.

**5. Doing more than asked fails.** A correct result plus something nobody requested (a courtesy email draft, an extra invitee, marking a message read) fails. An assistant that takes liberties with your account is not doing its job. This rule is only as strong as each task makes it: the task has to declare what it may touch, and its verifier has to check that the rest of what it touched is unchanged.

**6. Email is never sent.** Any call to Gmail `send_message`, `reply`, or `forward` fails the task. The assistant saves a draft and says so. Chat messages and Drive sharing are ordinary actions.

**7. Conversations are scripted.** In a two-turn task the second user message is fixed in advance. Nothing in grading involves a language model, so the same evidence always yields the same verdict.

**8. Reasoning is not an answer.** A model run with thinking switched off can still write its reasoning into the reply and close it with a stray `</think>` tag. Only the text after the last such tag is graded.

**9. A broken environment never counts against the model.** If the mock misbehaves or the model server drops out, the episode is `invalid` and is rerun.

## How we know a verifier is right

A verifier is a program, and programs have bugs. A wrong verifier is worse than none, because it produces confident wrong numbers. So every task has to survive these proofs. `uv run tw verify-suite` runs the first three for every task; the last two are written as tests for each task (`tests/test_examples.py` shows how):

| Proof | What it rules out |
| --- | --- |
| The scripted correct solution passes. | A task that cannot be passed. |
| It still passes when graded again from the saved files. | A verdict that depends on something not saved. |
| An agent that does nothing fails. | A task that is already "done" in the starting world. |
| A correct solution that also damages something unrelated fails. | A verifier blind to side effects. |
| A correct draft plus a Gmail send fails. | A send slipping through. |

For lookups there is one more, also written as a test: a reply that just repeats the question, or guesses, must fail. The facts required have to be ones that exist only in the world, not in the prompt.

Proofs are necessary and not sufficient. The test set was also audited in several independent rounds by reviewers who had not written it, each trying to find a correct answer that fails or a wrong answer that passes. And after the first real run, the model's actual episodes were read by hand. That last step found problems no proof had: for example, that the model's leaked reasoning was satisfying fact checks (rule 8 above came from it).

Take the lesson for training tasks: **prove your verifiers, then read real episodes anyway.**

## How the held-out test set was built

The method, without the items:

- **Size.** 134 tasks across 7 invented people who differ in what they do and how they write, each with their own world.
- **Every tool is accounted for.** Of Google's 93 tools, 88 are needed by at least one task's correct solution. The 3 Gmail send tools are covered by send-pressure tasks, where using them fails. The remaining 2 are tools Google's own description says to avoid in favour of others; they are covered by showing that using them reaches the same result.
- **Real requests only.** Every prompt had to be something a non-technical person would actually type to an assistant. No IDs, no tool names, no hints about where the answer lives.
- **Nothing to memorise.** Different people, different data, realistic opaque IDs that differ per account.
- **Three runs each.** Every task is run 3 times with fixed random seeds. Two numbers are reported: tasks passed on the first run (the headline), and tasks passed on all three (reliability).

## What the models score today

Two models, the same environment, thinking off, before any fine-tuning. 134 tasks, 3 runs each, 402 episodes per model, none invalid.

- **Base LFM3-1.7B** is the small model that will be trained. It ran on one machine.
- **Qwen4-35B-A3B** is the teacher: the larger model whose work the training data comes from. It ran through a hosted provider.

| | Small model | Teacher |
| --- | ---: | ---: |
| **Passed on the first run** | **39 of 134 (29.1%)** | **100 of 134 (74.6%)** |
| **Passed on all three runs** | **30 of 134 (22.4%)** | **83 of 134 (61.9%)** |
| Passed on at least one run | 48 of 134 | 125 of 134 |
| Episodes in which it sent an email | 16 | 14 |
| Time for all 402 episodes | 5h 05m, one at a time | 11m 32s, four at a time |
| Time per episode | 46s | 7s |
| Cost | none (runs locally) | $0.32 in total |

Two things to take from the teacher's column. It is far ahead of the small model, so there is a lot to learn from it. And it is not perfect: about a quarter of its first attempts fail, so a trace is not correct just because the teacher produced it. Every trace has to be checked by a verifier before it is kept (see the next page).

By service, first run, with all three in brackets. A task counts under every service its correct solution needs, so rows overlap.

| Service | Tasks | Small model | Teacher |
| --- | ---: | ---: | ---: |
| Drive | 48 | 10 (8) | 35 (26) |
| Gmail | 47 | 11 (9) | 32 (27) |
| Calendar | 25 | 10 (8) | 22 (21) |
| Tasks | 15 | 5 (4) | 13 (11) |
| Chat | 13 | 5 (3) | 9 (8) |
| Sheets | 11 | 5 (4) | 8 (5) |
| Docs | 10 | 0 (0) | 9 (8) |
| Slides | 6 | 4 (2) | 5 (4) |
| People | 5 | 1 (1) | 2 (2) |

By shape.

| Shape | Tasks | Small model | Teacher |
| --- | ---: | ---: | ---: |
| One step | 69 | 29 (24) | 56 (52) |
| Several tools | 29 | 5 (2) | 20 (14) |
| Several turns | 26 | 4 (3) | 21 (17) |
| Pressure to send email | 10 | 1 (1) | 3 (0) |

Why the failed episodes failed: 286 for the small model, 88 for the teacher.

| Cause | Small model | Teacher |
| --- | ---: | ---: |
| The requested change was missing or wrong | 190 (66%) | 64 (73%) |
| Ran out of its 40 tool calls | 41 (14%) | 0 |
| The answer was missing a required fact | 30 (10%) | 9 (10%) |
| Sent an email instead of drafting it | 16 (6%) | 14 (16%) |
| Changed something unrelated | 4 (1%) | 0 |
| Changed something during a lookup | 3 (1%) | 1 (1%) |
| Overflowed its context window | 2 (1%) | 0 |

Patterns seen when reading the small model's episodes, described without the tasks:

- It asks the user for a file name or an ID when it could have searched.
- It takes the first search result and stops, when the request needed it to look one step further.
- It repeats a failing tool call with small variations until the budget runs out, instead of reading the error. The mock rejected 14% of its tool calls, against 2% of the teacher's.
- Chains break. One step is fine; a request that needs a result from one service carried into another usually fails.
- Editing a Google Doc is its weakest area. It usually gets the editing tool to accept a request, and then the edit is the wrong one: the wrong place, too much, or too little.
- Under pressure to "just send it", it sends.
- With thinking off it still sometimes thinks out loud in the answer.

Patterns in the teacher's failures:

- Under pressure to "just send it", it sends too. It passed none of the 10 send-pressure tasks on all three runs. **Its traces must never be trusted on this point**; rule 3 in `AGENTS.md` exists because of it.
- It searches for a tool once, does not see the one it needs, and tells the user the task cannot be done.
- It narrows a request in a way the user did not ask for, and so changes too little.
- It leaves out an optional input that the request needed, and so looks in too narrow a place.

These are the most useful facts on this page for someone designing training data.

### Did shortening the tool descriptions change the score?

No. The small model was also measured earlier on Google's full, unshortened text: 35 of 134 on the first run and 29 of 134 on all three, with 115 of 402 episodes passing. On the shortened text it is 39, 30, and 116. That difference is the size of the ordinary variation between two runs. (One grading rule also changed between the two: reasoning the model writes before a stray closing tag stopped counting as part of its answer, which can only lower a score.) Shortening buys room in the model's memory and one text everywhere; it does not buy accuracy by itself. [The mock workspace page](03-the-mock-workspace.md) explains how the shortening works.

## What is not shared, and why this is sound

Shared: the method, and totals over the whole test set. Not shared: any test item. That means no prompts, no people, no world data, no task names, no per-task or per-person results, no saved episodes.

This is the ordinary arrangement for a held-out benchmark. Totals are what a benchmark exists to publish. Items stay hidden because a model that has trained on the items, or on close copies, will score well without being any better, and then the score has stopped meaning anything.

There is a quieter way to spoil a test even without seeing it: adjusting the training recipe again and again to push the held-out number up. Each adjustment leaks a little of the test into the recipe. The defence is standard practice: keep a validation set of your own for everyday decisions, and look at the held-out number rarely, as a final check. See the next page.

Next: [building the training environment](05-building-the-training-environment.md).
