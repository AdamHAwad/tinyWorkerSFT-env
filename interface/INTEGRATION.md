# How the interface uses this environment

The local app lives in the interface directory of this repository. [README.md](README.md) covers starting the app, provider login, Google setup and participant use. This is a small standalone browser UI with a T3-style composer. It has no dependency on a T3 installation, the training stack, an eval runner or a grading service.

## What is shared

The source app resolves this repository's `src/tweval` runtime explicitly. A participant archive resolves its own `runtime` folder. An unrelated installed copy of the Python package is never a fallback.

| Area | Reuse and evidence | Difference in real use |
| --- | --- | --- |
| Pi | The app checks 1.7.0, calls the shared `build_pi_command`, uses the shared settings and static flags, then checks the selected provider and ID using RPC. The fixture observed only `tool_search` initially and a namespaced MCP call after discovery. | Each chat gets a private, empty, randomly named working directory. Pi appends that path, so the full prompt differs from the fixed reference path. |
| Prompt | The shared renderer supplies local time, IANA zone, grounding, discovery and draft-only email instructions. | Real time at chat creation replaces the mock clock of a predefined task. Only the browser's time zone is requested. |
| Model | The picker queries Pi's `get_available_models` in the app profile. Provider login, custom endpoint configuration and refresh are Pi's responsibility. | No fixed aliases, training checkpoints, trial parameters, sample seeds or provider overrides are injected. Match sampling, model revision, routing, context and token limits in the private profile if needed. Pi may clamp thinking off. The UI records the effective level. A model ID cannot prove which weights a host served. |
| Mock | The actual shared `create_mock_app`, in-memory state and handlers serve all nine services. The 93 listed tools matched every field in `contract.TOOL_FIELDS`. | [sample.py](workbench/sample.py) creates a new fictional practice account. The optional scripted model is a narrow loopback fixture. Email send, reply and forward execution is blocked even in mock. No private workspace is copied in. |
| Tool contract | The app uses `build_mcp_json`, service descriptions, deferred exposure, codemode off, `contract.apply_trim`, the character budget and `diff_tools`. The tested served hash is `5b01403ab4c9a25b286fc7375c92c68225eae80b50011f8a1071d8370129e7f4`. | The live gateway adapts Pi's MCP requests to Google's stateless HTTP calls. It uses the shared trimming function directly. The generic trimming proxy alone cannot own OAuth, enforce selected services or ask the browser for approval. Discovery pages are joined before trimming. |
| Live exposure | The gateway uses the nine official URLs in the captured contract and handles JSON and SSE. | Each selected access level filters the listing and permitted calls. New names, incompatible inputs and oversized definitions are withheld. Documentation, added optional fields and output changes can reach the model. The UI reports drift counts. Check the actual account separately. |
| Limits | 40 tool starts across a chat including discovery, and 600 seconds per turn. The mock uses the reference MCP request timeout of 60 seconds. | The live Pi timeout is 240 seconds for two possible 60-second confirmations and HTTP time. Each upstream call is bounded at 45 seconds, with a 16 MiB response limit. The app handles one Google confirmation round and refuses unknown forms or further challenges. |
| Outcome | One human judgment per task chat. Execution status and rating are separate. | No runner, saved episode, automated grader, ranking, benchmark score or automatic retry of a study slot. A Pi provider retry within a turn uses the reference settings. A rate is an optional preview across recorded attempts. |

The full environment fingerprint is deliberately outside the app's claims. The matching tool hash covers captured tool definitions only. Pi can normalize provider schemas and truncate long tool results. Verify a chosen model's actual behavior before comparing it with another.

## Local verification

The packaged app ran in Chrome using Pi's tool search and Tasks listing against a fictional studio. An offline integration test runs the native OpenRouter adapter against a local fake endpoint, verifies the requested tools and checks that a synthetic key stays out of the model context and browser response. This does not establish that any account or hosted model is available.

## Public contract check

On December 29, 2026, unsigned `tools/list` requests reached all nine Google servers. The shared comparison reported 52 differences after trimming, including eight additions and 44 changed definitions. No captured name disappeared and the trim rules reported no issues. The two rightmost columns count tools the gateway would expose with all services set to Read only or with each at its broadest available setting. These are local policy counts. [Google authenticates tool calls separately](https://developers.google.com/workspace/guides/configure-mcp-servers).

| Service | Captured | Public | Differences | Read only | Broadest |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gmail | 30 | 30 | 11 | 7 | 9 |
| Calendar | 9 | 9 | 7 | 5 | 9 |
| Tasks | 9 | 12 | 12 | 3 | 9 |
| Drive | 18 | 18 | 8 | 9 | 18 |
| Docs | 2 | 2 | 2 | 1 | 2 |
| Sheets | 9 | 9 | 4 | 2 | 9 |
| Slides | 4 | 4 | 3 | 3 | 4 |
| Chat | 9 | 14 | 5 | 4 | 9 |
| People | 3 | 3 | 0 | 2 | 3 |
| **Total** | **93** | **101** | **52** | **36** | **72** |

The Google side uses [MCP 2026-07-28 headers](https://modelcontextprotocol.io/specification/2026-07-28/changelog) and matching request metadata. Eight servers rejected discovery without mirrored headers. The gateway includes `Mcp-Method` and `MCP-Protocol-Version` on each request, plus `Mcp-Name` and the user's bearer on approved tool calls. The Pi-facing bridge negotiates MCP 2025-06-18 locally. A default read selection requires a read-only hint in both versions of the tool. The fixed account check also requires both hints, even when editing is authorized.

To repeat only this public metadata check, run `../.venv/bin/python -B -m tests.public_catalog --public-listings` here with network access. Its request guard rejects account headers, cookies, other destinations and any method except `tools/list`. The offline suite below never runs this command.

## Boundaries and controls

The optional OpenRouter field sends a key over the authenticated loopback connection to a tab-specific session. It never edits a shared profile or the server environment. Model discovery uses a dummy value. Only a new, isolated OpenRouter chat process receives the real value in its environment. The app checks the selected provider, model ID and official endpoint before sending a prompt. Forgetting the key closes the old Pi process and restores the launcher profile. A browser extension or another process with local access may still observe secrets. Use a trusted machine.

- The picker lists models Pi knows for the selected profile. Access is checked on use. Known Pi failures map to fixed categories such as authentication, unavailable endpoints, quota and unsupported tools. Provider error bodies are never shown. The offline integration test points Pi's native OpenRouter adapter at a loopback server and checks the synthetic bearer and a 401 rejection.
- Only the local browser with the launch key can start an app session. The WebSocket checks the exact origin and host. Each Pi process receives a separate local capability in its MCP configuration. The bearer used for Google stays on the Python side. The mock's episode controls are private to the process.
- Only a Desktop client explicitly supplied on the command line can start OAuth. The callback uses a short-lived one-time state, browser binding, PKCE and fixed Google endpoints. Google endpoints are fixed. The Google token never passes through the composer or provider profile. The server never follows token or MCP redirects.
- Live calls show the arguments before dispatch. A Google confirmation is bound to the original tool and arguments. The browser only returns a yes/no decision for an outstanding request. Never treat a remembered permission, public listing or model assertion as evidence of a successful account operation.
- Private contents are required in memory to do the task. The participant chooses whether to send them to the selected provider. Tool names and statuses are visible. Approval previews, prompts, replies, extra headers and tool results are absent from outcome files. Treat model/revision IDs and pseudonymous codes as potentially identifying.
- The controller skips ambient provider variables, default Pi directories, project context, arbitrary MCP configuration, user extensions, FastMCP dotenv loading and telemetry. Pi can execute credential commands from the **dedicated** profile. Only use trusted configuration and a trusted machine. Keep it on loopback. Other users with filesystem access to the same account can read its files.

## Recheck locally

Use the existing dependencies. From this directory run the following commands. Browser tests require an already installed Playwright module and Chromium-compatible executable. Adjust `NODE_PATH` and `CHROME` if they live elsewhere. The Python tests use Pi on PATH.

```sh
../.venv/bin/python -B -m unittest discover -s tests -t . -v
node --test tests/reviews.mjs
../.venv/bin/ruff check --no-cache .
../.venv/bin/ruff format --no-cache --check .
export PYTHON="$PWD/../.venv/bin/python"
export NODE_PATH=/opt/homebrew/lib/node_modules
export CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
node tests/browser.cjs
node tests/browser.cjs --fake-google
```

The second browser test inspects the loopback redirect without following it, constructs a local callback and intercepts token exchange and Workspace traffic at the HTTP transport. The provider endpoint is a loopback test server. No test needs sign-in, a download or a paid inference request.

## Build for an independent participant

The Apple Silicon handoff is `dist/tinyworker-macos-arm64.zip`. Extract the whole folder with Archive Utility and open Start.command. The package includes its own guide and a startup recipe for the recipient's agent. The default Pi starts clean, even when a named app profile already exists. Named profiles live outside the extracted folder.

### Rebuild on an Apple Silicon Mac

The build uses existing files only. Supply the root of Pi 1.7.0's npm package and cache the official Apple Silicon Node 24.24.0 archive. The archive URL and SHA-256 are pinned in `portable/fetch.py` and `portable/engine.lock.json`. The builder verifies the archive against the [Node release checksums](https://nodejs.org/dist/v24.24.0/SHASUMS256.txt) and matches its license to the bundled notice before using the executable. CPython 3.13.14 comes from the uv-managed standalone distribution. Python wheels come from the prepared environment. The builder checks wheel RECORD hashes and Mach-O library paths, rewrites the CPython build prefix for relocation and matches the aggregate runtime digest against `portable/engine.lock.json`.

```sh
# Only if the pinned Node archive is missing and downloading it is authorized
../.venv/bin/python -I -B portable/fetch.py --approved macos-arm64
pi_root="/opt/homebrew/lib/node_modules/@earendil-works/pi-coding-agent"
../.venv/bin/python -I -B portable/build.py --pi-root "$pi_root"
../.venv/bin/python -I -B tests/portable_mac.py
```

The last command uses the browser-test variables above. The Python tests and browser driver are owner tools. They are absent from the participant archive. The release check extracts with ditto, relocates to a path with spaces and Unicode and denies the server and its children access to the checkout, home, Homebrew, non-loopback connections and package writes. It runs the actual launcher, checks profile isolation and corrupted-file rejection, then exercises both browser flows. The second flow injects the fake HTTP peers from a separate harness using the bundled interpreter and Pi. The check uses a local archive and does not reproduce browser quarantine. Apple's static assessment rejected the launcher and embedded Python. Until the package can be signed and notarized, the Mac release is experimental.

The tested OS was macOS 26.4.1 on arm64. The highest declared native deployment target is 13.5. That does not establish compatibility across all earlier Macs. Generated archives are ignored by Git. Verify the accompanying SHA-256 value before use. The package contains the [Node license](https://raw.githubusercontent.com/nodejs/node/v24.24.0/LICENSE), [Pi license](https://raw.githubusercontent.com/earendil-works/pi/v1.7.0/LICENSE), dependency notices and Python license files. Review provenance, redistribution requirements and signing before each release.

For a planned runtime upgrade, examine the relevant source and dependency changes before recording a fresh engine lock with `--record-lock`. This writes only the input lock. Build and rerun the checks separately.

### Windows, Linux and Intel Mac

The archive audit checks each target's Python dependency markers against the wheel metadata alongside the file hashes and native library imports.

The [handoff table](HANDOFF.md) lists the packages and the exact level of verification. The inputs in `portable/targets.lock.json` pin the [embedded Windows Python](https://www.python.org/downloads/release/python-31314/), [standalone builds for Linux and Intel Mac](https://github.com/astral-sh/python-build-standalone/releases/tag/20260728), [Node binaries](https://nodejs.org/download/release/v24.24.0/SHASUMS256.txt) and target wheels hosted by PyPI. Local package metadata supplies the pure Python dependencies and the local Pi install supplies the same CLI and providers. The owner fetcher verifies file digests in the ignored build cache. It never installs them. Only run the fetch command when downloads are approved, or omit it when the cache is present.

```sh
python="$PWD/../.venv/bin/python"
"$python" -I -B portable/fetch.py --approved windows-x64 windows-arm64 linux-x64 linux-arm64 macos-x64
"$python" -I -B portable/targets.py --pi-root "$pi_root" windows-x64 windows-arm64 linux-x64 linux-arm64 macos-x64
"$python" -I -B tests/artifacts.py macos-arm64 macos-x64 windows-x64 windows-arm64 linux-x64 linux-arm64
"$python" -I -B tests/portable_mac.py --intel
(cd dist && shasum -a 256 tinyworker-macos-*.zip tinyworker-windows-*.zip tinyworker-linux-*.tar.gz > SHA256SUMS)
```

On Windows the portable launcher uses an isolated embedded interpreter and calls Node directly without invoking a shell for Pi. The temporary profile uses a hard link to an existing, explicitly selected login file to permit Pi to refresh it without requiring Developer Mode. The included PyWin32 files are limited to bindings and metadata. No registry hooks or installation scripts run. Use a single active server per saved profile because hard-link aliases have distinct lock paths. The app uses system libraries for the OS. The Linux archives include the Python and Node executables and expect the normal glibc and C++ runtime libraries on the recipient's machine.

Intel Mac uses a small local adapter in place of FastMCP for practice requests. The pinned cryptography wheel was unavailable for that target and the old universal wheel carried advisories. The builder retains the shared validation, strict field checks, error handling, discovery, episode store and actual handler calls. Only the transport serialization and listener are adapted. The behavioral check compares the full and adapted implementations for all 93 definitions and eight synthetic success and error cases. It does not prove identical behavior on every input. The live Google gateway and Pi integration remain shared.

### Developer source archive

Run `python3 -I -B bundle.py` in this directory for `dist/tinyworker-source.zip`. The source archive requires a separate interpreter and Pi. Both builders copy only explicitly named UI, app, contract and shared mock sources from this project. They extract only the required Pi constants and builders. No full repository copy, account configuration, environment manifest, evaluation content, results, fixtures from other projects or assignment data is involved.

```sh
out=$(mktemp -d)
unzip -q dist/tinyworker-source.zip -d "$out"
TW_APP_ROOT="$out/tinyworker" node tests/browser.cjs
TW_APP_ROOT="$out/tinyworker" node tests/browser.cjs --fake-google
```

The bundle test further disables Python site startup and imports the unpacked modules using only the third-party packages directory. The current validation reused installed dependencies. A clean installation, provider authentication and a live Google call still need approval. Building the archive does not distribute it.

## Decisions and integration work

1. Review future changes in that runtime before rebuilding. Coordinate any contract refresh upstream. The current app intentionally withholds new Google tools.
2. The owner must choose a provider and serving details, confirm the checkpoint IDs, approve costs and data handling, and validate the actual account using the read-only procedure in the participant guide.
3. For independent testing, agree on task count, assignment, matching and order, baseline state, retry protocol and who judges. Decide what counts as partial completion, an unacceptable side effect or an invalid run. Set the denominator and any participant weighting before interpreting rates. Keep participants' task texts and account data out of shared outcome files. Never route human records or restricted evaluation material into training by default.
