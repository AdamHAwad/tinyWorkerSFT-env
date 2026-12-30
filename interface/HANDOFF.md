# Download tinyWorker

**Mac downloads are experimental.** The packages ran after local extraction. Apple's static assessment rejected the unsigned launcher and bundled Python on the build Mac. An internet download can trigger Gatekeeper and prevent launch. The app is not notarized. Leave security controls enabled. If blocked, use an approved build or the developer instructions on a prepared machine.

Each release has six self-contained packages. Choose one for the computer that will run the app. [Browse every version on GitHub](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases). The links below go to the latest release. The GitHub source archives require a development setup.

| Computer | Download | Offline check after extraction | Verification |
| --- | --- | --- | --- |
| Apple Silicon Mac | [macOS arm64](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/tinyworker-macos-arm64.zip) | `./Start.command --check` | Launched on macOS 26.4.1 |
| Intel Mac | [macOS x64](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/tinyworker-macos-x64.zip) | `./Start.command --check` | Launched through Rosetta on Apple Silicon |
| Windows 11 on Intel or AMD | [Windows x64](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/tinyworker-windows-x64.zip) | `.\Start.cmd --check` | Archive, CPU type and DLL imports checked |
| Windows 11 on Arm | [Windows ARM64](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/tinyworker-windows-arm64.zip) | `.\Start.cmd --check` | Archive, CPU type and DLL imports checked |
| Linux on Intel or AMD | [Linux x64](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/tinyworker-linux-x64.tar.gz) | `./start.sh --check` | Archive, CPU type and shared libraries checked |
| Linux on Arm | [Linux ARM64](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/tinyworker-linux-arm64.tar.gz) | `./start.sh --check` | Archive, CPU type and shared libraries checked |

## Verify and open

1. Download **SHA256SUMS** from the same release. In the download directory, compute the hash of the archive. Use `shasum -a 256 FILENAME` on macOS, `Get-FileHash -Algorithm SHA256 .\FILENAME` in Windows PowerShell or `sha256sum FILENAME` on Linux. Compare with the matching line in [the checksums for the latest release](https://github.com/AdamHAwad/tinyWorkerSFT-env/releases/latest/download/SHA256SUMS) if using the latest version. A mismatch means stop and check your download.
2. Extract the entire package to a new local directory. Use Archive Utility on Mac, **Extract All** on Windows and `tar -xzf FILENAME` on Linux. Do not combine files from different releases.
3. Open the extracted `tinyworker` folder. Run the offline check in the table, or ask your agent to follow the included AGENTS.md. The app verifies the extracted files and runs a scripted Pi tool call without a provider or Google account.
4. Double-click **Start.command** or **Start.cmd**, or run `./start.sh` on Linux. A tab opens in your browser. If the browser does not open, use the private link printed in your terminal. Anyone who can access that link on this machine can control the app. Keep it out of shared messages and logs.
5. Try **List my tasks**. To use your own model, select **Use OpenRouter** and enter the key yourself in the masked field. Choose **Use in this tab**, pick a model that supports tools and confirm the first request. The default Workspace is fictional. OpenRouter receives messages and tool results and may charge for requests. Google access requires [separate setup and consent](README.md#authorize-google-and-validate-one-read).
6. To finish, select **Forget key** in the picker or close the tab. Press Ctrl+C in the app terminal. Use the launcher's `--version` option to identify an older copy. For an update, extract a new release separately.

## Limits

- A modern local browser and writable temporary storage are required. Windows and Linux need a first run on the target computer. The app has no installer or package-level signature. The Mac release is not notarized. Do not lower security settings to run a blocked file.
- Native Mac components target macOS 13.5 or later. Earlier releases have not been exercised. The Intel Mac mock uses a smaller HTTP adapter with the shared handlers and validation. The other targets use FastMCP. The Google gateway is common to all packages.
- On Windows check **Settings → System → About → System type**. Use a short extraction path. Optional named Pi logins require a local NTFS profile and one active server per profile. Temporary paths can include a Windows username, which Pi can include in model context.
- Linux targets glibc 2.28+, libstdc++ with GLIBCXX 3.4.21+, and standard desktop utilities. Alpine/musl, 32-bit devices, phones and tablets are outside these targets.
- A successful offline check verifies local tool use. It cannot verify credentials, a remote model's tool support or a Google account. See [the integration notes](INTEGRATION.md) for the exact differences and [release preparation](RELEASING.md) for maintainer instructions.
