# Workspace synthesis pilot

This folder makes **synthetic examples for engineering review**. A made-up user asks for help. A scripted assistant discovers tools, uses the shared offline Google Workspace simulation, and answers. A separate check looks at both what changed and how the assistant got there. No model or account is needed.

Start with the ambiguous email example. From the shared environment repository root, run

```sh
./synthesis/run doctor
./synthesis/run example
./synthesis/run test
```

The first command checks the local runtime against [the pinned baseline](baseline.json). It also lists all tools over the Model Context Protocol (MCP) in memory. Expect 93 tools on nine services. The second prints a new conversation in order. The third runs just these synthetic tests. Commands work from another directory if you give the launcher its full path.

## What to look for

In the default example, contact search also returns a rental vendor. The assistant offers the two matching first names, waits for the user's choice, looks up the next briefing, and saves a Gmail draft. It must ignore a rehearsal and an older event with the same title. No email is sent. The final lines report the outcome and trajectory separately. A trajectory is the ordered conversation, including tool calls and their results.

Use `--full` to see complete tool results. To try a different case, run

```sh
./synthesis/run example --family stock --profile 7
./synthesis/run example --family finish --profile 3
./synthesis/run example --family absent --profile 9
```

| Family | Decision the example exercises |
| --- | --- |
| add | Use the default list and the right deadline, including local relative dates |
| finish | Page through open tasks and distinguish titles repeated on another list |
| room | Use the upcoming exact event, ignoring an older room and a rehearsal |
| draft | Resolve contacts, ask only when needed, and save a draft based on Calendar |
| stock | Find the live sheet in Drive, compute a shortfall and add a task only when needed |
| absent | Read through the last page before claiming a task is missing |
| chat | Identify who posted a spreadsheet link in a named space |

## Setup and dependencies

Use a POSIX shell, Python 3.11 or newer and an **existing** environment with the shared project's dependencies. The launcher looks for `.venv/bin/python` in the repository root. To point at another existing environment, set `SYNTH_PYTHON` to its absolute Python executable. The launcher skips site startup scripts and loads this checkout's source directly. It clears inherited settings, uses a temporary home and blocks Python network connections. Run only trusted code. These guards do not provide a security sandbox.

A maintainer provisioning a fresh, approved checkout later can use the project's locked base dependencies (`uv sync --frozen`). No extra training, provider or test packages are required. The local tests use Python's standard library. The runtime uses FastMCP, MCP, HTTPX, JSON Schema, Pydantic, PyYAML, Starlette, Uvicorn and the system time zone database. `doctor` prints package versions. Keep the source and contract directories together. A Python package alone does not supply the captured tool definitions.

**Optional Pi discovery** needs an installed Pi 1.7.0 and Node on PATH. Tested with Node 26.5.0 and the npm package layout. The bridge uses Node's permission mode with network disabled. It does not start a Pi CLI session, provider or HTTP server.

```sh
./synthesis/run doctor --discovery pi
./synthesis/run example --discovery pi --full
```

With Pi enabled, `doctor` also checks seven synthetic conversations through the installed Pi agent core. A scripted stream supplies assistant actions. The real search extension runs. Other tool callbacks return the fresh mock results after checking call IDs, names and arguments. The driver supplies a settlement marker after each core run. The adapter compares Pi's tool additions with the expected schemas and reconstructs the conversation. This checks serial events and schema visibility. It leaves provider formatting, model behavior, retries and the full session lifecycle open.

The default fixture mode matches a service and action exactly. Pi mode runs the extension's ranking on deferred definitions with service names only. A search miss is a ranking observation. A schema mismatch stops the run. The one-result pilot restriction, fresh system instruction and omitted namespace descriptions mean this is **not a full Pi configuration parity claim**.

## Generate and replay

```sh
./synthesis/run demo
./synthesis/run demo --count 10 --discovery pi --save first-review
./synthesis/run replay first-review
./synthesis/run demo --start 0 --count 500
```

Without `--save`, no dataset is written. A named run creates a new directory under `synthesis/runs/`. Existing names are refused. The manifest is written last. Use a fresh name after a partial run. Replay verifies each file digest, rebuilds the examples from the local generator and compares the full receipt. It never feeds saved conversations to an assistant. Exit status 1 indicates held examples or failed tests. Exit status 2 indicates a setup, argument or integrity problem.

For independent batches, use disjoint index intervals with `--start` and `--count`. Indices 0 through 499 are stable. `--family` restricts a batch to one family. Reuse of the tool objects avoids rebuilding schema validators per call. The batch lints each profile and compiles a base state. Each request gets a fresh clone. Elapsed rates measure scripted work and include no inference.

| Generated file | Intended use |
| --- | --- |
| manifest.json | Input plan, reference revision, contract digest, coverage, counts and file hashes |
| trajectories.jsonl | Eligible training-side conversation records and provenance |
| validation.jsonl | Separate validation records. Never mix these into training |
| review.jsonl | Training-side review view with one loss flag per message |
| tools.jsonl | Search definition and referenced tool declarations, stored once |
| holds.jsonl | Identifiers and reason codes only, with no rejected messages |

JSONL means one JSON object per line. Join the review view to the trajectory by `id`. Initially only `tool_search` is available. After the corresponding result, activate the names in `load_after_result[tool_call_id]` using `tools.jsonl`. Do not expose all tools upfront. Arguments in the review view are JSON strings. Canonical calls retain argument objects. The mask assigns 1 to assistant text and calls, 0 to the system, user and tool messages. The `assistant_turns(view, definitions)` function in [trace.py](workspace_synth/trace.py) reconstructs the context, visible declarations and target for each step. Supply the declarations keyed by name. Batch generation exercises this function and counts targets. Keep tool declarations, IDs used for joins and review metadata out of the target text. Before training, verify the student's actual tokenizer, chat template, special tokens, tool declarations and truncation on complete turns. These message flags alone cannot establish token-level masking.

## How to extend it

1. Start in [world.py](workspace_synth/world.py) and [requests.py](workspace_synth/requests.py). A profile controls the user's words and linked Workspace data. The compiler reads only newly created temporary inputs. Test changed facts with the same request.
2. [teacher.py](workspace_synth/teacher.py) defines the assistant interface. It gets a copy of visible messages and active tool declarations. Keep the profile, future reply, identity map and desired effects out of that interface.
3. [episode.py](workspace_synth/episode.py) records serial calls, with a local cap of 16 including discovery. Unsupported actions, errors and repeats are held. The shared server keeps its entire tool contract. The pilot allows only the actions needed by these requests.
4. [quality.py](workspace_synth/quality.py) checks full before and after state, earlier evidence, call logs, user turns and supported claims. Add failure cases before enabling a new intent. Novel wording needs review. The rules cover a small controlled language.
5. [trace.py](workspace_synth/trace.py) implements the serial text and tool subset. The in-memory Pi event adapter uses completed messages and requires settlement. It refuses unsupported blocks, thinking, errors and incomplete calls. No external transcript importer is enabled.
6. [batch.py](workspace_synth/batch.py) routes only examples passing both checks to the review view. Every tenth profile, starting at index 9, uses separate identities, projects and wording for validation. Both groups share task patterns. Use this split for development. Both sides depend on the same generator.

### Future team submissions

[The intake function](workspace_synth/intake.py) accepts an in-memory dictionary. It is disconnected from generation. Use a pseudonymous author source, a positive revision, a family, kind (`one-step` or `multi-step`), request and optional follow-up. Multi-step work may fit in a single user turn. Do not include answers, tool sequences, approvals or real user data. See [the invented examples](tests/test_intake.py).

A curator supplies independent reviews keyed to a digest of the validated submission. Check origin, reuse rights, synthetic content, separation and quality. The gate flags suspicious text, close duplicates and family split conflicts within the current inbox. It cannot authenticate authors, detect all sensitive content or compare against private data. Its best result still requires a compatible synthetic world, independently specified intent, allowed effects, evidence and counterexamples. Keep unresolved items out. The 500 generated profiles exercise the plumbing. Their seven repeated request patterns are unsuitable as a finished training corpus.
