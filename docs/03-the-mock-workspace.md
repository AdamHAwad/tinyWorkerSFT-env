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

Those 9 are every Workspace server Google lists as generally available. Two more exist only for accounts enrolled in a preview programme (a cross-product search and Classroom). They are left out on purpose, with the reason written next to each in `contract/servers.json`, because a model trained to rely on a tool most accounts do not have would be worse in real use.

## Layer 1b. What the model is actually shown: trimmed definitions

Three of Google's tools are an entire editing API squeezed into one description. The tool that edits a Google Doc documents 48 kinds of request and comes to roughly 9,600 tokens. The small model can hold about 65,000 tokens in total, so that single tool would use a seventh of everything it can keep in mind, before it has read the user's request or a single result. The tools that edit a spreadsheet and a slide deck are similar.

So there are two layers:

| Layer | Where | What it is |
| --- | --- | --- |
| **Upstream** | `contract/tools/` | Google's text, exactly as captured. Never edited. This is what the drift check compares with Google. |
| **Served** | the rules in `contract/trim/`, applied on top | The same definitions with the three big descriptions shortened. This is what the model reads. |

A trim deletes. It never rewrites.

- **A trim is a rule, not text.** For a tool, the rule lists the request types to keep in full. Those keep Google's complete wording. Every other request type keeps only Google's first line: its name and what it does. One fixed sentence is added to say so.
- **Every line the model reads is a line Google wrote**, in Google's order. Nothing is paraphrased, abbreviated, or put into a notation of ours. A test checks this.
- **Nothing else is touched.** Tool names, input names and types, which inputs are required: all exactly Google's. A call that is valid against the short version is valid against the real one.
- **A budget.** No tool may take more than 16,000 characters (description plus input definition, about 4,000 tokens). `uv run tw contract trim` shows each shortened tool before and after, and `uv run tw contract trim docs.update_doc` lists every request type and whether it is kept in full.

Why deletion only: this was learned the hard way. A first version rewrote the long descriptions into a compact notation. Expert reviewers checked it line by line and found it faithful. Then the small model was run on it, and it did worse: it copied a placeholder word from the notation's legend into its requests, and far more of its edits were rejected. What an expert can decode is not what a small model can use. The only way to know is to run the small model, and `uv run tw run --untrimmed` exists for exactly that comparison.

What is kept today, chosen from what people plausibly ask an assistant to do:

| Tool | Request types kept in full | Google's size | Shown to the model |
| --- | ---: | ---: | ---: |
| `docs.update_doc` | 8 of 48 | 38,431 | 15,793 |
| `sheets.update_spreadsheet` | 25 of 74 | 21,501 | 12,574 |
| `slides.update_presentation` | 21 of 52 | 30,129 | 15,501 |

Sizes are characters. Checked on the probe tasks with the base small model, one run of 19 per arm: 2 passed with Google's full text and 5 with the trimmed text; the model got as far as calling one of the three tools in 6 episodes against 10; no request copied a placeholder word. That is too few episodes to say trimming improves accuracy. It shows that it does not hurt, and it roughly halves what these tools cost in context: one tool search can load all three at once, about 90,000 characters untrimmed against about 44,000 trimmed.

The probe tasks in `src/tweval/suite/` (ids starting with `probe_`) are the development set for this: small everyday edits to a Doc, a Sheet, and a deck. When a rule or a description changes, run them trimmed and untrimmed and compare the "Rejected Tool Calls" table in the two reports.

One function does the shortening (`apply_trim` in `src/tweval/contract.py`), and everything that shows tools to a model goes through it: the mock, the environment fingerprint, and the proxy described next.

### The proxy: the same text against the real Google

The mock serves trimmed definitions. Google's real servers serve the long originals. A model trained on one and deployed on the other would be reading tool descriptions it has never seen.

`uv run tw proxy serve` closes that gap. It is a small program that sits between the harness and Google. It passes every request and every result through untouched, with one exception: when the harness asks "what tools do you have?", it shortens the answer with the same function the mock uses. Because a rule is applied to whatever Google serves at that moment, it keeps working when Google rewords a description; the proxy's `/_health` page then names the tool whose text is no longer the captured one, so the change is not silent. `uv run tw proxy config` prints the harness settings that point at it.

The rule that follows: **whenever the model talks to Google's real servers, it goes through the proxy.** Otherwise it is not in the environment it was trained and tested in.

One practical limit: the harness's own Google sign-in does not work through a proxy address, so the access token has to be supplied as an `Authorization` header in the harness settings. The proxy has been checked against Google's public tool listing, not yet with a signed-in account. It never logs a request, a result, or a token.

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
