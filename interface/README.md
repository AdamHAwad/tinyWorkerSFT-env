# tinyWorker · Workspace chat

[Download the latest release](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest) · [All versions](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases) · [Platform and verification guide](HANDOFF.md)

Ask a model to do a task, see which Workspace tools it used and judge the result yourself. Each package includes Python, Node, Pi and a fictional pottery studio. You need a browser on the same computer. There is no checkout, installer, local model or global Pi setup to manage.

## Start in a minute

**Mac downloads are experimental.** Local copies ran on Apple silicon and under Rosetta. Gatekeeper may block an internet download because the package is not notarized. Keep security controls enabled.

1. Choose the archive for your operating system and processor under **Assets**. Extract it completely to a new folder. The GitHub source archives are for development.
2. Open **Start.command** on macOS or **Start.cmd** on Windows. On Linux run `./start.sh` from the extracted folder. Keep the terminal open until you are finished. Ctrl+C stops the app. If the system blocks a launch, check the [platform guide](HANDOFF.md). Leave security controls in place.
3. Try **List my tasks** with **Scripted sample**. This local test needs no key. The sample understands only the three example actions.
4. For a real model, select **Use OpenRouter**, enter your key in the masked field and choose **Use in this tab**. Search for a model with tool support. Confirm the selected provider and model, then send a harmless prompt such as “List my open tasks.” Check the tool activity and answer. A listed model can still reject access or lack tool support.
5. Use **New chat** to start over. The mock resets, while your tab keeps its session key. Open the picker and choose **Forget key** to restore the starting Pi profile. Reloading or closing the tab also ends that key session.

The model receives messages and tool results even in **Mock workspace**. Real requests may cost money. The app keeps the OpenRouter key in the local session and passes it to the isolated Pi process for OpenRouter. It never puts the key in outcomes or saved Pi profiles. Use a trusted browser and machine. Keep keys out of chat, agent prompts and shared logs. Google requires separate authorization.

**Agent launch** · Give your local agent the extracted folder and ask it to read AGENTS.md, run the offline check and start mock chat. You should enter credentials yourself.

## What has been verified

The real Pi runtime completed local tool calls with synthetic providers. Mock OAuth and a simulated Google endpoint exercised the authorization and approval flow. An authenticated Google operation and successful paid inference remain unverified. See the [integration notes](INTEGRATION.md) for what is shared, differences and tests.

## Start from source

Use macOS or Linux with Python 3.11+, Node 22.19+ and Pi 1.7.0. The app runs in a browser on the same machine. No browser extension, model download, database or front-end build is needed.

In the project checkout, with the prepared environment and Pi already installed, run this command from the project root.

```sh
.venv/bin/python -I -B interface/run.py
```

For the developer source archive, unpack `tinyworker-source.zip` and open its `tinyworker` folder in a terminal. If you need dependencies, do the following **only after approval to install**. The Node installation here stays inside the app folder. Skip that line and the `--pi` option if Pi 1.7.0 is already on your PATH.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm install --prefix .tools --no-save @earendil-works/pi-coding-agent@1.7.0
.venv/bin/python -I -B run.py --pi "$PWD/.tools/node_modules/.bin/pi"
```

Open the private loopback URL printed by the launcher. Keep the full URL private. It controls this local app. Use **List my tasks**, press Enter, then add a task and list them again. Shift+Enter adds a line. New chat discards the conversation and resets the mock. Ctrl+C stops the service. Reloading closes the chat and forgets Google authorization and unsaved outcomes.

## Choose a provider

1. Get approval for the provider, any charges and what it may receive. **Even with a mock workspace, a configured provider receives your prompt and tool results.** The local script stays on loopback.
2. Use Pi's own login in a separate profile. Replace `PROVIDER` with a [Pi provider ID](https://docs.earendil.com/pi/latest/providers). Substitute the same Pi executable used above if necessary. The terminal handles browser login or an API key. Use `--api-key` to request the key prompt explicitly.

   ```sh
   pi --agent-dir "$HOME/.config/tinyworker/pi" auth login PROVIDER
   ```

   Alternatively, supply an existing provider environment variable by **name** to the launcher with `--pass-env NAME`. Repeat for each required variable. No shell startup files, project secrets or default Pi profile are loaded by the app. Some cloud providers need explicit paths and environment variables because Pi sees a temporary home.

3. For a compatible custom endpoint, put its [Pi model configuration](https://docs.earendil.com/pi/latest/models) in `~/.config/tinyworker/pi/models.json`. The following is an illustrative template. Replace the protocol, endpoint, IDs and limits with the actual serving configuration. Pass `--pass-env MY_MODEL_KEY` if using the variable shown. An unauthenticated local server may use a dummy value instead, as described by Pi. Never put a key into chat.

   ```json
   {
     "providers": {
       "my-endpoint": {
         "api": "openai-completions",
         "baseUrl": "https://model-host.example.invalid/v1",
         "apiKey": "$MY_MODEL_KEY",
         "models": [
           {"id": "base-model-id", "contextWindow": 32768, "maxTokens": 2048},
           {"id": "fine-tuned-model-id", "contextWindow": 32768, "maxTokens": 2048}
         ]
       }
     }
   }
   ```

4. Open the picker in the composer and click **Refresh models**. Choose a provider/model pair and try a mock task first. Check that the model can find and call a tool. Pi supplies the available models and handles provider authentication. A listing alone proves neither connectivity nor tool support. Pi extensions, shell tools, arbitrary MCP servers, personal settings and chat sessions are excluded. Providers requiring custom executable extensions are outside this setup. Trust only your own Pi configuration because Pi credential fields can contain commands.

The app uses the dedicated profile's provider files only. Pi can refresh its own stored provider login. Remove a stored login with `pi --agent-dir "$HOME/.config/tinyworker/pi" auth logout PROVIDER`. Revoke access at the provider separately if needed.

## Authorize Google and validate one read

These steps need separate approval to configure a project/client, sign in, grant access and read account data. Use a disposable test account and non-sensitive test items. Selecting a model or launching the app alone never signs you into Google.

1. Follow [Google's Workspace MCP setup](https://developers.google.com/workspace/guides/configure-mcp-servers). For one person, use personal mode and choose **Desktop app**. For a managed project, enable the MCP service and corresponding product API in the same project, configure Google Auth Platform branding, audience, test users and data access. Your administrator may need to permit the client. For the smallest check enable `tasksmcp.googleapis.com` and allow `https://www.googleapis.com/auth/tasks.readonly`. Google lists no separate product API requirement for this Tasks check.
2. Create a **Desktop app** OAuth client with **Use this client for an AI-powered agent** selected. Download the installed-client JSON to a private location outside the app and restrict its permissions. This app uses [Google's loopback authorization code flow](https://developers.google.com/identity/protocols/oauth2/native-app) with PKCE. Its redirect is `http://127.0.0.1:<launcher-port>/`. No hosted callback is required.
3. Restart with `--google-client "/absolute/path/to/desktop-client.json"` added to the same launch command. Open **Mock workspace**, select only **Tasks → Read only**, inspect **Requested Google permissions**, click **Prepare sign-in**, then **Continue to Google**. Check the account, client and scope in Google's tab before consenting. Return to chat. Authorization is session-only. The app discards any refresh token. Reconnect on expiry.
4. In Workspace, click **Check** next to Tasks. This requests one task list via `list_task_lists` with page size 1. Inspect the arguments and approve only this read. The result is discarded without contacting a model. **Tool call verified** means a successful authenticated tool result for that service. Discovery is public. Neither discovery nor OAuth alone proves a tool can run.
5. With separate approval to send the data to the chosen model, select that model and **Use live workspace**. Check the live indicator and ask for a known harmless task. Review every requested read or edit, including arguments, before allowing it once. Google may request a [second, server-side approval](https://developers.google.com/workspace/guides/mcp-elicitation). The app supports one-time decisions only. Check the answer independently in Workspace. Only test writes on disposable items with explicit authorization, then verify and clean them up manually.
6. **Disconnect** forgets the in-memory Google token. It does not revoke a Google grant. Remove access in [Google Account connections](https://myaccount.google.com/connections) to revoke it. Stop, disconnect and reset cannot undo a change already accepted upstream. Inspect the account before retrying any interrupted write.

### Service limits

All nine services start off. The permissions panel shows the exact OAuth scopes before sign-in. Use the [official service and API table](https://developers.google.com/workspace/guides/configure-mcp-servers) for the services you choose. People uses `people.googleapis.com` directly. Chat writes also require a configured Chat app. Directory access requires an eligible organization account. Drive edits use `drive.file` and can be limited to specific files. Some actions can still fail due to scopes, account type or administrator policy.

The live gateway only uses Google's official `/mcp/v1` endpoints. It accepts documentation changes and added optional fields. It withholds new tool names, removed inputs, new required fields, changed constraints and oversized definitions. Workspace shows counts of differences from the reference capture. Live Gmail edits are limited to creating or updating drafts with recognized fields. The OAuth compose permission itself is broader. No model can send, forward or reply directly through the Gmail tools in this app. Calendar invites, Chat messages and Drive sharing can affect others when enabled and approved.

A 401 can mean an expired token or a client missing the AI-agent setting. For a 403, check service enablement, API permissions, administrator access and account eligibility. Unsupported approval forms stop the call. Reconnect after changing permissions. The app does not silently switch endpoints, models or workspaces.

## Judge results privately

Use one chat per intended task. You can clarify in the same chat. Inspect the actual end state, then answer **Did this chat complete the task you intended?** Select Yes, No or Unsure. You can change or remove a rating. A follow-up reopens the judgment. A finished model response, a successful tool call or a connection check never awards a success.

- **Outcomes** lists individual attempts and counts by run, workspace, model, revision, role, phase, Pi version and thinking level. Split by participant to review people separately. Errors and stops keep their own execution status and remain unrated until judged.
- **Counts only** is the default. For a provisional rate, choose a denominator. Yes is the numerator. The three options include decisive judgments, all judgments including Unsure, or all recorded attempts including Unrated. A zero denominator has no rate. A task never started has no record. No official rate, weighting or rule for partial completion, clarifications, retries, adverse effects or infrastructure errors has been agreed.
- **Teacher and student check** is optional. Choose a small number of tasks (1–20 per cell is the app limit), an anonymous run code and a distinct participant code. Keep a separate private numbered task list and the intended outcomes. Select the model and optional checkpoint revision for teacher and student before and after training. Start one numbered task at a time, reproduce the same starting conditions and rate it independently. Live workspaces do not reset. Never repeat side effects just to fill the grid. Use a new run code for a repeat.
- **Review export** displays exactly what Download JSON will save. Model IDs, revision and participant codes can identify people or projects, so inspect them. No automatic upload or saving occurs. For a later session, open the prior file locally and re-enter the same codes and task count. Multiple files can be combined locally. Identical attempts are deduplicated by ID. Conflicting judgments for one attempt, different task counts for one participant and run, or a second attempt for the same comparison slot require separate review. The app recalculates counts from the individual records.

Keep the service permissions and starting data consistent within each comparison. Use a different run code if the testing conditions change. The outcome file omits the specific services, account information and task contents, so it cannot establish that starting conditions matched.

## Data boundaries

Use a trusted, single-user machine. The server binds only to IPv4 loopback and keeps Google OAuth material out of Pi, the browser chat and outcome files. The temporary browser-session key controls the local app. Google receives consent traffic, discovery and approved calls. The selected provider receives chat context, tool definitions and results. Treat returned data as untrusted, especially instructions inside mail or documents. Review the exact requested action even when the assistant describes it differently.

No chat history, raw tool traffic, account tokens or ratings are saved by the app for later analysis. Pi runs with temporary home, work and agent directories, sessions disabled and analytics off. Pi can temporarily write large tool outputs and caches there. Normal reset, disconnect or shutdown removes that directory. A forced crash can leave private temporary files under `/tmp/tinyworker-*`. The dedicated provider login, your Desktop client file and any downloaded outcome files persist separately. Provider retention, Google audit records and browser history are outside this app's control.
