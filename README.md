# tinyWorker environment

**Try tinyWorker in chat** · [Download for macOS, Windows or Linux](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest) · [Setup and privacy](interface/README.md)

The desktop packages include Pi and start with a fictional Workspace. Try the local sample for free or enter your own OpenRouter key in the model picker. Connecting a Google account is optional.

The place where a small AI model practises doing real Google Workspace work, and where we check whether it did the work.

This repository is the **environment only**. It is exported from the private eval repository, which also holds a held-out test set. None of that test set is here: not its people, not their data, not its prompts, not its checks.

## The idea in one minute

We want a small model that runs on your own computer and can actually do things for you in Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, Tasks, and Contacts: "move my 2 pm to Thursday and tell the team", "find the invoice Dana sent and put the total in the budget sheet".

To train and test a model like that you cannot let it loose on real accounts. So this repository contains:

| Piece | Plain meaning |
| --- | --- |
| **The contract** (`contract/`) | The exact list of 93 tools Google offers an AI assistant, copied word for word from Google's servers. Three descriptions are too long for a small model, so those are shown with part of Google's text deleted, the same everywhere. |
| **The mock** (`src/tweval/mock/`) | A pretend Google that runs on your laptop. It offers the same 93 tools and remembers what was done, so "create a draft" really leaves a draft behind. |
| **Worlds** (`worlds/`) | A made-up person's account at one moment: their mail, calendar, files, chats. Written as plain text files. One example ships here. |
| **The agent setup** (`src/tweval/env.py`) | The exact way the assistant program (Pi) is started and what it is told. Training and testing must use the same one. |
| **Tasks and verifiers** (`src/tweval/suite/`) | A request a real person might type, plus a small program that looks at the pretend account afterwards and answers one question: was it done, yes or no? |
| **The runner** (`src/tweval/runner.py`) | Runs a task through the assistant and saves everything that happened. |

## Start here

Requirements: [uv](https://docs.astral.sh/uv/) for Python, and for running a model, [Pi](https://docs.pi.dev) 1.7.0 and llama.cpp.

```bash
uv sync --extra dev
uv run tw env parity      # this copy is still identical to the test environment
uv run tw world check     # the example world is well formed
uv run tw verify-suite    # every example task can be passed, and cannot be passed by doing nothing
uv run pytest -q
```

None of those need a model. To see the mock running, start it:

```bash
uv run tw mock serve
```

It has no web page to look at. It answers requests: `docs/03-the-mock-workspace.md` (Layer 4) lists the addresses, and `tests/test_mock_app.py` shows the exact requests for starting an episode and calling a tool.

To be the user yourself, with a real model answering (needs Pi and a running `llama-server`, see `docs/REFERENCE_ENVIRONMENT.md` for the exact command):

```bash
uv run tw play <task_id>      # task ids are the `id=` values in the example module under src/tweval/suite/
```

## Read in this order

1. [docs/01-big-picture.md](docs/01-big-picture.md): what all the pieces are and why they exist.
2. [docs/02-one-episode-step-by-step.md](docs/02-one-episode-step-by-step.md): one request, followed from the moment it is typed to the verdict.
3. [docs/03-the-mock-workspace.md](docs/03-the-mock-workspace.md): how the pretend Google works.
4. [docs/world-format.md](docs/world-format.md): how to write a world.
5. [docs/04-how-tests-are-built-and-graded.md](docs/04-how-tests-are-built-and-graded.md): how a task is written, how it is graded, and what the small model and its teacher score today.
6. [docs/05-building-the-training-environment.md](docs/05-building-the-training-environment.md): what "the same environment" means for training, and how to design training data that makes the model useful, not just high-scoring.
7. [docs/glossary.md](docs/glossary.md): every term, one or two lines each.

## Working with an AI agent here

`AGENTS.md` tells any coding agent how to behave in this repository: explain from the ground up in plain language, say what it is doing and why, and never hold back an answer. Ask it anything, for example:

- "What happens between me typing a request and the verdict? Show me the files."
- "Why does the mock check its own answers against Google's schema?"
- "Walk me through writing a second world."

If you would rather be taught than told, say "teach me" or "quiz me" and it switches to a structured tutor that asks you questions and tracks what you have mastered. Say "just tell me" at any point to get the answer.

## Two rules to know on day one

- **Some files are mirrors.** Everything listed under `mirrored_files` in `ENVIRONMENT_MANIFEST.json` is a byte-for-byte copy of the test environment. Do not edit those here. `uv run tw env parity` tells you if one has drifted. Your own work goes in new files next to them.
- **The test set is not here and must not be rebuilt.** A model that has seen the test cannot be measured by it. See `docs/05-building-the-training-environment.md` for what that means in practice.
