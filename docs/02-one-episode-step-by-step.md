# 2. One episode, step by step

An **episode** is one run of one task: a request goes in, the assistant works, a verdict comes out. This page follows a single episode from start to finish and names the file responsible for each step, so you can open it and read along.

The whole episode is driven by `run_episode` in `src/tweval/runner.py`.

## Step 0. Before anything runs: three things exist

- A **world** on disk: a folder of plain-text files under `worlds/<persona>/` describing one person's account. The **persona** is that invented person, and the folder is named after them.
- A **task**: the request, the verifier, and a scripted correct solution, defined in a module under `src/tweval/suite/`.
- The **mock**, running as one small web server on your machine (`src/tweval/mock/app.py`). It serves all 9 pretend Google servers, each at its own address: `/gmail/mcp`, `/calendar/mcp`, and so on.

## Step 1. A fresh private copy of the world

The runner asks the mock for a new episode for this task's persona (`POST /_episodes`). The mock builds the world from the files (`src/tweval/worlds.py` does the building) and keeps that copy in memory under a new **episode id**.

Why a copy per episode: so that nothing one run does can affect another. Run the same task a hundred times and each run starts from the identical account.

The runner also keeps its own snapshot of this starting state. The verifier will need "before" as well as "after".

## Step 2. The assistant is told what day it is, and nothing about who you are

The runner writes the **system prompt**: the standing instructions the model reads before the first request. It comes from one template in `src/tweval/env.py` and contains:

- the current local date, time, and timezone of this world (a world is frozen at one moment, so "tomorrow" always means the same day);
- the instruction to use the tools and never guess;
- a hint on how to search for tools;
- the hard email rule: save drafts, never send.

It deliberately does not contain the person's name or email address. An assistant that needs to know who it is working for has to find out with a tool, as it would in real life.

## Step 3. Pi is started, pointed at the mock

The runner starts **Pi**, the harness, with a fixed set of options (`build_pi_command` in `env.py`; the full command is in `docs/REFERENCE_ENVIRONMENT.md`). Before starting it, the runner writes Pi's configuration into a temporary folder:

- which model to talk to and with which settings (thinking switched off, a fixed random seed for repeatability);
- the 9 tool servers, each pointing at the mock's address and each carrying the episode id in a header (`Authorization: Bearer <episode-id>`). That header is how the mock knows which private world a tool call belongs to.

Pi is run from an empty folder with a fixed name, because Pi tells the model which folder it is in and we do not want that to vary or to reveal anything.

## Step 4. The request is sent

The runner sends the task's first user message to Pi, exactly as a person would have typed it. Tasks are written in the words a real person would use: no file IDs, no tool names.

## Step 5. The model looks for tools

With 93 tools, putting every description in front of the model at once would take a great deal of room. So the tools are **deferred**: at the start the model sees one tool, `tool_search`, and a one-line description of each of the 9 servers. It searches ("gmail create draft"), and Pi loads the matching tools so the model can call them.

This is part of the environment. A model trained with all tools visible up front has never practised searching for them, and will be lost here.

## Step 6. The loop: call, result, repeat

Now the agent loop runs. For each tool call the model writes:

1. Pi sends it to the mock at that server's address.
2. The mock checks the inputs against Google's official definition of that tool. An unknown or badly typed input is rejected with an error, as a strict server would.
3. The mock performs the action on this episode's world (`src/tweval/mock/gmail.py`, `calendar.py`, and so on) and builds the response.
4. The mock checks its own response against Google's official output definition. If the mock ever produced something Google's servers could not, the episode is thrown away as invalid instead of being scored. A broken environment must never count against the model.
5. The mock notes the call in an **audit log**: which tool, which inputs, whether it failed.
6. Pi hands the result to the model, which decides what to do next.

The episode has a budget of 40 tool calls, searches included. A model that is still going in circles at 40 has failed the task.

## Step 7. The model answers

When the model stops calling tools and writes a normal message, that is its **reply** for this turn. Some tasks have a second user message (for example, the first asks a question and the second says "yes, go ahead"). The runner sends it and the loop runs again. The messages are fixed in advance, so every model gets exactly the same conversation.

## Step 8. The verdict

The runner takes a final snapshot of the world and hands the verifier everything it could want (`EvalContext` in `src/tweval/suite/schema.py`):

- the world before and after (and after turn 1, for two-turn tasks);
- every reply;
- the audit log.

`evaluate_task` then applies a few rules that hold for every task, and after them the task's own check:

1. Any Gmail send, reply, or forward call fails the task, whatever else happened.
2. For tasks where the first turn is only a question, nothing may have changed after turn 1.
3. For lookups (questions), the world must be unchanged.
4. The task's own verifier must pass.
5. If the task declares which parts of the world it may touch, nothing outside them may have changed. A task that declares none gets no such check, so every task that changes something should declare them.

The outcome is one of three:

| Status | Meaning |
| --- | --- |
| **pass** | The task was done. |
| **fail** | It was not, or the model ran out of tool calls, or overflowed its own memory. |
| **invalid** | The episode could not be run fairly (the mock misbehaved, the model server went away, the model started "thinking" although thinking is off). It is rerun and never counted as a failure. |

## Step 9. Everything is saved

Each episode writes one line to `episodes.jsonl` (the verdict, the reason, the replies, counts) and one file under `episodes/` with the snapshots and the audit log. Because of that, a finished run can be graded again later without running the model (`uv run tw regrade <run>`), and the same evidence always gives the same verdict.

## Try it

You can do steps 1, 6, and 8 by hand, with no model at all, by acting as the model yourself. That is what a **scripted solution** is: a short program that makes the correct tool calls. `uv run tw verify-suite` runs every task's scripted solution through the real mock and the real verifier.

With Pi and a model server running, `uv run tw play <task_id>` runs a close copy of the episode with you typing the request. It differs in a few ways, because a person is driving: Pi runs in its normal interactive mode, and the 40-call budget, the turn-1 rule, and the thinking check are not applied.

Next: [the mock workspace](03-the-mock-workspace.md).
