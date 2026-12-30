# Start tinyWorker for the participant

This extracted folder is the whole application for an Apple Silicon Mac. It includes its own Python, Node, Pi and Workspace runtime. No package manager, checkout, model download or global configuration is needed.

1. Work in this folder. If starting from a zip, extract the entire archive with macOS Archive Utility. Keep the folder together.
2. Run `./Start.command --check` in a native arm64 terminal. This verifies the packaged files and exercises the bundled Pi through a local scripted chat. Report any error. A failed check does not authorize a software install, OS security override, sign-in or fallback to a system runtime.
3. On success, run `/usr/bin/open "$PWD/Start.command"` to start it in the participant's Terminal. This keeps the app running after your command returns. Alternatively run `./Start.command` in a persistent foreground terminal and wait for the running message. Use one method only. A private browser tab opens automatically.
4. Tell the participant to try **List my tasks** and use Ctrl+C in the terminal to stop. If you only requested the Finder launch, report that and distinguish it from seeing the UI. The default is a clean profile and a fictional workspace.

Keep the private launch link, any credentials and the conversation out of agent messages and logs. The participant can choose Use OpenRouter in the model picker and enter their own key privately. Never ask them to share a key with an agent. Google consent is separate. See the included README for named profiles, custom models, Google access and troubleshooting. Starting the app alone never requires connecting these services.
