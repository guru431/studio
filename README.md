<p align="center">
  <img src="app/static/icons/icon.svg" alt="" width="72" height="72">
</p>

<h1 align="center">Studio</h1>

<p align="center">
  <strong>A self-hosted AI workspace for documents, media and code.</strong><br>
  Turn a meeting into minutes, check a translation against a scan or review an agent’s changes from your phone.
</p>

<p align="center">
  <strong>English</strong> · <a href="README.ru.md">Русский</a><br>
  <a href="#features">Features</a> · <a href="#screenshots">Screenshots</a> ·
  <a href="#getting-started">Getting started</a> · <a href="#documentation">Documentation</a>
</p>

[![Studio Photos with four lighthouse posters for the Amber Bay guide](docs/screenshots/images.png)](docs/screenshots/images.png)

*Four covers for a fictional walking guide. Follow the project through [scanning](docs/screenshots/ocr.png), [chat](docs/screenshots/chat.png), [translation](docs/screenshots/translation.png) and [coding](docs/screenshots/agents.png). All screenshots show the running app with synthetic data.*

Studio runs on your server. Use the **srvllm gateway**, **OpenAI-compatible APIs** or compatible **MCP tools** for the tasks each connection supports. The optional [Studio Agent bridge](agent/README.md) connects your Windows, macOS and Linux computers. Install Studio as a PWA to pick up a conversation, check a job or answer an agent's question from your phone.

Open **Help** from your avatar to search 32 topics in English or Russian and enlarge screenshots of individual controls. Administrators also get a setup guide. [Preview Help](docs/screenshots/help.png) · [Browse all 44 screenshots](docs/screenshots/README.md)

## Features

### Projects and chat

- Keep instructions, conversations, files and results together. Import folders, search by name or indexed content, preview documents in tabs and download a folder or project as ZIP. Set a retention period for individual files, keep permanent copies and recover deleted files and folders from **Project trash** for 14 days.
- Invite viewers or editors, preview what they will see and set an expiry. Editors use their own model connections. Personal memory, credentials and protected conversations stay private.
- Attach up to **10 files** per message, including images, PDFs, Office documents, books, email, subtitles and code. Use OCR on scanned PDFs. For long documents and knowledge bases, follow the quoted passage back to its source.
- Stream answers with Markdown, code and tables. Compare variants, branch a conversation, quote a passage or queue a follow-up. Server-routed answers can finish after you close the page. Compatible endpoints also support direct browser chat.
- Search the web with DDGS, read pages and check YouTube captions against sources. Connect MCP servers, approve tool calls, save reusable skills and check context usage. Export to **PDF or Markdown**, or download the chat and its files together as a **ZIP**.

### Quick actions and document tools

A new chat offers **106 actions in 16 groups**. Search by task or file type, attach a file to see matching actions or filter by **Available now**. In an existing chat, open **+ → Built-in tools**. You can also run document operations without a model from **My files**.

| Start with | What you can do |
| --- | --- |
| Two document versions | Compare the text and download a Word file with changes to accept or reject. |
| Notes or a transcript | Fill a DOCX template, extract decisions or turn headings into PowerPoint slides. |
| A spreadsheet | Summarize selected columns, chart groups or merge rows into a Word template. |
| An email or archive | Read EML or MSG, extract attachments and save the folder structure in a project. |
| A knowledge base | Check up to 12 documents for eight phrases, spot omissions and read matching lines in context. Find related mentions and export meetings or deadlines to XLSX or PDF. |
| Work notes | Prepare for meetings using earlier decisions, compare letter revisions, assemble a trip pack, set reminders and receive daily news digests. |
| A video or subtitle file | Check subtitle timing, translate SRT or VTT and dub a clip line by line in the background. Download the MP4 and both subtitle tracks. |
| A folder of files | Search by pattern, write text, package selected files as a ZIP and retrieve job results. |

Other tools include book conversion, public catalogs, exchange rates, a business calendar and read-only MTS Business queries. Availability depends on server configuration, account permissions and connected services.

### Remote coding

Use **Claude Code, Codex, OpenCode, DeepSeek Harness, Antigravity CLI** and **Pi Coding Agent** through one bridge. The available models, permissions and session features depend on each installation.

- Resume supported external sessions from your terminal or editor, or start a chat in a new tab. Inspect commands, diffs, test results and child sessions, including Antigravity subtasks. Answer permission prompts and queue work while the agent runs. Closing the browser leaves the task running on the computer.
- Start with **seven built-in skills**, including a project audit, a functional check and **Update README and agent rules**. Preview the instructions, edit them before sending or customize the buttons under **Settings → Skills**.
- Search project files and chat history, edit text, preview Markdown, images, PDFs and Office files, and compare conflicting edits. Download a **PDF** of the current text, including unsaved edits. The bridge opens text files up to **50 MiB**, with paged read-only viewing above **2 MiB**.
- Inspect Git diffs, branches, remotes and unpushed commits. Start a task in a separate worktree. Commit, push and deploy buttons send instructions to the current agent under its project permissions.
- [Share a project](docs/architecture/project-collaboration.md) with a collaborator or viewer. Collaborators can run agents with the computer owner’s connections. Compare copies across computers, sync changes after successful runs and reconnect a moved mirror folder. Desktop control is optional and enabled locally.

**[Studio CLI](agent/README.md#studio-cli)** is a separate option. The computer owner chooses whether to install its private Claude Code and Python runtime. Administrators select the Anthropic Messages endpoint, model, key and context limits in Studio. They can grant access to one group in addition to administrators. The profile and history are separate from personal Claude Code sessions.

The optional [Android bridge](agent-android/README.md) is a test release for Android 11 and later. Its built-in Studio CLI works with selected apps, folders and media. Use Phone control for device tasks. Add or remove [folder projects](agent-android/README.md#проекты-телефона) in Studio and confirm on your phone. Screen control, personal data and system mode require separate permissions. To use Studio on a phone as a client, open the PWA.

### Recognition and translation

- **Sound** accepts recordings and videos up to **1 GiB and 4 hours**. Record a meeting, rename speakers, correct a transcript and jump from a line to the recording. Speaker labels and timestamps depend on the model. Export TXT, DOCX or SRT, or ask Chat to extract decisions.
- **Scans** combines document photos or reads a PDF page range, up to **50 pages and 20 MiB** per upload. Compare OCR with the original, edit the text and export a searchable PDF. PDF tools can merge, split, rotate, compress or extract pages and separate two-page spreads.
- **Translation** handles text, photos, documents, ebooks, email and subtitles. Compare paragraphs side by side or download a bilingual DOCX. Keep the layout of supported DOCX, XLSX, XLSM, PPTX and text PDFs. Export timed subtitles in one or two languages. You can also save a photo with translated text over the original.

### Generation and media

- **Photos** supports text prompts, reference images, masked edits, presets and batches of two to four variants. Compare versions with a slider or send a result to Video.
- **Video** animates a still image. Wan supports 1–30 seconds at 480p, 576p or 720p with interpolation up to 32 fps. H3 produces five-second clips at 768p and 24 fps. For longer videos, confirm a **6–600 second sequence** of short generations. Each continues from the last frame. Completed footage survives cancellation or failure.
- **Audio** turns text into speech with Qwen3-TTS, F5-TTS or a compatible external service. Choose a voice, listen as each phrase finishes and download one MP3 or export at a different speed and format. Dictate a prompt or have Studio read an answer aloud.
- **Media** queues videos and playlists, tracks each download and lets you resume interrupted work. Preview files, trim or combine clips, mix audio, add subtitles, extract frames and save conversion presets.
- Downloads and edited files share **50 GiB per account** in **My files → Media**. Select folders for the editor or a ZIP, send a result to a project, a connected computer or transcription, and upload to Yandex Disk when enabled.

### Connections, privacy and sharing

- Configure personal or group model and MCP connections. Compatible MCP tools appear beside API models in Generation, Recognition and Translation. Coding agents use separate project MCP settings.
- Connect one or more [Open WebUI](docs/architecture/open-webui.md) accounts to browse folders, continue chats and respond to tool requests. The conversations stay in Open WebUI.
- [Cleaner](docs/guide.ru.md#cleaner-чат-и-перевод-с-очисткой-данных) can redact chat or translation text before an external request and restore values in the reply. In **Redaction**, compare the original and masked text, adjust replacements and restore a reply copied back from another app. External services receive the content you send them.
- Once a protected MCP source is used, that conversation and its branches permanently block Internet access, sharing, exports and external transfers.
- Use invitations, [Active Directory](docs/architecture/ldap.md), email codes or TOTP, and lock selected sections with a PIN, password or passkey. Studio encrypts connection credentials and leaves prompts, file names and document contents out of service logs.
- Share a read-only snapshot with a **four-digit PIN**, expiry and revocation. Project file and folder links have separate controls for audience, password, expiry and download count.
- Search across your history, manage background work and receive Web Push or ntfy alerts with quiet hours. Emergency sign-out revokes sessions, links and notifications and can disconnect computers.

Switch between English and Russian at sign-in or under **Settings → Appearance**. Choose a theme, feed width, text size, scale and mobile tabs. The bridge follows the system language and supports `STUDIO_AGENT_LANG=ru|en`.

## Screenshots

Open any image at full size. The [full gallery](docs/screenshots/README.md) includes English and Russian captures, appearance and directory settings, and instructions for reproducing the screenshots.

| **Project chat** | **Project files** |
| --- | --- |
| [![A scan attached to a question and a table comparing three walks](docs/screenshots/chat.png)](docs/screenshots/chat.png) | [![CSV and Markdown tabs, search and a preview of the guide](docs/screenshots/project-files.png)](docs/screenshots/project-files.png) |
| **Quick actions** | **Agent sessions** |
| [![Search and groups of actions in a new project chat](docs/screenshots/actions.png)](docs/screenshots/actions.png) | [![Six local assistants and recent sessions on a connected computer](docs/screenshots/sessions.png)](docs/screenshots/sessions.png) |
| **Coding agent** | **Agent skills** |
| [![Claude Code reads the trail list, edits a filter and runs tests](docs/screenshots/agents.png)](docs/screenshots/agents.png) | [![Seven default skills in a new Codex tab](docs/screenshots/skills.png)](docs/screenshots/skills.png) |
| **Scans and OCR** | **Side-by-side translation** |
| [![The original page beside recognized headings and a table](docs/screenshots/ocr.png)](docs/screenshots/ocr.png) | [![The French text and its translation aligned by paragraph](docs/screenshots/translation.png)](docs/screenshots/translation.png) |
| **Meeting transcript** | **Redaction** |
| [![Two speakers, timestamps, editing and export to a project chat](docs/screenshots/sound.png)](docs/screenshots/sound.png) | [![An email address replaced by a placeholder and restored in the reply](docs/screenshots/redaction.png)](docs/screenshots/redaction.png) |
| **Media editor** | **Files on the computer** |
| [![Batch conversion and options for sending the results to a PC or a project](docs/screenshots/media.png)](docs/screenshots/media.png) | [![Repository tree, rendered README and Python example](docs/screenshots/files.png)](docs/screenshots/files.png) |
| **My files** | **Illustrated help** |
| [![Project folder with imports, retention and sharing controls](docs/screenshots/my-files.png)](docs/screenshots/my-files.png) | [![Help search and an OCR example with the original page](docs/screenshots/help.png)](docs/screenshots/help.png) |

<p align="center">
  <a href="docs/screenshots/chat-mobile.png"><img src="docs/screenshots/chat-mobile.png" alt="Mobile chat" width="240"></a>
  <a href="docs/screenshots/images-mobile.png"><img src="docs/screenshots/images-mobile.png" alt="Mobile photos" width="240"></a>
  <a href="docs/screenshots/agents-mobile.png"><img src="docs/screenshots/agents-mobile.png" alt="Mobile agent" width="240"></a>
</p>

## Getting started

You can [capture the demo](docs/screenshots/README.md) locally without model credentials. For your own server, configure the application and the model services separately.

| Component | Requirement |
| --- | --- |
| Server | Linux, Docker Compose and systemd. The supplied production profile also uses an Apache HTTPS reverse proxy |
| Data | Local disk for SQLite. The supplied Docker profile expects a mounted CIFS share for media |
| Models | srvllm gateway for the complete local media/OCR workflow. OpenAI-compatible endpoints for supported individual tasks |
| Coding agents | Studio Agent on Windows, macOS or Linux with a configured local assistant or [Studio CLI](agent/README.md#studio-cli) |
| Optional services | Exa for page reading and fallback search, Web Push or an HTTPS ntfy server for notifications, Cleaner for data cleaning, Active Directory for domain sign-in |
| Deployment workstation | Windows with Git Bash, the project `.venv` and `powershell.exe` (builds the bridge EXE), plus a Mac reachable over SSH to build the macOS PKG |

1. Clone the repository with `git clone https://github.com/guru431/studio.git`.
2. Follow the [Docker deployment guide](docs/architecture/deploy-docker.md) to configure hosts, media mounts, Apache and the ignored `deploy/local-profile.sh`.
3. Provide a persistent `STUDIO_DATA_KEY` and initial administrator credentials using the deployment secret flow described in [publication and local installation](docs/publication.md). Back up the data key alongside the data.
4. Deploy a committed revision with `bash deploy/deploy.sh`. The `--new-secret` and `--create-admin` options provision the key and first account.
5. Sign in, allow the inference servers under Administration, then add connections and select models for the sections you want. Add the Windows, macOS or Linux bridge from Agents if you want remote coding.

The supplied deployment scripts target a managed installation with SSH, shared media storage and a separate HTTPS proxy. They require a local profile. Provision your inference gateway separately. Addresses and paths in tracked examples are placeholders.

Chat PDF export uses the bundled `deploy/md2pdf.py`. Deployment verifies its SHA-256 against `deploy/md2pdf.sha256` before contacting any host. [Converter requirements](docs/publication.md#конвертер-pdf)

### Development

The frontend uses native ES modules and bundled libraries. It runs **without a frontend build or CDN**.

The server core requires Rust 1.85+ and a system linker. On Windows, run these commands from the repository root.

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python app/studio_native/build.py
.venv\Scripts\python -m pytest -q
```

Build the Rust extension before the first run from Git and after changing its source. The fast suite uses that extension with isolated databases and fake backends. Browser, PowerShell and live-model acceptance checks are separate. See the [test contract](docs/architecture/testing.md).

With Edge or Chromium installed, capture the gallery and in-app Help illustrations in both languages on the local test server.

```powershell
.venv\Scripts\python tools/capture_screenshots.py
```

### Batch clients

Run image batches with [PowerShell](client/studio-batch.ps1) or [Python](client/studio-batch.py) and video batches with [PowerShell](client/studio-video.ps1) or [Python](client/studio-video.py). These clients call the gateway directly. The Python versions use only the standard library and run on Linux, macOS and Windows.

Set `STUDIO_GATEWAY_URL` and `STUDIO_GATEWAY_TOKEN` locally. Use `--list-models` (`-ListModels` in PowerShell) to read the gateway catalog and pass an exact ID with `--model` (`-Model`).

## Architecture

```mermaid
flowchart LR
    UI["Browser / installed PWA"] --> HTTPS["Apache HTTPS proxy"]
    HTTPS --> NGINX["Restricted nginx ingress"]
    NGINX -->|Unix socket| APP["FastAPI application"]
    APP --> CORE["Rust / PyO3 · document, chat and media processing"]
    APP --> DB[("Local SQLite")]
    APP --> MEDIA[("Media storage")]
    APP --> MODELS["srvllm / allowed model services"]
    APP <-->|REST + socket.io| OWUI["Open WebUI servers"]
    APP <-->|WebSocket| BRIDGE["Windows / macOS / Linux bridge"]
    APP <-->|WebSocket| ANDROID["Android bridge · experimental"]
    BRIDGE --> CLI["Local coding agents"]
    BRIDGE --> STUDIOCLI["Optional Studio CLI"]
    BRIDGE --> PROJECTS["Local projects, files and Git"]
```

FastAPI handles access, I/O and service connections. A [Rust extension](app/studio_native/) processes chat history, documents, tables, media metadata and bridge events. Studio uses SQLite/FTS5 and encrypted credentials. The Docker profile runs a separate media worker for downloads, conversion and Office previews. The image includes ffmpeg, yt-dlp, LibreOffice and Chromium. The Windows/macOS/Linux bridge is part of this repository under [agent/](agent/).

## Documentation

| Read this | For |
| --- | --- |
| [Русское описание](README.ru.md) | The complete project overview in Russian |
| [User guide (Russian)](docs/guide.ru.md) | Detailed workflows, limits, settings and troubleshooting |
| [Screenshot gallery](docs/screenshots/README.md) | Desktop/mobile captures and reproduction |
| [Architecture index](docs/architecture/README.md) | Current behavior by subsystem |
| [Docker deployment](docs/architecture/deploy-docker.md) | Installation, backups, migration and rollback |
| [Publication and local profile](docs/publication.md) | Public examples, private configuration and secret handling |
| [Windows/macOS/Linux bridge](agent/README.md) | Installation, accounts, access and compatibility |
| [Android bridge](agent-android/README.md) | Test release, permissions and device capabilities |
| [Tests](docs/architecture/testing.md) | Fast, integration and live acceptance suites |
| [Glossary](docs/glossary.md) | UI names and section terminology |
