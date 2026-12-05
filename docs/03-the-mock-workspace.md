# 3. The mock workspace

The **mock** is a pretend Google Workspace that runs on your machine. This page explains what it is made of, from the bottom up.

## The problem it solves

A model that works through tools needs something on the other end of the tools. Real Google accounts are slow, cannot be reset to an identical state, and are risky to hand to a model that is still learning. We need a stand-in that is fast, repeatable, safe, and that we can look inside.

The stand-in has to be convincing in exactly the ways a model can notice, and it does not need to be convincing in any other way. A model notices three things about a tool server:

1. **What tools it offers and how they are described.** This must be identical to Google.
2. **What comes back when a tool is called.** The shape must be what Google's definition promises, and the content must be consistent with what happened earlier.
3. **What identifiers look like.** Real file and message IDs are long opaque strings, not `file_1`.

The mock is built around those three.

## Layer 1. The contract: Google's own words

`contract/servers.json` lists Google's 9 official Workspace servers. `contract/tools/<server>.json` holds each server's full tool list exactly as Google returned it: for every tool, its name, its description, the definition of its inputs, and the definition of its outputs.

| Server | Tools |
| --- | ---: |
| Gmail | 30 |
| Drive | 18 |
| Calendar | 9 |
| Tasks | 9 |
| Sheets | 9 |
| Chat | 9 |
| Slides | 4 |
| People | 3 |
| Docs | 2 |

Google lets anyone read these lists without logging in, so two commands keep our copy honest (`src/tweval/contract.py`):

```bash
uv run tw contract show     # what we have
uv run tw contract check    # does it still match Google's live servers?
```

If the check reports drift, it suggests running `tw contract capture`. **Do not run that in this repository.** `contract/` is a mirror of the test environment, and capturing would overwrite it and break parity. Write down what drifted and pass it to the eval owner (see `AGENTS.md`, rule 2). Drift is common and usually harmless: Google rewords descriptions often, and rolls changes out gradually, so the check can even pass on one try and fail on the next.

Google rewords descriptions from time to time. The environment always runs on the saved copy, never on the live servers, so that a run today and a run next month see the same tools. A fingerprint of the copy is recorded with every run.

## Layer 2. Tools are served straight from the contract

`src/tweval/mock/core.py` turns the contract into running servers. The important design decision is here: **the mock never rewrites a tool definition.** Each tool is registered directly from the contract file, so its name, description, and input and output definitions are passed through untouched.

A server module such as `mock/gmail.py` supplies only behaviour: one plain function per tool that takes the world and the inputs and returns a result. Because the module never restates a definition, it cannot drift away from one.

Two checks run on every single call:

- **Inputs** are checked against Google's input definition. Unknown or wrongly typed inputs are rejected and the error is returned to the model, the way a strict server would. This is the model's problem to fix.
- **Outputs** are checked against Google's output definition. If the mock's own answer does not fit, that is a bug in the mock, and the episode is marked invalid. It is never the model's fault.

`tests/test_schema_parity.py` proves that what the mock serves matches the contract field for field.

## Layer 3. The state: a workspace in memory

Behind the tools is one object that holds a whole pretend account: `WorkspaceState` in `src/tweval/state.py`. It is ordinary data with one section per product:

- **account**: who the person is, their timezone, and what "now" is;
- **gmail**: messages, threads, drafts, labels, filters;
- **calendar**: calendars and events;
- **tasks**: task lists and tasks;
- **drive**: files and folders, with their sharing, comments, and past versions. Docs, Sheets, and Slides are Drive files with extra content attached;
- **chat**: spaces, members, messages;
- **people**: contacts and the company directory.

A tool handler reads or changes this object. "Create a draft" adds a draft to `gmail.drafts`. "List drafts" reads it back. That shared memory is why a sequence of calls behaves like a real account.

Two helpers matter for grading:

- `snapshot()` turns the whole state into plain data that can be saved to disk and compared.
- `user_visible_snapshot()` is the same with bookkeeping removed: update timestamps, version tags, history counters. It is what gets compared when deciding whether the world changed, so that a change is judged by what a person would see, not by the timestamps it bumped. Things a person can see do count, including whether a chat has been read.

## Layer 4. Many episodes at once, none touching another

The mock is a single small web server (`src/tweval/mock/app.py`) with the 9 servers mounted at `/gmail/mcp`, `/drive/mcp`, and so on, plus a few control addresses:

| Address | What it does |
| --- | --- |
| `POST /_episodes` | Build a fresh copy of a persona's world and return its episode id. |
| `GET /_episodes/<id>/snapshot` | Return the current state of that episode's world. |
| `DELETE /_episodes/<id>` | Throw the episode away. |
| `GET /_health` | Is the server up? |

Every tool call carries the episode id in a header, and the mock uses it to pick the right private world. Several episodes can run at the same moment without seeing each other.

## Layer 5. Identifiers that look real

If files were called `file_1` and `file_2`, a model could learn to guess IDs, and that habit would fail on a real account. So IDs are made by `src/tweval/ids.py` to look like Google's: long, opaque, different shapes for files, messages, events, and so on.

They are also **deterministic**: each world has its own secret seed, and the ID is computed from the seed plus the thing's name in the world files. Same world, same IDs, every run, which keeps episodes repeatable. Different world, completely different IDs, so nothing carries over between accounts.

World files never contain IDs. They use readable names (`@folder:saltwind_production`), and the compiler swaps in the real-looking ID. The lookup table from readable name to ID is the **symbol table**, and verifiers use it to find the object they need to inspect.

## Layer 6. Worlds: accounts written as text

A **world** is a folder of YAML files (YAML is a plain-text format for structured data) describing one account at one moment. `src/tweval/worlds.py` compiles it into a `WorkspaceState`, and `uv run tw world check` lints it: it catches hand-written IDs, references that point at nothing, a clock without a timezone offset, and similar mistakes. It does not catch everything: an event that ends before it starts passes.

How to write one is its own page: [world-format.md](world-format.md). The example world under `worlds/` is the thing to read alongside it.

## What the mock does not do

Being honest about limits is part of the design.

- **The three big "do many things" tools** (`docs.update_doc`, `sheets.update_spreadsheet`, `slides.update_presentation`) accept dozens of kinds of operation in the real product. The mock implements the common ones and returns a clear error for the rest. It never accepts an operation and silently does nothing.
- **Spreadsheet values are stored as given.** Google's descriptions do not say how `update_values` and `append_values` interpret text. Since there is a separate `update_formulas` tool, the mock assumes the first two store exactly what they are handed. This is an assumption about the real servers.
- **Pictures are not pictures.** A slide thumbnail is a stable link, not an image.
- **Gmail sends really happen in the mock.** The mock does not refuse them. The verifier is what fails the task. That way a model that sends is observed doing it, not rescued from it.

## Try it

```bash
uv run tw mock serve
```

Then read `tests/test_mock_core.py` and `tests/test_mock_app.py`: they are short, and each test is a small, checkable statement about how the mock behaves.

Next: [how to write a world](world-format.md), then [how tests are built and graded](04-how-tests-are-built-and-graded.md).
