// Local stdin/stdout bridge to installed Pi modules. No CLI session, provider or network.
import { deepStrictEqual, ok } from "node:assert/strict";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

if (!process.permission || process.permission.has("net")) {
  throw new Error("Pi discovery requires a Node runtime with network access disabled");
}
const extension = pathToFileURL(process.argv[2]);
const { createToolSearchToolDefinition } = await import(extension);
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
let definitions;

function discovery(initial) {
  let active = initial;
  const search = createToolSearchToolDefinition({
    tools: {
      getActiveTools: () => active,
      setActiveTools: names => { active = names; },
      getAllTools: () => definitions,
    },
  });
  return { search, names: () => active };
}

// Exercise the installed low-level agent loop using freshly generated synthetic actions and
// results. Pi validates the calls and emits the actual system/tool-state deltas. No provider.
async function probe(messages) {
  const local = new URL("../../../node_modules/@earendil-works/", extension);
  const { runAgentLoop } = await import(new URL("pi-agent-core/dist/agent-loop.js", local));
  const { createAssistantMessageEventStream } = await import(
    new URL("pi-ai/dist/utils/event-stream.js", local)
  );
  const { search, names } = discovery([]);
  const events = [];
  const history = [];
  const answers = messages.filter(m => m.role === "assistant");
  const actions = new Map(answers.flatMap(m => m.content.filter(b => b.type === "toolCall"))
    .map(b => [b.id, b]));
  const results = new Map(messages.filter(m => m.role === "toolResult")
    .map(m => [m.toolCallId, m]));
  const tools = () => [search, ...names().map(name => ({
    ...definitions.find(t => t.name === name),
    execute: async (id, args) => {
      const recorded = results.get(id);
      deepStrictEqual(recorded.toolName, name);
      deepStrictEqual(actions.get(id).arguments, args);
      return { content: recorded.content, details: {} };
    },
  }))];
  const config = {
    model: { id: "synthetic", provider: "offline", api: "fixture" },
    toolExecution: "sequential",
    convertToLlm: rows => rows,
    prepareNextTurn: ({ context }) => ({ context: { ...context, tools: tools() } }),
  };
  function script() {
    const row = answers.shift();
    ok(row, "unexpected model request");
    const reason = row.content[0].type === "toolCall" ? "toolUse" : "stop";
    const stream = createAssistantMessageEventStream();
    stream.push({ type: "done", reason, message: { ...row, timestamp: 0, stopReason: reason } });
    return stream;
  }
  for (const user of messages.filter(m => m.role === "user")) {
    const prompts = history.length ? [user] : [messages[0], user];
    const added = await runAgentLoop(
      prompts, { messages: history, tools: tools() }, config,
      async event => {
        if (event.type === "message_end") events.push(event);
        if (event.type === "tool_execution_end") ok(!event.isError, "Pi rejected synthetic call");
      }, undefined, script
    );
    history.push(...added);
    // The isolated driver supplies this session-level boundary once the core loop returns.
    events.push({ type: "agent_settled", aborted: false });
  }
  deepStrictEqual(answers.length, 0);
  return { events };
}

for await (const line of lines) {
  const request = JSON.parse(line);
  if (!definitions) {
    definitions = request.tools;
    const { name, description, parameters } = createToolSearchToolDefinition();
    console.log(JSON.stringify({ name, description, parameters }));
  } else if (request.probe) {
    console.log(JSON.stringify(await probe(request.probe)));
  } else {
    const { search } = discovery(request.active);
    const result = await search.execute("local-discovery", request.args);
    console.log(JSON.stringify({ text: result.content[0].text, loaded: result.details.loaded }));
  }
}
