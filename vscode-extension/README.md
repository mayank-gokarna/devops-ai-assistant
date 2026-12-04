# DevOps AI Assistant — Copilot bridge (VS Code extension)

Opens the DevOps AI Assistant inside VS Code and lets it use your **GitHub Copilot** models through
the VS Code Language Model API, so no Anthropic/OpenAI API key is needed.

## Commands
- **DevOps AI: Open Assistant**: opens the app in VS Code's Simple Browser (offers to start the server). Also on the status bar.
- **DevOps AI: Start Server**: runs the backend in a VS Code terminal.
- **DevOps AI: Authorize Copilot Access**: triggers VS Code's one-time consent prompt.
- **DevOps AI: List Copilot Models**: shows the available models and copies the name you pick.
- **DevOps AI: Restart Copilot Bridge**

## How it works
The extension listens on `127.0.0.1:47821` (configurable). It requires a random token written to
`~/.devops-ai/bridge.json`, and rejects requests from web pages. The backend's `vscode_lm` provider
reads that file and sends chat and tool-calling requests, which the extension forwards to
`vscode.lm` (Copilot). The tools themselves still run in the backend and stay read-only.
