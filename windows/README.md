# Claude Desktop on GitHub Copilot — Windows

Switch Claude Desktop on Windows between **GitHub Copilot** and your previous third-party configuration with one command. Desktop calls GitHub CLI for credentials at runtime; no token is stored.

This folder is independent of the macOS tooling at the repository root.

## Requirements

- Windows 10/11 with Claude Desktop (Microsoft Store/MSIX or standalone installer)
- Python 3 from python.org on `PATH` (tested with 3.15; the Microsoft Store `python3` alias is not supported)
- GitHub CLI (`gh`) signed in to an account with Copilot access to Claude models
- This checkout in a local folder such as `C:\src\...`, **not** in OneDrive. Desktop runs the helper from here, so keep the checkout and rerun `on` if you move it.

Check your sign-in. If you have several accounts, make the right one active:

```powershell
gh auth status --hostname github.com
gh auth switch --hostname github.com --user USERNAME
```

## Usage

Quit Claude Desktop first: right-click the tray icon and choose **Quit**. Closing the window is not enough. Then run:

```powershell
.\windows\ghcp.ps1 status      # show what is active (default action; read-only)
.\windows\ghcp.ps1 on          # switch Desktop to GitHub Copilot
.\windows\ghcp.ps1 off         # switch back to your previous configuration
.\windows\ghcp.ps1 uninstall   # off + remove the GitHub Copilot entry
.\windows\ghcp.ps1 on --dry-run
```

From `cmd.exe`, or if your PowerShell execution policy blocks scripts, use `windows\ghcp.cmd on|off|status|uninstall`.

Reopen Claude Desktop after each switch. Add `--dry-run` to preview any change. `--gh` and `--python` accept absolute paths when the tools aren't on `PATH`.

> [!IMPORTANT]
> To switch between `on` and `off`, fully quit Desktop, run the command, then start Desktop again from the Start menu. The tray icon's **Restart** option does not work for this, and the script refuses to run while Desktop is open.

## What it changes

Only `%LOCALAPPDATA%\Claude-3p`: the `configLibrary` folder Desktop reads for third-party mode, plus Desktop's mode switch next to it.

| File | Purpose |
| --- | --- |
| `<uuid>.json` | GitHub Copilot gateway config rendered from [`config/ghcp.json`](config/ghcp.json) with absolute `gh.exe` and `python.exe` paths |
| `_meta.json` | Adds one **GitHub Copilot** entry and sets `appliedId`; other entries are kept as they are |
| `.ghcp-state.json` | Records the entry this tool owns and the selection `off` restores |
| `..\claude_desktop_config.json` | Sets `deploymentMode` to `"3p"` so Desktop starts in third-party mode. Other keys are preserved, and `off` restores the previous value (for example `"1p"`, the Claude account) |

If you switch Desktop back to your Claude account from inside the app, it writes `deploymentMode: "1p"`. `status` then reports *SELECTED, but Desktop starts in first-party mode*; run `on` again.

- `on` records whatever was active at that moment (for example your `Default` gateway) and selects GitHub Copilot. The first `on` makes a full sibling backup, `configLibrary.backup-<UTC>`.
- `off` reselects the recorded entry. If you already picked another entry in Desktop, `off` leaves it alone. If the recorded entry no longer exists, nothing is selected and you are told to choose one in Desktop.
- `uninstall` backs up the folder, then removes only the files this tool created.
- Your first-party `%LOCALAPPDATA%\Claude` profile, `claude_desktop_config.json`, and `~\.claude` settings are never touched.

### Safety checks

- Refuses while Claude Desktop is running. Desktop is identified by its install path (`WindowsApps\Claude_*\app\claude.exe` or `AnthropicClaude\app-*\claude.exe`), so a running Claude Code CLI (`claude.exe`) does not block.
- Refuses when managed policy exists under `HKLM` or `HKCU\SOFTWARE\Policies\Claude`, because managed settings override the local library.
- Refuses symlinks and junctions, invalid state, or a concurrent run (`.ghcp.lock`).

## How it works

- **Inference:** Desktop runs `gh.exe auth token --hostname github.com` and sends the token as a bearer token to `https://api.githubcopilot.com`.
- **GitHub MCP (web search):** Desktop runs `python.exe -B windows\bin\ghcp-mcp-headers.py <gh.exe>`, which prints `{"Authorization": "Bearer ..."}`.
- **Models:** Opus 5.5, Sonnet 5.5, Haiku 5.5, Sonnet 5, and Haiku 4.5, with effort controls on the 5.5 models. See the root [guide](../docs/guide.md#models).

## Troubleshooting

- **"Claude Desktop is running"**: quit from the tray icon, or end the `claude.exe` processes under `WindowsApps\Claude_*` in Task Manager. **Restart** in the tray menu does not count: Desktop must be fully quit while the command runs.
- **Stale lock**: if a run was interrupted, delete `%LOCALAPPDATA%\Claude-3p\configLibrary\.ghcp.lock`.
- **Desktop logs**: `%LOCALAPPDATA%\Claude-3p\logs\main.log` (gateway activation, `custom3p-mcp connected ... headers-helper`).
- **Recover manually**: copy back the latest `%LOCALAPPDATA%\Claude-3p\configLibrary.backup-<UTC>` folder while Desktop is closed.

## Development

```powershell
python -B -m unittest discover -s windows/tests -v
```

Tests are hermetic: a temporary `LOCALAPPDATA`, a fake `gh`, and mocked process and registry checks. A guard refuses the real `%LOCALAPPDATA%\Claude-3p`.
