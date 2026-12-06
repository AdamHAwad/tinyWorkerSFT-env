# 5. Building the training environment

This is the page the others lead up to. It covers what "the same environment" means, what has to be different, how a training trace gets made, and how to design training data so the model ends up useful to real people and not just good at a benchmark.

## The goal, stated carefully

We want a small model that is **specialised on purpose**. It only has to be good at one thing: Google Workspace work, through these tools, in this harness. Fitting it tightly to that setting is the plan, not a mistake. A small model cannot be good at everything, and it does not need to be.

What we must avoid is a different kind of fit: memorising particular people, particular files, or particular phrasings. A model that has done that scores well on anything resembling its training data and falls over on a real account.

A short way to hold both ideas:

> **Fit the interface, not the instances.**
>
> The interface is the tools, their wording, the harness, the rules (never send email, do only what was asked). It should be identical in training, in testing, and in real use.
>
> The instances are the people, the data, and the requests. They should be as varied as real life, and the test instances must be ones the model has never seen.

## Part 1. What must be the same (parity)

Everything the model can see or feel has to match the test environment. Concretely:

| What | Where it is defined | Why it matters |
| --- | --- | --- |
| The 93 tool definitions as the model is shown them: Google's text, with the three largest descriptions trimmed by deletion | `contract/tools/` plus the rules in `contract/trim/` | The description is all the model knows about a tool. Training on the long version and running on the short one (or the reverse) means reading text it has never seen. |
| The same trimmed text when talking to the real Google | the proxy, `uv run tw proxy serve` | Google's servers send the long originals. The proxy shortens them the same way the mock does. |
| How tools are found: one `tool_search` tool first, everything else loaded on demand | `env.py` (`exposure: deferred`) | A model that never practised searching for tools will not do it. |
| The harness and how it is started: Pi 1.7.0 and its exact options | `env.py` (`build_pi_command`) | The harness decides how tools and results are shown to the model. |
| The system prompt, including what it leaves out (no user name or email) | `env.py` (`SYSTEM_PROMPT_TEMPLATE`) | It is the first thing the model reads in every episode. |
| The one-line description of each of the 9 servers | `env.py` (`MCP_SERVER_DESCRIPTIONS`) | The model sees these before it has searched for anything. |
| Thinking switched off | `env.py`, and checked on every episode | The student runs with thinking off. Traces with visible reasoning teach the wrong format. |
| How the pretend Google behaves, including its errors | `src/tweval/mock/` | The model learns from results and error messages as much as from descriptions. |
| What IDs look like | `src/tweval/ids.py` | Guessable IDs teach guessing. |
| The email rule: draft, never send | system prompt and `schema.py` | It is tested directly. |

You do not have to check these by hand. Every one of those files is a mirror of the test environment, and two mechanisms watch them:

- `uv run tw env parity` compares every mirrored file with the hash recorded in `ENVIRONMENT_MANIFEST.json`, and compares the **environment fingerprint** (one hash computed from the settings and the tool definitions) with the test environment's.
- Every run writes that fingerprint into its `summary.json`. Two runs with the same fingerprint used the same environment. `uv run tw report a b` warns when two runs being compared do not.

If parity fails, traces generated here were not generated in the test environment. Fix that before generating anything.

**What if the environment itself looks wrong?** You may find that the mock disagrees with real Google, or that a setting seems like a bad idea. That is valuable. Do not change the mirrored file here. Write down what you saw, why it matters, and what you would change, and send it to Adam, who owns the eval repository. The change is made there and exported again, so testing and training move together. The same goes for adding a model: the model list in `env.py` is part of the fingerprint.

## Part 2. What may differ

- **Where the tools come from.** Testing and trace generation use the mock. Real use goes to Google through the proxy. The model sees identical tool text in both.
- **The model doing the work.** Testing runs the small student. Trace generation runs the big teacher (`qwen4` in `env.py`, with its own sampling settings). Same harness, same tools, different model.
- **How many times each task is run**, and which random seeds.
- **Everything about the content**: see the next part.

## Part 3. What must differ: the content

Training worlds, people, and tasks must not overlap with the held-out test set. You cannot check that directly, because you cannot see the test set, and that is the point. The protection is **independence**:

- Write your own people and worlds from your own imagination and your own sources.
- Do not try to work out what the test contains. Not from the totals in the previous page, not from the mock's code, not by asking. A good guess would damage the measurement exactly as much as a leak.
- Do not copy the content of the example world or example tasks either. They exist to show how the mechanics work. One game studio in the training data is plenty.

## Part 4. How a training trace gets made

The loop is the same loop the eval runs, with the teacher in the student's seat:

```
for each training task:
    start a fresh episode in the mock          (same as testing)
    run the teacher through Pi                  (same harness, same tools)
    run the task's verifier on the result
    if it passed, and no email was sent:
        keep the full conversation as one training trace
    else:
        throw it away (or keep it aside to study, never to train on)
```

Two things follow from this.

**Every training task needs a verifier you trust.** Without one you cannot tell a good trace from a bad one, and the student will learn the teacher's mistakes along with its successes. So the proofs from the previous page apply to training tasks just as much: the scripted solution passes, doing nothing fails, damage fails. `uv run tw verify-suite` runs the first two for every task module in this repository; the damage and send proofs are tests you write per task, as `tests/test_examples.py` does.

**The trace has to be the conversation exactly as the model saw it.** Be aware of a gap: the runner in this repository saves what the *verifier* needs (the replies, the list of tool calls, the world before and after). It does not save the full message-by-message conversation: the system prompt, each tool search and what it returned, each tool call and its result, in the format the model received them. Training needs that. Pi can record a session to disk (`src/tweval/play.py` shows it being started that way with `--session-dir`), and the exchange can also be captured where the harness talks to the model server. Choosing and building that recorder is part of the work ahead, and worth getting right: the student must be trained on text laid out exactly the way it will be laid out when it runs.

## Part 5. Designing data that makes the model genuinely useful

This is where judgement matters most. Some principles, each with its reason.

**Many authors.** One person writing 500 requests produces one person's vocabulary, one person's idea of a chore, and one person's blind spots. Collect requests from as many people as you can: teammates, friends, family, people who are not engineers. Ask them "what would you actually ask an assistant to do in your email or calendar?" and take their words as they wrote them, typos and all.

**Many kinds of people.** Vary the job, the country, the language habits, how tidy the account is, how busy it is. A model that has only met tidy inboxes will be confused by a real one.

**Many ways to say the same thing.** Terse ("push the dentist to next week"), chatty, indirect ("I can't make it on the 9th"), with a mistake in it. Real requests are underspecified. Decide on purpose what the right behaviour is when a request is unclear. Then check that the traces show it.

**Cover the whole toolbox, and the awkward parts of it.** All 9 services, all 93 tools, optional inputs as well as required ones, error cases as well as happy paths. Let the teacher hit an error and recover from it in some traces: the student needs to see what reading an error message and correcting course looks like.

**Aim at what the student is bad at.** The previous page lists where the base model fails: it asks when it could search, it stops at the first result, it loops on a failing call, it loses the thread across services, it sends under pressure, it does more than it was asked. Good training data has plenty of clean examples of exactly those moments going right.

**Teach the rules as habits.** Drafting and never sending, and touching nothing that was not asked for, should appear so consistently in the traces that they are simply how the model behaves.

**Keep a validation set, split by person.** Set aside whole worlds, not individual tasks, that are never trained on. Then validation asks the honest question: how does the model do on an account it has never seen? Use it for every day-to-day decision.

**Use the held-out number sparingly.** Treat it as the final exam. If the recipe is adjusted every time that number moves, the recipe slowly learns the exam. Decide with validation, confirm with the held-out set.

**Watch the gap.** If validation keeps improving and the held-out number does not, the training data has drifted away from real use, or the model is memorising. That gap is the single most informative signal you have. Look for it deliberately.

**Read episodes.** Numbers say how often. Only reading says why. Every important finding about this environment so far came from someone reading what the model actually wrote.

## A suggested first two weeks

Each step produces something real and teaches the layer below it.

1. Run the four checks in the README and read their output until none of it is mysterious. Ask your agent about anything that is.
2. Read the example world next to `docs/world-format.md`. Copy it, change one fact in your copy, and predict what `uv run tw world check` will say before you run it.
3. Read the example task module. For one task, explain to your agent, in your own words, why its verifier checks what it checks. Then break the verifier on purpose and watch which proof catches it.
4. Write a second world of your own: a different person in a different job.
5. Write three tasks for it, one of each kind: a lookup, a change, and a two-turn task. Prove them with `uv run tw verify-suite`.
6. Run the base student on them (`uv run tw run --model lfm3 --tasks <your_persona>`; without `--tasks` it runs every task in the repository, three times each) and read every episode. Write down what surprised you.
7. Design the trace recorder from Part 4 and run the teacher through your three tasks.
8. Write down the plan for the first real batch of training data: who writes the requests, how many people and worlds, what the validation split is.

## Before generating traces at scale

- [ ] `uv run tw env parity` passes.
- [ ] `uv run tw world check` passes for every world.
- [ ] `uv run tw verify-suite` passes for every task.
- [ ] A sample of teacher episodes has been read by a person, including some that passed.
- [ ] The recorded trace has been compared, character for character, with what the student will see at run time.
- [ ] No kept trace contains a Gmail send, reply, or forward.
- [ ] The validation worlds are set aside and written down.
- [ ] The environment fingerprint is recorded with the batch.
