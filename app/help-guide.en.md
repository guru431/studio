# start
## start Getting started

Open **Projects** to ask about a document. Choose **Agents** to work on files on your computer. On a phone, use **More** to reach sections outside the bottom bar.

### Ask your first question about a file

1. In **Projects**, choose **No project** for a one-off question or create a project for related material. Select **New chat** or **+** in the tab strip.
2. Choose a model below the input box. Use **+** beside the text to attach a document. On a computer you can also drop it into the box.
3. Try “Compare the walks in this table. Which ones take an hour or less? Include the distance and duration of each.” Select **Send**.
4. Check the answer against the document. Select one row and choose **Quote** to ask a follow-up about it.

::image chat Choose the model, Internet access, role and tools below your message. Look for attachments and the microphone on the right.

### Where to go next

- **Quick actions** in an empty chat find tools by task or file type. Comparing documents and creating a ZIP only require the files.
- **Recognition** turns recordings and scans into text. Use **Generation** to create photos, video and speech. Open **Media** for editing.
- **In progress** shows running jobs and requests for your input. The folder icon opens **My files**.
- If a model is missing, open **Settings** from your avatar and select the section. Ask an administrator for access to shared connections.

Use **Search help** in **Help topics** to find articles by a word or file type such as `SRT`. Select an illustration to open it at full size.

# work
## chat Conversations and replies

### Set up a reply

Choose a model below the input box. Available **Response parameters** depend on the connection. Lower temperatures usually produce less variation. Some models also offer reasoning effort, token budget, `top_p`, `top_k` or `min_p`. Reset an individual field to restore its default.

Attach up to 10 files. Paste a screenshot, drop a document or pick a project file. Check OCR results for scanned PDFs. Studio may send only relevant excerpts from large documents. Select an image thumbnail to inspect the original.

### While the model works

The status bar above the input shows progress, plan steps, tool calls, sources, files and a context gauge. On small screens look under **⋯**. Answer a question using a suggested choice or your own words, or skip it. Review arguments before approving a tool.

Open **Conversation files** to find attachments and tool results. **Statistics** shows replies, tokens and time per model over the last 31 days. A dash means the service did not report a value.

Queue up to five text messages with **After the answer**. Edit or remove them before submission. After a connection failure, check the status before resuming the queue. Server-generated replies continue after you close the page. A direct browser connection requires an open tab. Unsent messages in the queue belong to the page.

### Try a different question

- Regenerate a reply and compare the alternatives. Check the sources for each version.
- Right-click or hold your message and choose **Branch before this message**. A new conversation contains the earlier history. Your prompt and attachments return to the input for editing. The original conversation stays intact. Branching is unavailable through Cleaner.
- Editing and resending a prompt replaces it and removes everything that followed. Deleting the prompt removes its answer and keeps later turns.
- Use **Open** on a completed HTML or SVG code block to preview it in a separate window. This option is disabled for protected conversations.

### Manage a long conversation

Select the context gauge to inspect estimated usage, token counts and speed. **Compact now** gives the model a summary of earlier exchanges. **New conversation with a summary** puts a draft summary in a fresh chat. Verify figures, constraints and decisions before sending.

## projects Project files and access

Use **New project** to group conversations. Name it and set shared instructions in project settings. Star the project to keep it near the top. Open separate tabs for drafting and reviewing. Select **Chat** to return to them from **Files**.

### Prepare your material

1. In **Files**, create a folder, upload individual documents or choose **Import folder**. The browser sends the files with their paths. It may omit empty subfolders.
2. Search by part of a name. For full-text search, enable **Index file contents** and wait for processing.
3. Select a file to preview it. Open related documents in adjacent tabs. Attach the relevant material in chat when asking a question about it.

::image project-files The search field sits above the file tree. Switch between the spreadsheet and the guide using the tabs.

### Invite a colleague

Select **Access** in a named project. Enter a login or email address, select a role and an expiration date, then preview access. Viewers can read existing and future conversations and files shared with the project. Editors can also change files and start their own conversations using their own connections. Memory, keys, protected conversations and No project remain private.

Change a role or revoke access in the same window. Members can leave. If your role changes to viewer, you can move your own chat to No project. Folders on a connected computer use the permissions described under Agents.

## skills Roles, skills and memory

### Give standing instructions

Open **Roles** under **Settings → Projects**. Create a role such as “Editor” with instructions to flag unverified claims. Choose it from the role control below the message. Use project instructions for rules specific to a workspace. Use the connection profile for model defaults.

**Memory** lets Studio reuse personal notes across chats. It starts off. Enable it in Projects settings, review the entries and delete anything you no longer need. Changes made by the model appear in the conversation. Consider which details the selected models may receive.

### Repeat a task

1. Under **Settings → Skills**, create a skill, give it a short name and write the instructions. Choose where to use it.
2. Type `/` at the beginning of a message and part of the name. Select a skill, then add task details below its label. Remove the label to cancel.
3. For long tasks in Projects, enable **In parts**. The model can use separate requests for subtasks. Open the parts indicator above the message to inspect progress.

In Agents the menu also includes skills from the project folder. Buttons in an empty chat send the task immediately. To customize the instructions first, select the information icon and **Insert into prompt**. Reorder buttons in your library or add the default skills back.

::image skills A new agent tab offers ready-made checks. Use the icon on the right to read a skill first.

## knowledge Knowledge bases and sources

### Work notes

Start a conversation in Projects and choose **Work notes** in quick actions. Add a meeting with participants,
topic and date. Choose **Find material** and narrow the sources and dates if needed. Review the documents
and connections. Use **Add to chat draft** and check the model and recipients before sending.

For a trip, add the location, rider and checklist. Confirm items, attach documents or explain exceptions.
Choose **Download ZIP** after completing the checks. Add a due date and reminder to a task.
Create a **Daily news** record, add public pages or RSS feeds, set the hour and choose **Active**.

### Ask about several documents

1. Open **Settings → Projects → Knowledge bases**, create a collection and add documents. An administrator grants access to shared collections.
2. Select **Knowledge** in a chat and choose the relevant bases. Ask a focused question such as “Which deadlines appear in the April minutes? Include a document and page for each.”
3. In **Sources** under the answer, select a passage. Choose **Full document** to check the surrounding text. Spreadsheets show the original sheet and row. Recently indexed PDFs include page numbers.

The model receives relevant excerpts. If an answer is missing, check that the scan has readable text and narrow the file name, dates or query. Built-in tools can find mentions and people mentioned together without asking a model to summarize them.

### Check documents

In knowledge base settings, select **Check documents**. Choose up to 12 files and enter up to eight phrases, one per line. Select **Check** to see how many lines contain each phrase. Filter for **Only documents missing phrases**. Select a count and turn on **Include surrounding lines** to read the context. Matching ignores case, leaves masked fields hidden and runs without a model.

### Track an assignment

Choose **Next 7 days** for open tasks due this week starting today or **Overdue** for missed deadlines. Run the search. For meetings, you can select the last 7 or 30 days.

Under **Knowledge base**, choose meetings or deadlines. Filter by period, assignee and status. Limit matches to the assignment line to avoid unrelated text. Mark an item complete or reopen it. Personal marks are private. Administrators manage shared marks. Excel and PDF downloads contain the first page of the filtered results, up to 100 rows.

In an XLSX document, open the Excel filters and marks, select a sheet and header row, then specify a range such as `C:N`. Check results by source row.

Remove secrets before uploading. Studio hides recognized password fields, but free text may still contain sensitive details. Original downloads may be unavailable for these files. Select a masked value to reveal it for 120 seconds. Personal collections allow 512 MiB of originals including trash.

## internet Internet and MCP

### Check a web source

Enable **Internet** for this conversation. Ask for a search, a public page or YouTube subtitles. DDGS search works without a key. A personal Exa key in **Settings → Input and internet** supports page reading and fallback searches.

Expand **Sources** below the answer. Verify queries, URLs, subtitle language and errors. A site name in the answer alone does not confirm a search. Turning Internet off leaves previous results in the conversation.

### Connect tools

**MCP** lets models use tools on another service. Add an allowed server in Projects settings or choose a shared one. Open **MCP** by the input, read the server rules and enable the tools you need. Refresh the list if necessary. Compatible tools also appear alongside models in generation, recognition and translation. Look for published instructions under **Help → MCP guides**.

- Web tools require **Internet**. Queries may include details from earlier messages.
- Check the server, action and arguments before approving or cancelling a call. File transfer requires separate consent for the conversation and server. An address or key change requires new consent.
- Servers that accept chat media can receive audio and video attachments. Find results below the answer and in the conversation files.

**Protected sources.** After a successful call to a protected tool, the conversation and its branches permanently lose Internet access, external transfers, public links and export. Previous links stop working. Start a separate conversation without protected material for an unrelated web search.

## cleaner Redaction with Cleaner

### Transfer text manually

1. Open **Redaction** and create a conversation. Use **Cleaner settings** to connect your account if prompted.
2. Paste the original, select **Redact prompt** and compare the two versions. On a phone, switch between the original and redacted text or use **Two columns**.
3. Review replacements. Select a fragment to mask it or remove a replacement. Redact again after changing the rules, verify the result and choose **Mark as reviewed**.
4. Copy the redacted prompt to the external service. Paste the answer with its placeholders into the same conversation and select **Restore**. Check unknown placeholders and verify that names match the original.

::image redaction A placeholder replaces the email address on the right. The restored reply on the left contains the original address.

### Use Cleaner with Projects and Translation

Choose **Via Cleaner** from the external connection menu. Look for the Cleaner label by the model. **What the model received** under a reply shows the last redacted request while Cleaner still has it. An administrator can require redaction or restrict external tools.

Check text, attachments and recipients before sending. Automatic detection can miss details. Open WebUI uses its own connections and policies.

## owui Open WebUI

### Connect and continue a chat

Select **Connect**. Give the account a label, enter an allowed Open WebUI address and use that account’s email and password. If prompted to trust a certificate, verify its fingerprint with the administrator. Add additional accounts if needed. Check the server above the folder tree.

Open a folder and chat or start a new one, choose a model and attach up to 10 files of 20 MiB each. Replies stream into the conversation. Expand a tool step, check the action and respond to questions on the card. **Stop** interrupts the current answer.

### Where changes are saved

Search above the tree queries Open WebUI. The magnifying glass in a chat searches that conversation. Pinning, renaming and deleting affect the remote account. Deleting a chat disables its Studio link. Download a PDF or Markdown copy through **Share** first if you need one.

If prompted to sign in again, refresh the affected account. Disconnecting it from Studio leaves its history in Open WebUI.

# tools
## tools Quick actions

In an empty chat, search for a task or format such as `SRT`, `EML` or “compare versions”. You can also choose a group. Attach a file to see matching actions. Choose **All actions** to reset the filter.

::image actions Select “Available now” to hide actions that need missing connections.

Inside a conversation, use **+ → Built-in tools**. For standalone operations, choose **My files → Built-in tools**. Start with **What Studio can do**. Local document operations work without a model. Recognition, translation and external catalogs depend on connected services.

### Produce a file

- Check the materials and options in the form. Document operations accept up to 20 MiB in total, including parameters.
- Download the result, attach it to a message or save it in the current project folder. Use a reply’s menu to print its text or create a document.
- **Guided actions** help translate a file from a project folder, turn a recording into minutes or plan a slide deck. Review the prepared prompt before sending, agree on the outline, then create the presentation from the reply.

### Use commands in a personal project

Start a message with `list_files` and include a folder and pattern such as `*.pdf`. Use `write_text_file` for text, `pack_archive` for a ZIP of selected paths and `kb_file` to retrieve a knowledge document by ID. Check jobs with `list_jobs` and `job_status`. The model may see returned names. Commands are unavailable in shared projects, protected conversations and chats using Cleaner.

## office Documents, mail and archives

### Compare two versions

Find the comparison action under **Quick actions**. Choose the earlier file first and the revised file second. Review sample changes and download the DOCX. Accept or reject individual revisions in Word. When reading documents, include notes, comments and earlier revisions only if the recipient should see them.

### Create a document or slides

- For TXT, paste the exact text. Attaching an existing TXT appends to a copy. Start with a line break if needed.
- For Word or PDF, enter up to 80,000 characters of Markdown. Set up headings and lists before converting.
- For slides, use `#` for the title, `##` to start a slide, indentation for nested points and `>` for speaker notes. Attach illustrations and refer to them by file name. Remote images are not fetched.
- For meeting minutes, choose a form, create a draft and verify decisions, dates and owners against the recording. For a custom layout, use a DOCX with fields in double braces and one line per field in the draft. Preview missing values.

### Process incoming files

Read EML or MSG messages and extract attachments. Unpack ZIP, 7z or TAR archives. Send all items to a project to preserve paths and skip conflicts. Create a ZIP from up to 50 differently named files. For an archive up to 1 GiB use **Media → Editor** and check available space.

The converter supports Office documents and DRM-free books including EPUB, FB2, MOBI and AZW3. For layout fidelity use the same format family or PDF. With DjVu, extract existing text or create a PDF. Verify tables and illustrations after conversion.

## tables Spreadsheets and Word templates

### Compare totals by group

1. Use the spreadsheet actions to create an Excel workbook from a list, CSV, tab-separated text or an array of JSON objects. For XLSX, CSV or TSV, inspect column types, empty cells and headers. Recalculate formulas and save the workbook before uploading.
2. Open the report action. For expenses, group by “Trail”, select “Cost” as the metric, choose sum and sort in descending order. Add a date filter.
3. Leave metrics blank to count rows. Leave both groups and metrics blank for just the matching rows. All conditions apply together. Set the limit to 0 for all rows.
4. Check the conditions sheet, row counts and skipped values. A chart covers up to 500 rows and 20 metrics. A pie chart uses the first metric.

### Produce one letter per row

Insert `{{Trail}}` and `{{Time}}` in Word. Use the same names without braces in the first spreadsheet row. Select the template action, add the DOCX and spreadsheet, choose a sheet and include the trail field in the output name. Check the first and last copies. A run can produce up to 1,000 documents within 48 MiB.

If the administrator has enabled the **Python** tool, attach the input files and inspect the code before confirming. It reads from `input` and saves downloadable results to `output`. Choose a timeout of 10–600 seconds.

## reference Catalogs and lookups

### Books, recordings and search

Find books and torrents in **Quick actions**. Book search queries Project Gutenberg through Gutendex. Choose a format beside a result. Converting EPUB requires Calibre on the server. Select a media type for Internet Archive. Additional catalogs are optional. The selected services receive your search terms.

A result number belongs to a specific list. In a personal project, `book_file` and `torrent_file` take a search code and row number with Internet enabled. Repeat an expired search. Private torrents are excluded.

### Exchange rates and business days

Enter comma-separated currency names or codes and a date. Set both dates for a comparison. Check the unit quoted by the Bank of Russia. Changes are calculated per currency unit. For the calendar, select the year and months. Totals reflect holidays, shifted days and shortened working days in Russia’s five-day week.

### MTS Business

Select a read operation, enter the number or period and provide a token in the form. The token goes to MTS. The model does not receive the query data. Look up balances, allowances, charges, payments, plans, services, company structure or request status. Set billing periods in UTC and download details as Excel. Some operations require administrator access. Error and blocking codes are available without a token.

# agents
## agents Agents

**Projects** stores material in Studio. **Agents** works in folders on a connected computer. Commands can modify files and start programs with the assistant’s permissions.

### Connect a computer

1. In **Agents**, choose **Add a device**. Download Studio Agent for Windows, macOS or Linux and install the bridge on the computer with your projects.
2. Enter the Studio address in the bridge, sign in, select your project folder and set a separate computer PIN. Check which assistants are detected and signed in.
3. In the browser, select the online computer. If prompted, enter the bridge PIN. After five incorrect attempts you must unlock it locally on the computer.
4. Open an existing folder or choose **New project**. Select **+** on the tab strip. Continue a session or choose an assistant for a new task.

### Choose an assistant

::image sessions The new tab shows which assistants are available on this computer.

The bridge supports Claude Code, Codex, OpenCode, DeepSeek Harness, Antigravity CLI and Pi. Availability depends on installation and sign-in. On Windows, sign into the bundled Antigravity with Google in the bridge window. Resume external terminal or editor sessions when the bridge finds them in this project. Finish work in the other client before continuing.

The computer owner installs **Studio CLI** separately in the bridge window. You need administrator-granted access. A successful check displays the model and context size. The profile and history are separate from personal Claude Code sessions.

### Grant access

Select **Access** in the project header. Enter a login or email, choose a role and duration. Viewers can read chats, files and Git status. Collaborators can change files and run agents using the computer owner’s connections. Reserve this role for trusted people. Keep the PIN private. Other projects and remote desktop remain private. Revoking access leaves running work in progress.

## sessions Tasks, queues and subtasks

### Before sending

Check the computer, project and Git branch. Choose a model, effort and access level below the input box. Set defaults and assistant priority under **Settings → Agents**. Modes depend on the program. For analysis without changes, select a read-only mode if available. State a specific goal and how to verify it. Type `@` and part of a name to reference a project file.

In Codex, supported models offer **Effort → For long tasks**. The control beside permissions in Antigravity and OpenCode changes the mode for the next task. For example, choose Plan in OpenCode to discuss the approach, then Build for implementation. Type `/` to find OpenCode commands.

::image agents Read, edit and test steps in sequence. Expand a command to inspect its output.

### Manage the task

- Open commands, changed files, context or usage limits from the status bar. Check paths, arguments and effects before granting permission. Answer questions in their cards. Locking Studio or closing the page leaves the task running.
- **Clarify now** adds instructions during the task when supported. **After the current task** queues them on the bridge. On phones look for the shorter Now and Later controls.
- Editing a queued task pauses dispatch. Save or cancel the edit. Resume the queue after reload if needed. Restarting the bridge loses queued tasks. Sent clarifications cannot be recalled.
- **Subtasks** shows available child sessions and history, including Antigravity tasks. Status may be unknown. To request an independent review use the option to check with another assistant and inspect the prepared prompt.

### Retry or branch

Select **Restore to input** or **Branch before this message** from a message menu. Open **Branches and worktrees** to branch the entire finished chat if supported. A chat branch uses the current project files.

In a personal Codex session, edit and resend or delete the last standalone task and its answer after completion or interruption. Changes on disk remain. Review the Git diff before reverting files.

## editor Files, editor and computer

### Find and edit files

Select **Files** in the project header. Search by name or contents. Select a result to jump to the line and open tabs for comparison. The project description button shows the top-level README. File links in assistant replies open accessible project files.

Switch Markdown between **Source** and **Rendered**. Preview images, PDFs and Office documents. Edit text up to 2 MiB. Larger files up to 50 MiB open in read-only pages.

::image files Download PDF and Save perform different operations in the editor.

**Download PDF** renders the current text including unsaved edits, with formatting for Markdown. **Save** writes to the computer. If another program changed the file, compare versions before replacing it. Files deleted from the computer may be unrecoverable through Studio.

### Inspect the computer

Open computer information next to the device name to check connection status, program versions and bridge diagnostics. Wait for tasks to finish before updating. Agent MCP settings belong to a specific computer and project and are separate from Projects MCP.

The owner can enable desktop access locally. Select the monitor button, choose a screen and verify view or control mode. Disconnect after use. Where supported, the Linux terminal runs commands on that computer.

## git Git and mirrors

### Isolate changes

Open **Git** for the branch, modified files, remotes and unpushed commits. Review the diff. If GitHub is connected, check the remote branch comparison. Commit, push and deployment buttons pass instructions to your agent. Check the branch, destination and permissions before starting.

For parallel work, open **Worktrees** on the new tab screen. Create a separate Git worktree from the latest commit and open it as a project. Uncommitted edits stay in the original folder. Owners can also type a task without attachments and choose **Branches and worktrees → Run in a separate worktree**. Merge changes separately.

### Compare two computers

1. Open **Mirror → Add mirror**. Choose the second computer, root directory and folder. You can link an existing copy.
2. Select **Compare**. Review direction, conflicts, exclusions and changes. Preserve local work before overwriting it.
3. Send changes to one or all available copies. Check the destination before copying an entire project. Automatic transfer after successful tasks is optional.
4. If a folder moved, open the project mirrors in **Settings → Agents** and update its location. Unlink a copy to remove it from the group.

## phone Android bridge

Use a browser or install the web app to access Studio from your phone. The experimental **Studio Agent for Android 11 and later** lets the phone itself act as a device for an agent.

1. In **Settings** or **Add a device**, select **Download for Android (.apk)**. If the button is missing, ask your administrator whether a release is available.
2. Enter the Studio HTTPS address, device name and sign-in details in the app. Re-enter your password if using a login code. Set a separate bridge PIN. Grant only the permissions you need.
3. Connect the phone. In **Agents**, unlock it with the bridge PIN and choose Studio CLI in the phone management project. Start by asking for the battery level.
4. To work with documents, grant access to a folder on the phone. It appears as a separate project. Stop work and revoke permissions in the Android app.

Only the owner can access the phone. If it is offline, check the app, permissions and network connection.

# media
## visual Photos and edits

### Create variations

Open **Generation → Photos**. Choose a model, aspect ratio and preset. Describe the subject, lighting and composition. Try “Portrait cover for a travel guide, lighthouse on the rocks, morning mist, room for a title at the top.” Use the menu to expand the prompt for your model. Review the suggested text and start generation.

::image images Four covers for one travel guide. Each result keeps the prompt and settings.

Open an image to inspect it. Use the variations action for two to four more images. Return settings to the input for another request or send the chosen frame to **Video**. Switch gallery layouts to compare. Select several results to download as a ZIP.

### Edit part of a picture

Attach the original with the button by the input, paste it or drop it in. Check the thumbnail and edit strength. If the model supports masks, paint the area to change and describe the replacement. Drag the divider to compare with the original. Use the enhancement action for upscaling.

For face replacement, get consent from the people in the pictures. In the browser, mark both eyes from left to right and the center of the mouth on each image. The separate ReActor replacement and restoration tool sends photos to an internal service after confirmation. That service may retain them.

## video Video from an image

1. Under **Generation → Video**, upload a picture or send one from Photos. Check the original description and remove it if unnecessary.
2. Describe subject and camera movement, for example “The camera moves slowly toward the lighthouse as ripples spread across the water.” The description and motion share a 4,000-character limit.
3. Choose a model and available settings. Wan supports 1–30 seconds, quality options and smoothing. H3 produces five seconds at a time. Check duration before starting.

### Extend a scene

Under **⋯ → Orientation and motion**, select an orientation. The app fills empty edges with a blurred background when the format changes. An optional setting expands motion instructions using the light, aspect ratio and duration.

::image video Enter 30 as the total length for half a minute. Check the number of generations before confirming.

For a longer sequence, specify 6–600 seconds. Studio uses the last available frame to generate each subsequent clip of up to five seconds. For fixed five-second models, use a multiple of five. A sequence requires multiple runs. Cancelling or encountering an error keeps the completed portion. The combined file limit is 300 MiB.

In the viewer, retry to generate again or return the frame and settings to the input for editing. Open **Media** to cut the video or add audio.

## audio Sound and meeting minutes

### Transcribe a recording

1. Open **Recognition → Sound**. Drop in audio or video, or choose **Record** and allow microphone access. Obtain consent before recording participants. Pause as needed. If prompted to recover an unfinished recording, check it before sending.
2. Select the model, language and optionally a minutes template in **Request parameters**. Built-in processing accepts recordings up to 1 GiB and four hours each. MCP limits can differ.
3. Open the completed transcript. If timestamps and the source recording are available, select a line to play from that point. Speaker separation depends on the model.

::image sound Choose Names to label speakers. Edit corrects the text or speaker of an individual line.

Use **Find in transcript** and narrow the results by speaker or edited turns. Enter and Shift+Enter move between matches. **Follow speech** scrolls to the visible turn during playback. Listen to samples in **Names** before assigning a name.

### Review and hand off

Save edits before downloading. Check names, amounts, deadlines and speaker changes. Reset edits to restore the machine transcript. **Download** offers TXT, DOCX and SRT subtitles. Look for automatically prepared minutes with the transcript.

Under **To chat**, choose a task or prepare minutes in a project. Choose the project, check the attachment and refine the prompt. Ask for a table with decisions, assignees, deadlines and recording times. Transcribe again with a different language or model while the source remains available.

## speech Voice input and audio

### Dictate a message

In **Settings → Input and internet → Voice input**, choose a connection and model. Select the microphone in the input box, grant permission and speak. Check the transcript before sending.

For a spoken conversation in Projects, select **Talk** by the input. After a pause, recognized speech is sent automatically. The response plays aloud and remains in history. **Read aloud** on an answer, translation or scan creates a recording in Audio when transfer is permitted.

### Create an audio file

In **Generation → Audio**, paste text or attach a UTF-8 TXT or Markdown file. Choose an engine, voice and language. Try a short voice sample where available. Start synthesis. Long text is split automatically. Review the part count before starting. Listen to completed parts and download the combined MP3.

In the result card, set a name, speed from 0.5 to 2 and output format. Choose MP3, WAV, FLAC, Opus, AAC or PCM. Regenerating replaces the selected recording. Create a new one to keep both versions.

### Save a voice

With a supported gateway, choose **Settings → Generation → Audio** and add a voice. Record 5–60 seconds of clean speech or upload authorized samples, up to ten per voice. Check and save each transcript. The separate WAV sample tool accepts a short 0.5–15 second sample and up to 500 characters of text.

## media Media downloads and editing

### Download a video or playlist range

Open **Media → Download** and paste a URL you have permission to use. Check the video information. Choose video, an audio track or subtitles. Enter playlist numbers such as `1-5,8`. For a clip, set the start and end. Choose a destination folder and start downloading.

Follow each file in **Jobs**. Stopping affects only the selected job. If a resume action is available, use it before the job expires. Reuse matching saved results to avoid repeat downloads. If a site requires authentication, use only your own cookies and delete them when finished.

### Edit and send

Under **Editor**, select files from your device or Media storage. Device uploads are limited to 1 GiB per job. Set container, resolution, speed, encoding and operation. Save a preset to reuse the settings.

- For cuts, choose the option to keep and join segments. Enter intervals in playback order separated by semicolons. Stream copying can shift the start to a nearby keyframe.
- Arrange files before joining them. Capture PNG frames, make a GIF, extract audio, replace a track, mix it with the original or add a second language.
- Choose SRT, VTT or ASS for subtitles. Burned-in subtitles are always visible. Viewers can switch off a separate MKV track.

::image media A completed conversion. Send files individually or download them together.

**My files → Media** shares a 50 GiB account quota between downloads and editor results. Return items to the editor or send them to Sound, a project, your connected computer or a linked Yandex Disk.

## dub Subtitles and dubbing

### Correct and translate captions

Use the track code in the video information. If captions are missing, allow audio extraction and recognition, then wait for the job to transfer. For an existing SRT or VTT, check line lengths, reading speed and overlaps in the subtitle tools.

In **Translation**, upload the file, select the language and wait for completion. Select **Download → Original format** for timed translations or the bilingual SRT option for both languages per cue. Check the first and last cues against the video.

### Dub a video

Find video translation with dubbing in Quick actions. Select a file or link and mode. Keep the form open for a single continuous track. Per-line dubbing needs internal Sound, Translation and Audio connections plus a reading voice. Use up to 600 seconds and 80 cues. Once the job reaches Sound you can close the form.

Obtain consent for temporary voice samples. Short or unusable cues use the reading voice. Mixing lowers the original audio during speech. Check the MP4 with subtitles and a synthesis notice, and both SRT files on the transcript card. The Yandex option requires explicit confirmation to send a public YouTube URL.

## documents Scans and PDF

### Recognize pages

Under **Recognition → Scans**, upload a PDF, TIFF or photos. Select photos in page order. For part of a document, enter page numbers such as `1,3-5`. A batch accepts up to 50 pages and 20 MiB. Choose a model and start recognition.

::image ocr Compare the original with the recognized text. Check columns, units and numbers before downloading.

Select the image to enlarge it. Choose **Edit**, correct the text and save. Download a searchable PDF or send the text to a chat, translation or speech synthesis. Check missing pages and retry recognition if necessary.

### When OCR is unnecessary

Open **PDF tools** to extract an existing text layer or tables. Verify column boundaries. Export selected pages to PNG. Combine PDFs with photos in any order. Review page order before rotation, splitting or compression.

For a book, select the spreads to split. Only pages wider than 115% of their height are split. The built-in archival PDF/A action produces a searchable PDF and separate TXT for up to 16 MiB and 50 pages. Choose Russian, English or both.

## translate Translating text and files

### Preserve layout

1. In **Translation**, paste text or upload a file or photo. Set the target language and let Studio detect the source if appropriate. Choose a model. Limits are 300,000 characters, 20 MiB per file and 50 scanned PDF pages.
2. Keep the document layout option enabled when needed. For PDFs without a text layer, check recognition in Scans first. Use a glossary for recurring terms.
3. Open the paragraph comparison when translation finishes. Check names, numbers, links, omissions and terminology. For shared review, download a bilingual DOCX.

::image translation Each row pairs the original paragraph with its translation.

In **Settings → Translation → Glossary and tone**, choose a style and enter up to 200 pairs, one per line, such as `phare = lighthouse`. Save your changes. The next translation or resumed job uses the updated settings.

### Choose an output format

**Download → Original format** supports DOCX, XLSX, XLSM, PPTX, text-layer PDF and SRT for compatible inputs. DOC, RTF and ODT convert to DOCX, VTT to SRT. Review Word comments and revisions, cell text and slide layout. In a PDF the translation fits the original lines over a page image. Open the result to check for overlapping text.

For photos, save the translation over the original picture. Check extracted text for books, email and code. Turn layout preservation off before starting if you only need text. Search for results later using words from either language.

# history
## files My files and trash

Select the folder beside search. Choose a project, Photos, Video, Media or personal storage from an MCP server. If any section is locked, unlock Studio first.

::image my-files Use the top controls to import folders, open trash or download a ZIP. Individual file actions appear on the right.

### Transfer a folder

Choose **Import folder** to keep its structure. If a large upload to a project stops, select the same file and folder again. For files over 8 MiB, Studio remembers one unfinished upload until 30 minutes of inactivity, a restart or another upload. Existing files are preserved.

Select a thumbnail for a preview. **Select** lets you mark up to 100 items. Actions depend on the source. Download a ZIP, add photos to a project or send results to a computer with the bridge. Verify the destination and check for skipped files.

### Set retention or recover a file

Open **Retention period** on your own project file. Set the number of days before it goes to trash or enter 0 to remove the timer. **Create a permanent copy** saves a separate file without expiration.

- Owners can recover files and folders with their structure in **Project trash** for 14 days. Editors can restore items they deleted while they have write access. Name conflicts receive a number. Retention restarts, old links stay inactive.
- Under **My files → Trash**, select Studio records and restore within 14 days. For MCP files choose that server’s trash. Its own retention rules apply.
- Check your selection before permanent deletion. Find large items in **Settings → Data → Storage**.

## sharing Sharing and export

### Share a conversation

Select **Share → Share link** in an open chat. Review attachments, agent command output and sources. Reasoning is optional. Set a four-digit PIN and choose 1, 7 or 30 days or no expiration. Send the PIN separately. Viewers need only the link and PIN.

The link opens a snapshot. Later messages appear after **Update snapshot** with the same address and PIN. Creating a new link disables the previous one. Review visits or revoke access under **Settings → Profile and security → Access and links**. When sharing section results, check whether you are including the original file.

### Keep a copy

Choose PDF or Markdown, or select a passage to export just that part to PDF. In Projects, **Download ZIP archive with files** includes the conversation, attachments and available results up to 512 MiB. Check the list of missing files. Protected conversations cannot be exported.

### Share a file

In **My files**, choose **Share** on your project file or folder. Choose an audience, set a lifetime from one hour to 90 days and optionally set a password and download limit. Folder links include eligible files added later by the owner. Revoke a link in **My links**.

For an eligible MCP file, the 24-hour link is displayed once. Copy it immediately. Replacing or modifying the file deactivates the link.

## jobs Jobs and notifications

Open **In progress** beside your avatar. The number indicates active jobs. A dot marks an unseen result. Open an entry to return to a conversation, agent question or file. The recent completions panel covers the last hour.

### Find an earlier result

Choose **My jobs** in Quick actions. Job history lists active tasks first and displays 12 entries per page. Open a job’s results to download saved files. Long text is available as TXT. For a missing media file, select the job and expand its log.

### Get notified about a decision

Under **Settings → Notifications**, allow Web Push on this device. Choose questions, completions and errors, set quiet hours, reminders and sounds. On iPhone, add Studio to your Home Screen first. Check system notification permissions.

For ntfy, supply an HTTPS server, topic and optional token. Save and subscribe in the ntfy app. Configure phone and computer separately. Select a notification to return to the job. Unlock the section first if required.

## search Search and history

### Pick a search scope

Select **Exact phrase** to search for consecutive words. **Pin search** keeps your query, filters and dates in this tab until it reloads or locks. Select a pinned search for fresh results. **Reset all** clears the fields and keeps your pins.

- The magnifying glass in the Studio bar searches history. Enter word prefixes and filter by section, model and date. Filters work on their own. All search terms must match. Try “walk” instead of “walks”.
- Results include titles, conversations, documents, image and video prompts, corrected transcripts, original texts and translations. For long documents the index covers up to the first 200,000 characters. Locked sections are hidden.
- The **Agents** filter searches connected computers. Check the connection and PIN. For Open WebUI, search above the folder tree.
- The magnifying glass beside the feed searches the current chat. On desktop use **Ctrl+F** or **⌘F**. Search earlier messages if only part of the chat is loaded. Projects initially shows the latest 12 messages. Select **Show earlier** for older batches.

### Export history

Check storage by section under **Settings → Data** and request an export. Protected conversations contribute only record details. Back up external service history and local projects separately. Deleting all history requires password confirmation. Verify your archive before deletion. Cleared history cannot be restored from trash.

# account
## account Account and appearance

### Sign in or recover access

Open the administrator’s invitation and verify your email. Sign in with your Studio login or email and password. If linked to Active Directory, use your domain password. For a second step, use the code from your email or authenticator app as configured.

Use password recovery on the sign-in page for a forgotten local password. Check the address and spam folder. Contact your organization to change a domain password. Manage email and second-factor settings under **Settings → Profile and security**.

### Adjust the display

Select your avatar and open **Settings → Appearance**. Choose language, theme, accent and time zone. Message timestamps use your chosen time zone. Adjust feed width, density, font size and scale for the device. Try the appearance settings before saving.

::image appearance Theme previews show messages, code and buttons.

On a phone, choose all sections or a few favorites with **More** on the bottom bar. Enter adds a line on a touch screen. On desktop use Shift+Enter for a line break.

Install Studio from the browser menu. On iPhone select **Add to Home Screen**. Where supported, choose Studio in the system share sheet and review the material and destination before sending. Server functions require a network connection.

## connections Connections and models

### If a model or section is unavailable

1. Open **Settings** from your avatar and choose a section. In Generation or Recognition select a tab. Check available shared connections.
2. For a personal connection, choose a service type, provide a name and allowed address, and put the key in its dedicated field. Ask the administrator to review a blocked address.
3. Test the connection, select the required models and save. A connection check and a sample reply serve different purposes. A sample reply makes a real request and may consume quota.
4. Return to the section and choose a model. Voice input has separate settings under **Input and internet**.

The srvllm gateway provides models for multiple sections. OpenAI-compatible connections depend on supported methods. For chats, set up profiles, suggestions, context and individual model parameters. Administrators control shared profiles.

Verify the route and recipient before sending. External models receive submitted material. MCP tools, Open WebUI and agents use their own connections. Check the current job before retrying a busy model.

## security PIN and security

### Lock Studio

Open **Settings → Profile and security → App PIN**. Choose the entire application or selected sections. Set an idle timeout or lock on every return. Test unlocking with your password, PIN or registered device key. Use the lock action in the avatar menu to lock immediately.

The app PIN and computer PIN each have 4–8 digits and are separate. A shared link PIN has exactly four digits. If you forget the app PIN, use your account password. Locking hides information on screen and leaves agent tasks running.

### Review sign-ins

Under **Profile and security**, set up an authenticator and email alerts for new devices. Review **Sessions** and the security log. End any unknown session. Use **Access and links** to review project grants and shared conversations.

If a device is lost, review **Emergency sign-out** before confirming. It ends sessions, revokes shared links and project grants, and disables notifications. Disconnecting computers is optional. Use **Sign out** to end just the current browser session.

## admin Administration

### Give someone access

1. Under **Settings → SMTP**, configure mail delivery. Test the connection and send yourself a test email before inviting users.
2. In **Administration → Users and access**, create an invitation. For Active Directory, test LDAP first, enable domain sign-in and link the appropriate account in the user menu.
3. Assign groups. Check which shared connections, models, knowledge bases and MCP servers the user can access. Set default roles and skills for new accounts. Administrator access does not grant access to other users’ private history.

::image directory A fictional directory configuration. Verify the address, search base and access group with your organization.

### Connect a service

In the models and connections settings, allow only required addresses. Add the connection and assign sections, models and groups. Check the Open WebUI address separately. Configure MCP tool availability, confirmation requirements and protected sources. Review Cleaner policy before granting access to external models.

For Studio CLI, configure the allowed API, model, key, context and limits. Administrators and the selected group receive access. Computer owners complete installation in their bridges.

### Check service status

In **Storage**, check file availability, free space, backup age and pending deletions. With managed HTTPS, **Settings → Domain and HTTPS** shows the system address and certificate. Consider connected devices and installed apps before changing the address.
