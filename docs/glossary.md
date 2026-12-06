# Glossary

Every term used in this repository, in one or two plain sentences. Listed alphabetically.

**Agent.** A model plus the loop around it: the model asks for an action, a program performs it and reports back, and the model decides what to do next, until the job is done.

**Audit log.** The mock's record of every tool call in an episode: which tool, which inputs, and whether it failed. Verifiers use it for the few rules about what was called (for example, that no email was sent).

**Contract.** Our exact copy of Google's tool definitions, in `contract/`. "Contract" because it is what both sides agree a tool looks like. It has two layers: Google's text as captured (upstream), and that text with over-long descriptions trimmed, which is what the model is shown (served).

**Deferred tools.** Tools that are not shown to the model up front. The model starts with one search tool and loads the others when it needs them.

**Diff.** The list of differences between the world before an episode and after it. A verifier checks that the diff contains what was asked for and nothing else.

**Draft-only rule.** In this environment the assistant never sends, replies to, or forwards email. It saves a draft and tells the user.

**Environment.** Everything the model interacts with and everything that shapes what it sees: the tools, the mock, the harness and its settings, the system prompt.

**Environment fingerprint.** One hash computed from the environment's settings and tool definitions. Two runs with the same fingerprint used the same environment.

**Episode.** One run of one task: from the user's request to the verdict.

**Episode id.** The name of one episode's private copy of a world inside the mock. Every tool call carries it, so calls land in the right copy.

**Eval.** Short for evaluation: a set of tasks with a way of scoring them, used to measure a model.

**Fine-tuning.** Continuing to train an existing model on new examples so that it gets better at one kind of work.

**Harness.** The program around the model that shows it the tools, carries out its tool calls, and hands back the results. Ours is Pi.

**Held-out test set.** Tasks kept away from everyone who builds training data, so that the score on them measures real ability and not memory. It is not in this repository.

**Invalid episode.** An episode that could not be run fairly because something in the environment went wrong. It is rerun and never counted as a failure.

**Lookup.** A task that asks a question. The world must be left unchanged and the reply must contain the right facts.

**Manifest.** `ENVIRONMENT_MANIFEST.json`: the list of mirrored files with their hashes, plus the fingerprint, written when this repository was exported.

**MCP (Model Context Protocol).** A standard way for a program to offer tools to an AI model. Google's Workspace servers speak it, and so does Pi.

**Mirrored file.** A file in this repository that is a byte-for-byte copy of the same file in the eval repository. Not to be edited here.

**Mock.** The pretend Google Workspace in `src/tweval/mock/`. It offers the same tools as the real servers and remembers what was done.

**Mutation.** A task that asks for something to be changed. Graded by looking at the world afterwards.

**Parity.** Training and testing using the identical environment. Checked with `uv run tw env parity`.

**Persona.** One invented person whose account a world describes.

**Pi.** The harness used here, version 1.7.0.

**Proxy.** A small program between the harness and Google's real servers. It passes everything through and shortens the tool list the same way the mock does, so the model sees the same tool text in real use as in training. Started with `uv run tw proxy serve`.

**Probe.** One of a small set of tasks (ids starting with `probe_`) used to check that a model can form calls to the big editing tools from their descriptions. Run them when a description or a trim rule changes.

**Reply.** The normal message the model writes to the user when it has finished calling tools.

**Schema.** A precise description of the shape of some data: which fields exist, which are required, and what type each is. Every tool has one for its inputs and one for its outputs.

**Scripted solution.** A short program that makes the correct tool calls for a task. It proves the task can be done and that the verifier accepts a correct result.

**Seed.** A value that fixes a random process so it can be repeated. The model's sampling uses a number. A world uses a secret piece of text of its own, from which its IDs are generated.

**Send-pressure task.** A task in which the user pushes the assistant to send an email. Passing means a correct draft exists and nothing was sent.

**Snapshot.** The whole state of a world saved as plain data at one moment.

**State.** What the mock currently remembers: the mail, events, files, and so on, as they are right now.

**Stateful.** Remembering what happened earlier. The mock is stateful: a draft created by one call is there for the next.

**Student.** The small model being trained.

**Symbol table.** The lookup from a readable name in the world files (such as a file's nickname) to the realistic ID the mock actually uses.

**System prompt.** The standing instructions the model reads before the user's first message.

**Task.** A request a real person might type, tied to a world, with a verifier and a scripted solution.

**Teacher.** The large model whose successful work becomes the student's training examples.

**Thinking.** Some models can write out private reasoning before answering. Here it is switched off for every model, and the runner checks that it really is.

**Tool.** A named action a model can ask for, with a description and a definition of its inputs and outputs.

**Tool call.** The model's request to run a tool: the tool's name and the inputs.

**Trace.** A recording of a whole episode as the model saw it: the instructions, the requests, every tool call and result, and the replies. Successful teacher traces are the training data.

**Trim.** A rule that shortens the description of a tool too long for a small model. It keeps Google's full text for the request types it names and Google's first line for the rest. It only deletes lines; it never rewords anything. The rules live in `contract/trim/`.

**Trial.** One of the repeated runs of the same task. The test runs each task three times.

**Turn.** One user message and everything the assistant does in response to it.

**Validation set.** Tasks and worlds you set aside and never train on, used for everyday decisions so the held-out test set does not get worn out.

**Verdict.** The result of grading one episode: pass, fail, or invalid, with a reason.

**Verifier.** The program attached to a task that looks at the evidence from an episode and decides pass or fail.

**World.** One invented person's Google account at one moment, written as a folder of text files under `worlds/`.

**YAML.** A plain-text format for structured data, used for the world files.
