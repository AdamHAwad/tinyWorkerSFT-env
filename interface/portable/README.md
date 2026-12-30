# tinyWorker for Apple Silicon Macs

**Experimental Mac package.** Local extractions passed on Apple silicon. This package is not notarized. macOS may block a browser download, including the launcher and bundled runtimes. If blocked, leave security controls on and use an approved build.

Extract the **whole zip**, then double-click **Start.command**. Keep its Terminal window open while you use chat. The app opens your default browser. Press Ctrl+C in that terminal to stop. No Python, Node, Pi, npm, package install, developer tools or project checkout are needed on the recipient's Mac.

You can give a local agent this request.

> Read AGENTS.md in the extracted tinyWorker folder, run the offline check and start the app in mock mode. Leave the terminal open for me. Do not sign in or install anything.

## Try it offline

From the extracted folder you can also run these commands yourself.

```sh
./Start.command --check
./Start.command
```

The first command checks files, starts a temporary loopback server and verifies an actual Pi tool discovery, Tasks call and response. It exits after the check. The second command starts the chat. To open the link yourself, use `./Start.command --no-open` in a private terminal. Anyone who has that full link can control the local app. Avoid pasting it into chat or a shared log.

Choose **List my tasks** and press Enter. Try adding a task, then list the tasks again. The **Scripted sample** can list tasks, add one and show a calendar example. It uses Pi and a fictional pottery studio. For open-ended requests, choose a configured model. This package includes no model weights or inference service.

**New chat** clears the conversation and resets the fictional workspace. Shift+Enter adds a line. Reloading discards unsaved outcomes and any Google session. Export only outcomes you intend to keep before closing the app.

## Use OpenRouter in this tab

1. Select **Use OpenRouter** below the composer or inside the model picker. Enter your own key in the masked field. Select **Use in this tab**.
2. Choose a model with tool support. Keep **Mock workspace** selected and try “List my open tasks.” Confirm the provider and model before sending. Messages and tool results go to the provider and may incur charges. The picker lists models before authentication is checked.
3. To remove the key, open the picker and choose **Forget key**. Closing or reloading this tab also ends the connection. The app keeps the key in the current session and the isolated Pi process. It does not save the key in a profile, browser storage or outcome file. Use a trusted browser on a private machine. Never paste a key into chat or ask an agent to enter it for you.

To connect real Workspace data, follow the separate Google instructions below.

## Compatibility and trust

- Native Apple Silicon terminal, writable temporary storage, standard macOS utilities and a modern local browser. The highest bundled native build target is macOS 13.5. The package was exercised on macOS 26.4.1. Earlier systems are unverified. Intel Macs, Rosetta terminals, Windows and Linux are unsupported.
- The folder is relocatable and requires no writing inside it. Re-extract with Archive Utility if executables lost their permissions, an integrity check fails or only part of the folder was copied. Keep private files elsewhere. Do not merge with an older copy.
- The app package is not notarized by Apple. A machine's security policy can prevent execution. Verify the sender and the separate SHA-256 digest before trusting it. If macOS blocks it, stop and ask the owner or your administrator for a trusted build. No security settings need to be changed by the launcher.
- `CONTENTS.json` lists runtime versions and file checksums. It catches damaged copies. It cannot authenticate the sender. Third-party notices are included in `notices`, the Python library and individual package metadata.

## Choose a provider or fine-tune

The default launch ignores saved Pi settings and credentials, including named profiles. The terminal steps below are optional. They let you use other Pi providers, stored logins or custom endpoints. Get approval for provider access, charges and data handling before connecting. A configured model can receive your prompts and tool results even with a mock workspace. The scripted sample stays local.

1. In your own terminal in the extracted folder, replace `PROVIDER` with a [Pi provider ID](https://docs.earendil.com/pi/latest/providers). Use an anonymous profile name such as `personal`. Complete any login or API key prompt privately. Add `--api-key` to request the key prompt. Never paste a key into chat or a command argument.

   ```sh
   ./Start.command --profile personal --login PROVIDER
   ./Start.command --profile personal
   ```

   The second command opens a new chat session with that profile. Stop a prior server with Ctrl+C after saving any outcomes. If the matching profile is already open, use **Refresh models** in the picker. To clear a stored login, run `./Start.command --profile personal --logout PROVIDER`. Revoke provider access separately if needed.

2. To use existing environment variables, pass each one by name, for example `./Start.command --pass-env MY_PROVIDER_KEY`. Repeat the switch as needed. Only explicitly named provider variables are forwarded to configured models. Providers with ambient cloud setup may require additional explicit variables or absolute paths. Extensions and arbitrary MCP configuration are disabled.

3. For a custom or fine-tuned model, use [Pi's models.json format](https://docs.earendil.com/pi/latest/models). Run `./Start.command --profile personal --profile-dir` to print the external profile directory. Create that private directory if needed and put your trusted `models.json` there. Replace the sample protocol, endpoint, IDs and limits with those of the serving system. These illustrative values do not point to a working host.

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

   Start with `./Start.command --profile personal --pass-env MY_MODEL_KEY` if using that variable. An unauthenticated local model server may use a dummy key as documented by Pi. Pi credential settings can contain commands, so use only trusted files. The app does not download, host or verify weights.

4. Choose the exact provider and model in the composer. Try a mock task and check that tool discovery and execution succeed. A picker entry alone does not establish connectivity or tool support. Named provider files live under `~/Library/Application Support/tinyWorker/Profiles/NAME/pi`. Only profile provider files are staged for chat. Pi can refresh its stored login.

If authentication fails, check which profile or existing environment variable the launcher used. A double-click launch may have a different environment from a terminal. Stop the server before restarting from a terminal where the variable is already available. Pass only the variable name with `--pass-env`. Keep credentials out of prompts, command arguments and troubleshooting reports. A provider error leaves the task unrated. Check for completed actions before deciding whether to try again.

## Live validation status

The packaged agent path has been exercised with synthetic HTTP peers. Public tool discovery previously returned listings from all nine Google services. No authenticated Google call, provider login or real inference has been verified. The next section describes separate, optional steps. For example, after approval start a named profile with `./Start.command --profile personal --google-client "/absolute/path/to/desktop-client.json"`.
