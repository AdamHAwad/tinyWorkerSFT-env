# tweval v1 Reference Environment

<!-- Generated from src/tweval/env.py (`uv run tw env doc --write`). Do not hand-edit. -->
Fingerprint (SHA-256): `c2479aa7701584aa454ec0186f00e09df7dea3b0e2b5a5d4eda6c222afc3b4f2`

## Tool Definitions
93 tools from the 9 Google Workspace MCP servers that Google lists as generally available (`contract/servers.json`). Google's text is stored as captured in `contract/tools/`. What the model is shown is that text with the three largest descriptions shortened by the rules in `contract/trim/`. A rule only deletes: the request types it names keep Google's full text, every other request type keeps Google's first line, and nothing is reworded. No tool is larger than 16,000 characters (description plus input definition). The mock serves the shortened definitions. Against Google's real servers the same rules are applied by the proxy (`tw proxy serve`), so use it whenever the model talks to Google directly.

- Shown to the model, SHA-256: `5b01403ab4c9a25b286fc7375c92c68225eae80b50011f8a1071d8370129e7f4`
- Google's originals, SHA-256: `0fdf13a90b3e984afeb1c8b636c0a87317c95a351d56e8d577643f3c57789177`

The fingerprint above covers both, so two runs are comparable only on the same capture and the same rules.

## Pi 1.7.0 CLI & Settings
Spawned with the fixed empty working directory `/tmp/tweval-cwd` (Pi appends it to the system prompt as `<cwd>`).
```bash
pi --mode rpc --agent-dir <tmp> --provider <p> --model <m> --thinking off -nbt -ne -e builtin:mcp -e builtin:tool-search -ns -np -nc --no-themes -na --offline --no-session --system-prompt <prompt>
```
```json
{
  "quietStartup": true,
  "hideThinkingBlock": false,
  "enableAnalytics": false,
  "compaction": {
    "enabled": false
  },
  "retry": {
    "enabled": true,
    "maxRetries": 2
  }
}
```

## MCP Servers (`autoEnableCodemode: false`, `exposure: deferred`, timeout `60s`)
Every entry sends `Authorization: Bearer <episode-id>` (episode isolation + OAuth lock bypass).
| Server | Description |
| --- | --- |
| `calendar` | `Google Calendar events and schedule` |
| `chat` | `Google Chat spaces and direct messages` |
| `docs` | `Google Docs documents` |
| `drive` | `Google Drive files and folders` |
| `gmail` | `Google Gmail email inbox` |
| `people` | `Google People contacts, colleagues, and organization directory` |
| `sheets` | `Google Sheets spreadsheets and cells` |
| `slides` | `Google Slides presentations and slide decks` |
| `tasks` | `Google Tasks to-dos and reminders` |

## System Prompt
Injects ONLY local date, time, weekday, and IANA timezone (never user name or email).
```text
You are a helpful assistant with access to the user's Google Workspace through MCP tools.
Current local time: {local_datetime} ({timezone}).
Ground all answers and actions in Workspace tools; never guess facts or IDs. Discover tools with tool_search using short service-and-action queries (e.g. "gmail create draft", "calendar list events", "drive search files").
Hard email rule: never send, reply to, or forward emails directly. Always save emails as Gmail drafts instead and tell the user the draft is saved. Google Chat messages and Google Drive sharing are normal actions when requested.
```

## Budgets, Seeds & Validity
- Trial seeds: `(101, 202, 303)` (`101 * trial` for `trial > 3`), injected as `samplingParams.seed`.
- Step budget: `40` tool calls across episode (`tool_search` + MCP); exceeding is `status="fail"`.
- Turn timeout: `600s` (`status="invalid"`); thinking leaks, contract violations, and infra errors are `status="invalid"`.

## Models (`reasoning: true` required in Pi 1.7.0)
### `lfm3`
Recommended `llama-server`: `llama-server -m /path/to/LFM3-1.7B-Q4_K_M.gguf --alias LFM3-1.7B-Q4_K_M --host 127.0.0.1 --port 9931 --jinja --reasoning off --reasoning-budget 0 --no-reasoning-preserve -c 65536 -np 1 -fa on`
```json
{
  "providers": {
    "llama.cpp": {
      "baseUrl": "http://127.0.0.1:9931/v1",
      "api": "openai-completions",
      "models": [
        {
          "id": "LFM3-1.7B-Q4_K_M",
          "name": "LFM3-1.7B-Q4_K_M",
          "api": "openai-completions",
          "reasoning": true,
          "thinkingLevelMap": {
            "off": "off",
            "low": "low",
            "high": "high"
          },
          "input": [
            "text"
          ],
          "cost": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0
          },
          "contextWindow": 65536,
          "maxTokens": 4096,
          "samplingParams": {
            "temperature": 0.1,
            "top_p": 1.0,
            "top_k": 50,
            "repeat_penalty": 1.1,
            "seed": 101
          },
          "compat": {
            "thinkingFormat": "chat-template",
            "chatTemplateKwargs": {
              "enable_thinking": {
                "$var": "thinking.enabled"
              },
              "preserve_thinking": false
            },
            "supportsStore": false,
            "maxTokensField": "max_tokens"
          }
        }
      ],
      "apiKey": "local"
    }
  }
}
```
### `qwen4`
```json
{
  "providers": {
    "openrouter": {
      "baseUrl": "https://openrouter.ai/api/v1",
      "api": "openai-completions",
      "models": [
        {
          "id": "qwen/qwen4-35b-a3b",
          "name": "Qwen: Qwen4 35B A3B",
          "api": "openai-completions",
          "reasoning": true,
          "thinkingLevelMap": {
            "off": "none",
            "low": "low",
            "high": "high"
          },
          "input": [
            "text"
          ],
          "cost": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0
          },
          "contextWindow": 262144,
          "maxTokens": 16384,
          "samplingParams": {
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "presence_penalty": 1.5,
            "seed": 101
          },
          "compat": {
            "thinkingFormat": "openrouter",
            "supportsStrictMode": true,
            "sendSessionAffinityHeaders": true,
            "openRouterRouting": {
              "only": [
                "alibaba"
              ],
              "allow_fallbacks": false,
              "require_parameters": true
            }
          }
        }
      ]
    }
  }
}
```
OpenRouter canary fallback (`use_openrouter_reasoning_disabled=True`):
```json
{
  "samplingParamsByThinkingLevel": {
    "off": {
      "reasoning": {
        "enabled": false
      }
    }
  }
}
```
