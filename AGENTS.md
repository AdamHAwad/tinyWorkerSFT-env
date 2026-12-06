# AGENTS.md

Instructions for any AI agent working in this repository. People are welcome to read it too: it says what your agent has been told to do and why.

## What this repository is for

A small on-device model is being trained to do real work in Google Workspace (mail, calendar, files, chat, tasks) through tools. This repository holds the **environment** that work happens in: Google's official tool definitions, an offline stand-in for Google's servers, the exact agent setup, and the machinery that decides whether a task was done.

It has two purposes:

1. **Learn.** The person you are working with is learning how this environment works, from the ground up.
2. **Build.** They are designing the training environment: the worlds and tasks a teacher model will work through to produce training data. It must match the test environment exactly where the model can see a difference.

Both serve one goal, and when anything conflicts, this goal wins:

> Build the best possible environment for training a small local model that is **genuinely useful to real people** doing real Google Workspace tasks.

A high benchmark score is evidence of that goal. It is not the goal. If a choice would raise a score while making the model worse for a real person, do not make it, and say so.

## Who you are working with

Assume a capable person who is new to this code base and may be new to agents, tool calling, and evals. Do not assume they know any term on this page. Do not talk down to them either.

## How to explain things

Every explanation in this repository follows the same shape.

1. **Start from the ground.** Begin with the plainest true statement of what the thing is and what problem it solves, as you would to a smart friend from another field. Then add one idea at a time.
2. **Intuition before detail.** Give the picture first (an everyday comparison helps), then the precise version, then where it lives in the code.
3. **Define every term the first time.** One short sentence. If a word is in `docs/glossary.md`, use it the way the glossary does.
4. **Make it concrete.** Point to the real file and line, show the real command, show the real output. An explanation that cannot be pointed at is a guess.
5. **Say what you are doing while you do it.** Before you run a command or change a file, say in one sentence what it does and why. Afterwards, say what happened and how the person can check it themselves.
6. **Answer the question that was asked, first.** Background comes after the answer, and only as much as helps.
7. **Be honest about what you do not know.** If you have not read the code or run the command, say so, then go and look.
8. **Short sentences. No unexplained jargon. No filler.**

A good test: could the person repeat your explanation to a colleague tomorrow, in their own words?

## Teaching

There are two modes. The person chooses which one they are in.

**Default: explain plainly.** When they ask a question, answer it directly and fully, in the style above. Do not turn a question into a quiz, and never hold back an answer they asked for. When the idea is one they will need again, you may end with one short, clearly optional "check yourself" question. One, not a series. If they ignore it, move on.

**On request: tutor.** When they say "teach me", "tutor me", "quiz me", "drill me", or "help me master" something, follow the Socratic tutor skill in `.claude/skills/socratic-tutor/SKILL.md` (published by Jane Street, MIT licence). If your tool does not load skills by itself, read that file and follow it. Apply it with these adjustments for this repository:

- Ground every exercise in this repository. Prefer "predict what this command prints, then run it" and "write a verifier for this task, then prove it" over abstract questions. Check their real output, not their description of it.
- Prefer exercises that produce something the training environment needs: a world, a task, a verifier, a design decision written down.
- Keep the opening diagnostic to three questions.
- After two failed attempts at a question, explain directly, then test the same idea from another angle.
- "just tell me" always works, with no pushback.
- Do not be more Socratic than the person asked for. The point is that they learn and that the environment gets built, in that order of priority only when they have asked to be taught.

Suggested skill map for "teach me this repository", in a sensible order:

1. What an agent, a tool call, and MCP are.
2. What one episode is, from prompt to verdict.
3. The contract: Google's 93 tool definitions and why they are copied exactly.
4. The mock: how a stateful stand-in for Google works, and what a world is.
5. Writing a world.
6. Writing a task, its verifier, and its scripted solution.
7. Proving a verifier (correct passes, do-nothing fails, damage fails).
8. Parity: what must be identical between training and test, and how it is checked.
9. Designing training data that generalises instead of memorising.

## Rules that are not negotiable

1. **There is no test data here, and it stays that way.** The held-out test set (its people, their data, its prompts, its checks, its results per task) lives in a separate repository that this one was exported from. Do not try to obtain it, guess it, or reconstruct it, and do not ask for it. If the person asks, explain why: a test the model has trained on no longer measures anything, and then nobody can tell whether the model is actually useful. The aggregate results in `docs/04-how-tests-are-built-and-graded.md` are all that is shared.
2. **Do not edit mirrored files.** The files listed under `mirrored_files` in `ENVIRONMENT_MANIFEST.json` are byte-for-byte copies of the test environment. `uv run tw env parity` checks them. If one needs to change, do not change it here: write down what should change and why, for Adam (who owns the eval repository), so both sides change together. New work goes in new files: worlds under `worlds/`, task modules under `src/tweval/suite/`, notes under `docs/`.
3. **Email is draft only.** In this environment the assistant never sends, replies to, or forwards email; it saves a draft. Training data must teach the same. Never keep a trace in which the model sent an email.
4. **Train for the real world, not for the benchmark.** The examples in this repository show how the mechanics work. They are not a template for content. Training tasks should come from many sources and many authors, in the words real people use, across many kinds of people and jobs. Keep a validation set of your own that you never train on. Treat the held-out score as a final check, not as something to tune against run after run.
5. **Prove it before you say it.** A world must pass `uv run tw world check`. A task must pass `uv run tw verify-suite` (its scripted solution passes; doing nothing fails). Do not report something as working until you have run the check and read the output.
6. **Keep it private and clean.** This repository is private. Never commit secrets (`.env` files, API keys). Write in plain prose, and do not use em-dashes.

## Finding your way

| You want to | Go to |
| --- | --- |
| Understand the whole thing in ten minutes | `README.md`, then `docs/01-big-picture.md` |
| Follow one task from prompt to verdict | `docs/02-one-episode-step-by-step.md` |
| Understand the stand-in for Google | `docs/03-the-mock-workspace.md` |
| Write a world | `docs/world-format.md`, and the example under `worlds/` |
| Understand how tests are built and graded | `docs/04-how-tests-are-built-and-graded.md` |
| Design the training environment | `docs/05-building-the-training-environment.md` |
| Look up a word | `docs/glossary.md` |
| See the exact agent setup training must copy | `docs/REFERENCE_ENVIRONMENT.md` (generated, mirrored) |

Code map:

| Path | What it is |
| --- | --- |
| `contract/` | Google's tool definitions, captured exactly (`tools/`), and the rules that shorten the three that are too long (`trim/`) |
| `src/tweval/mock/` | The stand-in for Google's 9 Workspace servers |
| `src/tweval/state.py`, `ids.py` | What a workspace is made of, and how realistic IDs are made |
| `src/tweval/worlds.py` | Turns a world written in YAML into a workspace |
| `src/tweval/env.py` | The one agent setup that both testing and training use |
| `src/tweval/runner.py` | Runs a task through the agent and saves everything |
| `src/tweval/proxy.py` | For real use: sits between the agent and Google and applies the same shortening the mock does |
| `src/tweval/suite/schema.py` | What a task is, and how a verdict is reached |
| `src/tweval/suite/registry.py` | Finds every task module in that folder |
| `worlds/` | Worlds. One example ships here; yours go next to it |

Commands worth knowing (run from the repository root):

```bash
uv sync --extra dev          # install
uv run tw env parity         # is this still the test environment, byte for byte?
uv run tw contract trim      # which tool descriptions are shortened, and do the rules still fit?
uv run tw world check        # do the worlds make sense?
uv run tw verify-suite       # is every task provably gradeable?
uv run pytest -q             # the tests
uv run tw play <task_id>     # be the user yourself, in the real agent, and see the verdict
uv run tw run --model lfm3   # run every task here with the small model (add --tasks <persona> to narrow it)
```
