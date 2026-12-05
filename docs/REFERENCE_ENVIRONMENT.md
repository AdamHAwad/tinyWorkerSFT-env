# tweval v1 Reference Environment

<!-- Generated from src/tweval/env.py (`uv run tw env doc --write`). Do not hand-edit. -->
Fingerprint (SHA-256): `805db6f9ea2b2920fbb507facdcde6cd2aff0a2bb1551309138202508e806bea`

## Tool Definitions
The 93 tools in `contract/tools/`, served verbatim. Contract SHA-256: `355dbb12a4b9f9be9f81d4a5f4d744ffbedba643118905a202f24f51ba7b0bbe`. The fingerprint above covers it, so two runs are comparable only on the same capture.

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
            "sendSessionAffinityHeaders": true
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
