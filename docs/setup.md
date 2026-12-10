# Setting up Scopecraft

This guide takes a Mac with nothing installed to a working Scopecraft session: an AI assistant that answers ServiceNow questions with a model running on your own Mac, looks things up in the official ServiceNow documentation, and keeps a history of your project's decisions.

You do not need to be a programmer. You will copy commands into the Terminal app and click through a few installers. Do the steps **in order**; each one ends with a check, so if something goes wrong you notice it right away. Plan on an hour or more, most of it waiting for downloads.

This guide has not yet been tested on a fresh Mac, so a label or message may differ from what you see; if so, note it and carry on with the closest match.

**Testing this guide for someone?** Fill in [`setup-test-report.md`](setup-test-report.md) as you go and send it back. To have a command-line AI (such as Claude Code) take you through the test and the removal, start with [`testing-with-an-ai-helper.md`](testing-with-an-ai-helper.md) instead.

---

## 0. Before you start

### Check your Mac

Click the Apple menu (the apple logo in the top-left corner of the screen) and choose **About This Mac**.

- **Chip** must say **Apple M1, M2, M3, M4** or later. An Intel Mac cannot run the local model; stop here.
- **Memory** must be **16 GB or more**. With 24 GB or more you use the recommended model (about 15 GB). With 16 GB you use a smaller model (about 8 GB); step 4 says when.
- **Free disk space:** at least **20 GB** (Apple menu > System Settings > General > Storage).

You also need:

- the **password** you use to log in to this Mac (installers ask for it), on an account that is an administrator;
- an **internet connection**;
- access to the **Scopecraft repository** on GitHub (ask the person who gave you Scopecraft for the link, and for access if it is private).

### How to use Terminal

Terminal is the app where you type commands. Open it: press **Cmd + Space**, type `Terminal`, press **Return**. A window opens with a line ending in `%`. That is the prompt: Terminal is waiting for a command.

In this guide every command is in a grey box like this:

```bash
echo hello
```

For each box:

1. Copy the text in the box (select it and press **Cmd + C**, or use the box's copy button).
2. Click in the Terminal window and paste it (**Cmd + V**).
3. Press **Return**.
4. Wait until the `%` prompt comes back before pasting the next command. Some commands take minutes.

Good to know:

- **Passwords do not show while you type.** When Terminal asks for your password, type it (nothing appears, not even dots) and press Return.
- `~` means your home folder (the one with your name, which holds Desktop, Documents and Downloads).
- **Cmd + N** opens a second Terminal window. Some steps need two windows.
- **Ctrl + C** stops a program that is running in a Terminal window.
- If a command prints an error, stop and look it up in **13. Troubleshooting** before going on.

---

## 1. Install Homebrew, git, Python and OpenCode

Homebrew is a free installer for developer tools. Installing it also installs Apple's command line tools, which include **git**.

1. Paste this into Terminal and press Return:

   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```

2. It asks for your Mac password (type it; nothing shows) and then to **press Return** to continue. If a window pops up asking to install the **command line developer tools**, click **Install** and wait for it to finish.
3. When it is done, it prints **Next steps** with two or three commands (they start with `echo` and `eval`). **Copy and run those commands exactly as it shows them.** They make Terminal find Homebrew. On most Macs they are:

   ```bash
   echo >> ~/.zprofile
   ```

   ```bash
   echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
   ```

   ```bash
   eval "$(/opt/homebrew/bin/brew shellenv)"
   ```

4. Check that Homebrew and git work:

   ```bash
   brew --version
   ```

   ```bash
   git --version
   ```

   Each prints a version number (for example `Homebrew 5.1.0` and `git version 2.50.1`). If you see `command not found`, close Terminal (Cmd + Q), open it again and retry.

5. Install **pipx** (it installs Python with it, and later installs Scopecraft) and **OpenCode** (the AI coding assistant):

   ```bash
   brew install pipx
   ```

   ```bash
   brew install anomalyco/tap/opencode-v2
   ```

   If it stops with `Refusing to load formula anomalyco/tap/opencode-v2 from untrusted tap` (newer Homebrew versions ask you to trust a tap first), allow this one formula and run the install line again:

   ```bash
   brew trust --formula anomalyco/tap/opencode-v2
   ```

   Installing pipx may also print `Warning: These files were overwritten during the brew link step` and change which Python `python3` runs. That is fine for Scopecraft; step 14.7 says how to put it back when you remove everything.

6. Check:

   ```bash
   opencode --version
   ```

   It prints a version such as `opencode v2.4.4`. Scopecraft was tested with OpenCode 2.3.2 and 2.4.4.

---

## 2. Install the apps

Download each app from its official website, open the downloaded file, and drag the app into your **Applications** folder. The first time you open each one, macOS may ask whether you are sure: click **Open**.

- **LM Studio** (lmstudio.ai/download): runs the AI model on your Mac. The same company also makes another app, **Bionic**; make sure the file you download is LM Studio (for example `LM-Studio-0.4.29-...-arm64.dmg`).
- **OpenChamber** (openchamber.dev/download, or the releases page at github.com/openchamber/openchamber/releases; on an Apple silicon Mac pick the file ending in `mac-arm64.dmg`): the desktop app for OpenCode, where you chat with the assistant. Scopecraft was tested with OpenChamber 2.7.3 and 2.8.2. It uses the OpenCode you installed in step 1.
- **Obsidian** (obsidian.md): to read the ServiceNow documentation and see your project's mind map.

---

## 3. Get Scopecraft and install the `scopecraft` command

### Get the files

Use **one** of these two ways.

**Way 1, download (simplest).** Open the Scopecraft repository's page on GitHub in your browser (sign in first if it is private). Click the green **Code** button, then **Download ZIP**. Open the downloaded ZIP in Finder; it unpacks to a folder named something like `ServiceNow-Assist-main`. Rename that folder to `scopecraft` and move it into your home folder (in Finder: **Go > Home**, then drag it there).

**Way 2, git.** Replace `<repository URL>` with the link from the green **Code** button (it ends in `.git`):

```bash
git clone <repository URL> ~/scopecraft
```

If the repository is private, git asks for your GitHub user name and a personal access token (not your GitHub password); if that is unfamiliar, use Way 1.

Check that the folder is in the right place:

```bash
ls ~/scopecraft
```

It lists files including `README.md`, `config.example.yaml` and `pyproject.toml`. If it says `No such file or directory`, the folder is not named `scopecraft` or is not in your home folder.

### Install the command

```bash
pipx install --pip-args="-c $HOME/scopecraft/constraints.txt" ~/scopecraft
```

The `-c ... constraints.txt` part installs exactly the library versions Scopecraft was tested with. It ends with `installed package scopecraft 0.1.0` and `These apps are now available - scopecraft`. Then:

```bash
pipx ensurepath
```

This lets Terminal (and the assistant) find the `scopecraft` command. **Quit Terminal (Cmd + Q) and open it again**, then check:

```bash
scopecraft --version
```

It prints `scopecraft 0.1.0`. If it says `command not found`, see Troubleshooting.

Keep the `~/scopecraft` folder: the next steps copy settings templates from it, and updates are installed from it (step 12).

---

## 4. Download and load the local model in LM Studio

LM Studio's screens change a little between versions; if a label below is slightly different, pick the closest match.

1. Open **LM Studio**. If it offers a first-run tour or to download a starter model, you can skip it.
2. Click the **Discover** (magnifying glass) icon on the left. Scopecraft has no built-in model: download any chat model that fits your Mac's memory. These two were tested and are a good start:
   - **24 GB or more:** Gemma 4 26B A4B QAT, `google/gemma-4-26b-a4b-qat` (about 15 GB).
   - **16 GB:** Qwen2.5 Coder 14B Instruct, MLX (about 8 GB).
   - **Optional, a second model:** you can also download a second, smaller model (for example the Qwen one on a 24 GB Mac) and pick it per chat (step 11). On a 24 GB Mac only one of them fits in memory at a time. You do not have to load or unload anything yourself: the Scopecraft proxy unloads one and loads the other when a chat needs it, so the first message after you switch waits a little (about 5 to 15 seconds) while the model loads.

   The download takes a while. Pick the **MLX** version if several are offered (LM Studio may pick it by itself).
3. Click the **Developer** icon on the left. (If you do not see it, switch LM Studio's mode at the bottom of the window to **Developer** or **Power User**.)
4. At the top, click **Select a model to load** and choose the model you downloaded. In the load settings, set **Context Length** to **16384**, turn on the option to remember these settings for this model (so LM Studio always loads it that way), and click **Load Model**.
5. Start the server: switch **Status** to **Running** (or click **Start Server**). It shows the address `http://127.0.0.1:1234`. Leave **Serve on Local Network** off. Loading the model in a normal chat does not start the server; it must be started here, in the **Developer** view.

Check in Terminal:

```bash
curl -s http://127.0.0.1:1234/v1/models
```

If it prints nothing, the server is not running. Otherwise it lists the models the server offers, each after `"id":`. Find the id of the model you loaded, for example `"id": "google/gemma-4-26b-a4b-qat"`, Step 5 lists these ids for you to pick from. (An id with `embed` in it is not a chat model; Scopecraft leaves it out.)

**Leave LM Studio open** whenever you use Scopecraft.

---

## 5. Create the settings file

Scopecraft's settings live in a hidden folder named `.scopecraft` in your home folder. With LM Studio's server still running (step 4), create them:

```bash
scopecraft setup
```

It lists the models LM Studio serves, numbered, then asks a few questions. Press Return to keep the value in brackets.

1. **ServiceNow release family**, in lower case (for example `zurich`). If you are not sure, keep `brazil`.
2. **Main local model:** type the number of the model you loaded in step 4 (the suggestion in brackets is the first model LM Studio serves). There is no built-in model, so this answer is required.
3. **Second local model:** the number of a second model you can pick per chat, or `-` for none (you can add one later).
4. **Cloud provider (optional):** press Return to skip it; everything then stays on your Mac. To use a cloud model, type your provider's OpenAI-compatible API address (it starts with `https://`; your provider's documentation lists it), then, when asked, the model id exactly as your provider names it. You can add, change or remove it later with `scopecraft models set`.

It prints `Settings written to /Users/<you>/.scopecraft/config.yaml` and the models. It also creates the redaction profile used in step 6. If LM Studio is not answering, it says so and you type the ids instead (as `curl` printed them in step 4).

The ids must be exactly what LM Studio's server lists. If they do not match, the proxy asks LM Studio for a model it has not loaded: LM Studio then tries to load a second copy and usually stops with `insufficient system resources`.

**Change the models any time** with `scopecraft models set` (it asks the same questions, with your current models as the defaults), then restart the proxy (step 8). `scopecraft models` shows the current ones. Other settings (see the comments in the file) can be changed by editing `~/.scopecraft/config.yaml`; never put an API key or password in it.

To see the hidden folder in Finder: open your home folder and press **Cmd + Shift + .** (period). Press it again to hide such folders.

---

## 6. Create the redaction profile, and the cloud key (optional)

### Redaction profile

When Scopecraft sends a request to a cloud model, it first replaces confidential names (your company, products, internal systems, custom tables) with placeholders. The **redaction profile** is the list of those names. `scopecraft setup` (step 5) created it from a template. Open it:

```bash
open -e ~/.scopecraft/redaction/default.yaml
```

**Before typing in TextEdit:** in its menu bar choose **Edit > Substitutions** and untick **Smart Quotes** and **Smart Dashes**. Curly quotes and long dashes break this kind of file.

The template contains made-up example names (`Acme Widgets`, `Project Bluebird`, `acme`). For a first test with made-up files, keep them as they are and close the file. Before you use Scopecraft on real work, replace them with your own company and product names under `terms:` and `termWords:`, one per line, each line starting with two spaces, a dash and a space (like the examples). The comments in the file (lines starting with `#`) explain each list.

### Cloud key (optional)

Skip this if you did not choose a cloud provider in step 5: everything then stays on your Mac and the cloud is never used. With one, you can send hard questions to a stronger cloud model, after Scopecraft has hidden confidential names and you have approved the exact text.

You choose the provider and use **your own API key**; Scopecraft does not come with one. Any provider works if it offers an **OpenAI-compatible API** and a model that can **call tools** (the assistant searches the documentation through a tool).

1. At your provider, create an API key and copy it. Most providers show a key only once.
2. Store it in the macOS Keychain (your Mac's password store), set so that macOS asks you every time a program wants to read it (the `-T ""` part):

   ```bash
   security add-generic-password -s scopecraft-cloud -a "$USER" -T "" -w
   ```

   It asks `password data for new item:`. Paste the key (**Cmd + V**; nothing shows) and press Return, then paste it again when asked to retype it and press Return. If it says the item already exists, remove the old one with `security delete-generic-password -s scopecraft-cloud` and run the line again; if that old key was ever exported in a Terminal window, also create a new key at your provider and delete the old one there.
3. Check that macOS now asks before giving the key out:

   ```bash
   security find-generic-password -s scopecraft-cloud -w > /dev/null
   ```

   A macOS window asks whether `security` may use the item. Click **Deny**: Terminal then prints an error, which is right. From now on, allow it only when you have just started the proxy (step 8), never at any other time, and never click **Always Allow**.
4. Set your plan's limits. Open `~/.scopecraft/config.yaml` and, under `cloud:`, set `maxRequestsPerMinute`, `maxTokensPerMinute` and `maxTokensPerDay` to what your provider's plan allows. The defaults are deliberately low; the proxy refuses a request that would go over them before asking you to approve it.

**Never** put the key in a settings file, in `~/.zshrc` or `~/.zprofile`, or `export` it in a Terminal window: a key in a program's environment can be read by every other program you run, including the assistant. The proxy reads it straight from the Keychain when it starts (step 8). Before sending any client's code to the cloud, read your provider's terms (whether it trains on your prompts, how long it keeps them and where) and check that the client's contract allows sending (redacted) code to a third party; if not, choose "no" to the cloud question for that project (step 10).

---

## 7. Build the documentation vault

This downloads ServiceNow's official documentation for your release and turns it into notes you can search:

```bash
scopecraft vault sync
```

It takes a few minutes and downloads about 0.5 GB. It ends with a summary that includes the number of notes `added` (about 52,800 the first time) and the search index. Run it again about once a month to pick up ServiceNow's updates; later runs are quicker.

Check that the search works:

```bash
scopecraft vault search "GlideRecord addQuery"
```

It lists results labelled `official docs`, such as `brazil/api-reference/...`, and on the last line the time taken (well under a second).

**Open the documentation in Obsidian:** open Obsidian, choose **Open folder as vault**, go to your home folder and pick the folder **Obsidian**, then **ServiceNowVault**, and click **Open**. Pick `ServiceNowVault` itself, not a folder inside it. Obsidian takes a minute or two to index it the first time.

Do not edit the notes in the release folder (for example `brazil/`): the next sync overwrites them. To add your own notes, put them in the vault's `custom/` folder (step 12).

---

## 8. Start the proxy

The proxy is a small program that sits between the assistant and the models. Every request goes through it; it chooses local or cloud, hides confidential names, and asks for your approval before anything goes to the cloud. **It must be running whenever you use the assistant.**

Open a **new Terminal window** (Cmd + N) just for the proxy and start it:

```bash
scopecraft proxy start
```

If you chose a cloud provider and stored its key in step 6, it first prints `Reading the cloud key from the Keychain item 'scopecraft-cloud' ...` and macOS asks whether `security` may use the item (it may ask for your Mac's login password): click **Allow**, not **Always Allow**. Without a cloud provider, the Keychain is not asked and the `cloud:` line says `not set up`. With a provider but no key, the proxy prints `warning: no cloud key: there is no Keychain item with service 'scopecraft-cloud'` and the cloud is simply not used. Both are expected.

It prints `scopecraft proxy 0.1.0 listening on http://127.0.0.1:8787`, the local model, and a `cloud:` line saying where the key came from, such as `key from the Keychain item 'scopecraft-cloud'` (it never shows the key). Then it waits and prints one line for each request (which project, local or cloud, sizes; never your text).

**Leave this window open.** Cloud approvals are asked in it. To stop the proxy, click in this window and press **Ctrl + C**. Next time, open a new window and run the same commands again.

---

## 9. Run the doctor

In your **other** Terminal window (not the proxy's):

```bash
scopecraft doctor
```

It checks the whole setup, one line each:

- `[ OK ]`: fine.
- `[WARN]`: worth reading; a `fix:` line under it says what to do. If you chose a cloud provider but skipped its key in step 6, a `cloud` warning that the proxy has no key is expected; ignore it. `cloud key` says the proxy reads the key from the Keychain (doctor never reads it). If it warns that `SCOPECRAFT_CLOUD_API_KEY` is set in this shell, remove that `export` line from `~/.zprofile` or `~/.zshrc` and open a new window.
- `[SKIP]`: does not apply yet. Outside a project folder, `project` and `opencode` are skipped; without a cloud provider, `cloud` and `cloud key` are skipped.
- `[FAIL]`: must be fixed; follow its `fix:` line.

The last line says how many checks failed. Aim for `0 failed`.

---

## 10. Set up a project

A project is a folder for one piece of ServiceNow work. For a first test, create an empty one:

```bash
mkdir ~/acme-widgets
```

```bash
cd ~/acme-widgets
```

(For real work, `cd` into your existing project folder instead.) Then:

```bash
scopecraft init
```

It asks a few questions. Type an answer and press Return, or just press Return to take the suggestion shown in brackets (`[Y/n]` means Return = yes, `[y/N]` means Return = no):

| Question | For a first test | Meaning |
|---|---|---|
| Project name | `Acme Widgets` | Any name; it also names the mind map folder |
| Is the project confidential? | Return (yes) | Choose yes for any client work |
| May the proxy send redacted requests to the cloud model? | `y` if you stored a key, else Return (no) | No keeps everything on your Mac |
| Application scope | `x_acme_widget` | The ServiceNow app scope, or Return for none |
| ServiceNow release | Return | Return uses the release from step 5 |
| Target module or area | Return | Free text, or Return for none |
| Write opencode.json for OpenCode? | Return (yes) | Connects the assistant to the proxy |
| Copy the AGENTS.md instruction file? | Return (yes) | The assistant's working rules |

It ends with a summary (the project's id, such as `p-k7ejet4p`, and where the mind map is) and `Next: run scopecraft doctor in this folder ...`. Do that:

```bash
scopecraft doctor
```

Now the `project`, `redaction map` and `opencode` lines should be `OK`. The `opencode` line must say `opencode models lists only scopecraft/local`: that means the assistant cannot reach any model except through the proxy. If it is `FAIL`, see Troubleshooting before going on.

To see what a cloud model would receive for a file (after confidential names are hidden), run `scopecraft redact-preview <file>` in the project folder. It changes nothing.

Settings are saved in the project's hidden `.scopecraft` folder. To change them later, run `scopecraft init` again in the folder.

---

## 11. First session

1. Make sure LM Studio's server is running (step 4) and the proxy window is open (step 8).
2. Open **OpenChamber**. Click **+** next to **Projects** and choose the project folder (`acme-widgets` in your home folder).
3. Start a new chat. The model shown at the bottom should be your main model from step 5 followed by `(local, via scopecraft)`, for example `google/gemma-4-26b-a4b-qat (local, via scopecraft)`. If you chose a second model, the model list offers it too; pick it for a chat when you want it. The list also shows `for background tasks only: whichever local model is loaded (via scopecraft)`: OpenCode's background helpers (chat titles, summaries) use it, so they never make LM Studio swap models and never go to the cloud because of a `/cloud` in your message. Do not chat on it: `/cloud` and the cloud keywords do nothing there.
4. Ask: *How do I call a script include from a client script with GlideAjax?*
   - The assistant searches the documentation (you see a `search_vault` step), usually opens the best note, then answers. A local answer takes from a few seconds to about two minutes.
   - A local model can still name a class or method that does not exist. Check important details against the documentation before you rely on them.
   - The proxy window shows lines such as `event=request project=p-... route=local ... status=200`.
5. Ask: *Record that decision in the project state.*
   - The assistant runs `scopecraft state add ...` and reports an id such as `e-0001`.
   - In Obsidian, open the `projects` folder, then your project's folder, then `mindmap.canvas`: the decision appears on the map.

Chat titles and summaries come back quickly on any model: Scopecraft asks LM Studio to answer those without "thinking" (setting `local.backgroundRequest`, shown when the proxy starts), and a model that does not accept that simply gets them as before. Your own chats are not changed.

To see which models Scopecraft uses, send `/sc-models` in a chat: the proxy answers by itself (no model is asked) and says how to change them. `/sc-models` only shows them; change them with `scopecraft models set` in Terminal. Every cloud approval also names the model the text would go to.

That is a working session. You can also use OpenCode in Terminal instead of OpenChamber: `cd` into the project folder and run `opencode`.

### Optional: cloud check

Only if you chose a cloud provider (step 5), stored its key (step 6), started the proxy with it (step 8), and answered yes to the cloud question (step 10). Use a made-up file, never client code:

1. Create a test file in the project folder:

   ```bash
   echo "var gr = new GlideRecord('x_acme_widget_order'); gr.addQuery('u_acme_priority', 1); gr.query();" > ~/acme-widgets/widget.js
   ```

2. See what would be sent (the made-up names become placeholders such as `<TABLE_1>`):

   ```bash
   cd ~/acme-widgets && scopecraft redact-preview widget.js
   ```

3. In OpenChamber, send a message that **starts with** `/cloud`: */cloud Explain what widget.js does.*
4. Switch to the proxy window. It shows the exact text it would send, a `redaction:` line saying whether the project is confidential and how many names the profile hides, and asks for approval. Type `y` and press Return.
5. The answer appears in OpenChamber with the real names put back.

If you do not answer within 2 minutes, nothing is sent and the assistant shows an error. That is the safe default.

### Test your models before relying on them

You choose the local models and the cloud provider, so quality, speed and reliability depend on your choice, your Mac and your provider's plan. Test them before you use Scopecraft for real work, and again after you change a model:

1. **Local model:** ask three or four questions whose answers you know (for example how to call a script include from a client script, or how to query a table with `GlideRecord`). Check that the assistant searches the documentation, that the answer is right, and that it arrives fast enough for you.
2. **Code:** run any script it writes in a non-production instance before you trust it.
3. **Cloud model** (if you set one up): with the made-up file above, send a few `/cloud` questions. Check the answers, the time they take, and that your plan's limits are enough for how you work.
4. If a model is weak or slow, pick another with `scopecraft models set` and test again.

### Optional: stop OpenCode's own model list download

Every time it runs, OpenCode (inside OpenChamber too) downloads its list of models from `opencode.ai`. That is OpenCode's own traffic, not a request through Scopecraft. Scopecraft's tests saw no chat text go there, but the connection is encrypted, so its content could not be read. Two settings stop it; they also stop OpenCode offering its free online models. They are environment settings, so they cannot go in the project's files.

**For OpenCode in Terminal**, add them to your Terminal settings (one command; run it only once):

```bash
printf '\n# Scopecraft: no OpenCode model list download\nexport OPENCODE_DISABLE_FREE_MODELS=1\nexport OPENCODE_DISABLE_MODELS_FETCH=1\n' >> ~/.zprofile
```

**For OpenChamber opened from the Dock**, tell macOS (these last until you log out or restart the Mac, so run them again after a restart):

```bash
launchctl setenv OPENCODE_DISABLE_FREE_MODELS 1
```

```bash
launchctl setenv OPENCODE_DISABLE_MODELS_FETCH 1
```

Then quit OpenChamber (Cmd + Q), stop OpenCode's background helper so it starts again with the settings, and quit Terminal (Cmd + Q):

```bash
opencode service stop
```

**Check**, in a new Terminal window. First the Terminal settings (this asks a private OpenCode, so it uses this window's settings):

```bash
cd ~ && opencode models --standalone | grep -c '^opencode/'
```

It prints `0`. (Without the settings it prints a number such as `11`: OpenCode's free online models.) Then the background helper, which OpenChamber uses:

```bash
opencode service stop && opencode models | grep -c '^opencode/'
```

It prints `0` too. If the first check says `0` and the second does not, the helper did not get the settings: run the two `launchctl setenv` lines again, then this check again. If the first check does not say `0`, the line in `~/.zprofile` is missing: open a new Terminal window and try again. Then open OpenChamber from the Dock and work as usual. (This optional step is new and has not yet been tried with OpenChamber; if anything stops working, undo it as in step 14.9.)

---

## 12. Day to day

**Each time you work:**

1. Open **LM Studio** and make sure its server is running with the model loaded (step 4).
2. Open a Terminal window and start the proxy (step 8), with the key line first if you use the cloud.
3. Open **OpenChamber** and your project.

**Changes:**

- **Update Scopecraft:** get the new files (download the ZIP again and replace `~/scopecraft` with it, or run `git pull` inside `~/scopecraft`), then `pipx install --force --pip-args="-c $HOME/scopecraft/constraints.txt" ~/scopecraft`. Existing projects keep working. A project's `AGENTS.md` is never overwritten; to get a newer one, delete it and run `scopecraft init` in the project again.
- **Change the models:** `scopecraft models set` in Terminal (or with flags, for example `scopecraft models set --second <id>` or `--no-second`; for the cloud, `--cloud-url <address> --cloud <id>`, just `--cloud <id>` to change the model at the same provider, or `--no-cloud`). It keeps your settings file's comments, saves the old file as `config.yaml.bak`, and updates the model list in each project's `opencode.json`. Then restart the proxy (Ctrl + C, `scopecraft proxy start`) and start a new chat; quit and reopen OpenChamber if its model list did not change. `scopecraft models` shows the current models and whether the running proxy uses them.
- **Change the ServiceNow release:** edit `release:` in `~/.scopecraft/config.yaml`, then `scopecraft vault sync`. The old release's folder stays in the vault until you delete it.
- **Add your own notes:** put markdown files in the `custom` folder inside `~/Obsidian/ServiceNowVault` (create it if missing), then `scopecraft vault reindex`. Search results label them as your own notes, never as official documentation.
- **Leave parts of the documentation out:** set `docs.exclude` in the config (examples are in the file), then `scopecraft vault sync`.
- **Change a project's settings:** run `scopecraft init` in the project again.
- **Redraw a mind map:** `scopecraft mindmap update` in the project.

---

## 13. Troubleshooting

| What you see | Why | What to do |
|---|---|---|
| `zsh: command not found: brew` | Homebrew's "Next steps" commands were not run | Run the three commands in step 1, item 3, then quit and reopen Terminal |
| `scopecraft: command not found` in Terminal | Terminal was not restarted after `pipx ensurepath` | Quit Terminal (Cmd + Q), reopen it; if it persists, run `pipx ensurepath` again and reopen |
| The assistant says `scopecraft` is not found | OpenChamber was open before step 3 | Quit OpenChamber (Cmd + Q) and open it again |
| `doctor`: the global config is invalid | A typo or a curly quote in `config.yaml` | Read the field name in the message and fix that line in `~/.scopecraft/config.yaml`; or rename the file (for example to `config.yaml.old`) and run `scopecraft setup` again |
| `doctor`: `local model server` not reachable or warns about the context | LM Studio's server is off, or the model is loaded with less than 16384 | Redo step 4, items 4 and 5 |
| Answers stop part-way through | Same: context below 16384 | Reload the model with Context Length 16384 (step 4) |
| `doctor` or `proxy start`: `local model server: reachable, but ... is not listed (served: ...)`; or the chat says `Failed to load model ... insufficient system resources` | The main model id in your settings is not the id LM Studio's server uses for the loaded model, so LM Studio tries to load a second copy | Run `scopecraft models set` and pick the model by its number, then stop the proxy (Ctrl + C) and start it again |
| `doctor`: `second local model` not served; or a chat on the second model fails to load it | That model is not downloaded or loaded in LM Studio, or its id changed | Load it in LM Studio (step 4), or change or drop it with `scopecraft models set` |
| A chat says `LM Studio could not load ...: ... insufficient system resources` | The model does not fit in memory next to what is already loaded. Scopecraft unloads only its own other model; models you loaded yourself in LM Studio stay (the message names them) | Unload those models in LM Studio (Developer view, eject), or close other large apps, then send the message again |
| A chat says `this chat uses the second local model (local2), but local.secondModel is not set` | The chat picked the second model, but none is set (or it was removed) | Pick the main model in the chat, or set a second one with `scopecraft models set` and restart the proxy |
| `proxy start`, `init` or `doctor`: `no main local model is set` | Setup was not finished, or `local.model` was removed from the settings | Run `scopecraft models set --main <id>` with an id LM Studio serves (steps 4 and 5) |
| `scopecraft setup`: the config `already exists` | Setup only creates the settings | Use `scopecraft models set` to change the models, or edit the file |
| `proxy start`: the port is already in use | A proxy is already running in another window | Use that window, or stop it there with Ctrl + C first |
| `doctor`: `proxy` not running | The proxy window was closed or stopped | Start it again (step 8) |
| `doctor`: `opencode` FAIL, other models listed | OpenCode's own global settings allow other model providers, which would let requests bypass the proxy | Ask whoever set up OpenCode to remove `provider.use` allow rules from its global config; then run `scopecraft doctor` again |
| `doctor`: `opencode` FAIL, the file points elsewhere | `opencode.json` in the project was edited or copied from another project | Delete `opencode.json` in the project folder and run `scopecraft init` again |
| `doctor`: `opencode` WARN, `opencode models` failed | OpenCode's background service did not start | Run `opencode models` in the project folder to see the error; restart the Mac if it persists |
| `doctor`: the search_vault server command does not exist | Scopecraft was reinstalled differently since the project was set up | Delete `opencode.json` in the project folder and run `scopecraft init` again |
| The assistant does not search the documentation | It decides on its own | Ask it to search the docs first |
| A new chat keeps the title `New session` for a long time, or LM Studio stays busy after an answer | A "thinking" model is naming the chat; it ignored the no-thinking setting (`local.backgroundRequest`), or that setting was turned off | Check the line `background requests` when the proxy starts; keep the default `{reasoning_effort: none}`, or pick a second model that does not think |
| A request is refused with `the request is about ... tokens, more than local.maxContextTokens` (code `context_overflow`; the proxy log shows `route=none` and `trigger=context_overflow`) | The conversation got too long for the local model, and the cloud is off. It often happens right after a long answer was cut off and OpenCode asked the model to continue | Type `/compact` in the chat and ask again, or start a new chat |
| The proxy log shows `cloud=blocked reason=...` | The request was kept off the cloud (see below) | Depends on the reason |

Reasons in the proxy log (`reason=...`) and what to do:

- `no_project_id`, `unknown_project`, `invalid_project_id`, `project_missing`, `project_invalid`, `project_id_mismatch`, `registry_unusable`: the proxy could not tell which project the request came from, so it answers locally and never uses the cloud. Run `scopecraft init` in the project folder again, then `scopecraft doctor`.
- `allow_cloud_false`, `cloud_disabled`: the cloud is off for this project or for everything. That is your setting, not an error.
- `cloud_not_configured`: no cloud provider is set up, so everything stays local. To add one, run `scopecraft models set` (step 5) and store its key (step 6).
- `cloud_no_key`: the proxy has no key. Its window says why when it starts (no Keychain item, or the macOS prompt was denied or not answered). Store the key as in step 6, stop the proxy (Ctrl + C) and start it again, then click **Allow**.
- `no_allowed_model`: the project's `allowedCloudModels` setting leaves no model to use.
- `trigger_disabled`: `/cloud` was used, but asking for the cloud is turned off in `cloud.triggers`.
- `settings_weakened`: since the proxy started, the project's settings or its redaction profile were changed in a way that hides less (for example the project is no longer confidential, the cloud was turned on, or a name was removed from the profile). The proxy blocks the cloud for that project so nobody, including the assistant, can loosen it unnoticed. If you made the change, stop the proxy (Ctrl + C) and start it again; if you did not, undo it.
- `too_large_minute`, `day_limit`, `limit_wait_timeout`, `cloud_too_large`, `cloud_rate_limited`: the request does not fit your plan's limits (the `cloud.max...` settings, step 6). Continue locally, try later, or raise the settings if your plan allows more.
- `approval_denied`, `approval_timeout`, `approval_error`: you said no, did not answer in time, or the approval could not be asked. Nothing was sent.
- `redaction_map_not_ignored`: the project's list of hidden names could be saved into git. Add a line `.scopecraft/` to the project's `.gitignore` file.
- `redaction_map_outside_project`: `redactionMapPath` in the project's `.scopecraft/project.json` points outside that `.scopecraft/` folder, or `.scopecraft/` is a link to another folder (for example in iCloud). Set it back to `./.scopecraft/redaction.map.json`, and keep `.scopecraft/` a real folder in the project.
- Other `redaction_...` reasons: hiding confidential names failed (for example a password it could not replace, an image, or a confidential tool name). Nothing was sent.
- `cloud_key_rejected`, `cloud_client_blocked`: your provider refused the key, or its firewall refused the request. Run `scopecraft doctor` while the proxy runs; create a new key if needed (step 6).

---

## 14. Removing everything

Use this when you are done testing, to leave the Mac as it was before. There are two levels:

- **A. Remove Scopecraft and everything it created** (steps 14.1 to 14.3). Keep this if you want to keep LM Studio, Obsidian, OpenChamber, OpenCode or Homebrew for other things.
- **B. Also remove every tool installed for it** (steps 14.4 to 14.9), so nothing from this guide is left.

**Read before you start:**

- The `rm -rf` commands below **delete permanently**, without using the Trash. Copy each command exactly as it is and do not add spaces or change anything.
- Some steps say "only if it was not there before you started". The test report (`setup-test-report.md`, section "About your Mac") lists what was already installed. If you are unsure, skip that step.
- A command that says `No such file or directory` just means that thing is already gone. That is fine.
- If you used other folders than the guide (for example, you changed `docs.vaultPath` in the settings, or set up real project folders), remove those as well (step 14.3).

### 14.1 Stop everything

1. In the proxy's Terminal window, press **Ctrl + C**.
2. Quit **OpenChamber**, **LM Studio** and **Obsidian** (click each one, then **Cmd + Q**). LM Studio can keep running in the menu bar: click its icon at the top right of the screen and choose **Quit**.
3. Stop OpenCode's background service:

   ```bash
   opencode service stop
   ```

### 14.2 Remove Scopecraft and its data

Remove the `scopecraft` command:

```bash
pipx uninstall scopecraft
```

Remove the settings, redaction profile, documentation download, search index and project list (the hidden `.scopecraft` folder in your home folder):

```bash
rm -rf ~/.scopecraft
```

Remove the documentation vault and the project mind maps:

```bash
rm -rf ~/Obsidian/ServiceNowVault
```

```bash
rmdir ~/Obsidian
```

(`rmdir` only removes a folder that is empty. If you keep other Obsidian vaults in that folder, it says `Directory not empty` and leaves it alone.)

Remove the Scopecraft source folder and the test project:

```bash
rm -rf ~/scopecraft
```

```bash
rm -rf ~/acme-widgets
```

Remove the cloud key from the Keychain (only if you stored one in step 6):

```bash
security delete-generic-password -s scopecraft-cloud
```

Then delete the key at your provider too (usually on an **API Keys** page in its console). If you do not want the account any more, delete it there as well.

Remove the GitHub sign-in that git saved in the Keychain, only if you got the files with git (step 3, Way 2), git asked you for a token, and you had not used git with GitHub on this Mac before (otherwise this signs your own git out of GitHub):

```bash
printf 'protocol=https\nhost=github.com\n\n' | git credential reject
```

Then delete the token on GitHub too: on github.com, click your picture (top right) > **Settings** > **Developer settings** > **Personal access tokens**, and delete the one you made for this.

### 14.3 Other project folders

If you ran `scopecraft init` in any other folder, delete these from each of them (or the whole folder, if it was only for testing): the hidden `.scopecraft` folder, `opencode.json` and `AGENTS.md`. For example, for a folder `~/my-project`:

```bash
rm -rf ~/my-project/.scopecraft ~/my-project/opencode.json ~/my-project/AGENTS.md
```

**Level A is done here.** For level B, continue.

### 14.4 Remove LM Studio and the downloaded model

Only if LM Studio was not on the Mac before you started. This also frees the space of the model (about 8 to 15 GB).

1. In Finder, open **Applications** and drag **LM Studio** to the Trash.
2. Remove its models and settings:

   ```bash
   rm -rf ~/.lmstudio
   ```

   ```bash
   rm -rf ~/Library/Application\ Support/LM\ Studio ~/Library/Logs/LM\ Studio
   ```

   ```bash
   rm -f ~/Library/Preferences/ai.elementlabs.lmstudio.plist
   ```

### 14.5 Remove OpenChamber

Only if it was not there before.

1. In Finder, open **Applications** and drag **OpenChamber** to the Trash.
2. Remove its data:

   ```bash
   rm -rf ~/Library/Application\ Support/OpenChamber ~/Library/Application\ Support/openchamber ~/.config/openchamber
   ```

   ```bash
   rm -rf ~/Library/Caches/dev.openchamber.desktop ~/Library/Caches/dev.openchamber.desktop.ShipIt ~/Library/Caches/@openchamberelectron-updater
   ```

   ```bash
   rm -rf ~/Library/HTTPStorages/dev.openchamber.desktop ~/Library/Logs/OpenChamber
   ```

   ```bash
   rm -f ~/Library/Preferences/dev.openchamber.desktop.plist
   ```

### 14.6 Remove Obsidian

Only if it was not there before.

1. In Finder, open **Applications** and drag **Obsidian** to the Trash.
2. Remove its settings:

   ```bash
   rm -rf ~/Library/Application\ Support/obsidian
   ```

   ```bash
   rm -f ~/Library/Preferences/md.obsidian.plist
   ```

### 14.7 Remove OpenCode and pipx

Only if they were not there before.

```bash
brew uninstall opencode-v2
```

```bash
brew untap anomalyco/tap
```

```bash
rm -rf ~/.local/share/opencode ~/.config/opencode ~/.cache/opencode ~/.local/state/opencode
```

```bash
brew uninstall pipx
```

```bash
rm -rf ~/Library/Application\ Support/pipx ~/Library/Caches/pipx
```

Remove the hidden helper folders if they are now empty (folders that still hold other programs' files are left alone):

```bash
rmdir ~/.local/bin ~/.local/share ~/.local/state ~/.local ~/.config ~/.cache
```

Some of these may say `Directory not empty` or `No such file or directory`; that is fine.

`brew uninstall pipx` also removes the Python Homebrew installed for it, and may warn that some `openssl` configuration files were not removed (you can remove the folder it names with `rm -rf`, or leave it). If `python3 --version` printed a Homebrew Python before you started (step 1 may have replaced it), `python3` may now run Apple's older one; link Homebrew's back with `brew unlink python@3.14 && brew link python@3.14` (use the version you had).

### 14.8 Remove Homebrew and git

Only if Homebrew was not there before. This removes Homebrew and everything installed with it (including the Python that pipx used):

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/uninstall.sh)"
```

It asks you to confirm (type `y`) and for your Mac password. At the end it may list leftover files it could not remove; remove them as it says, or leave them if unsure. Then remove Homebrew's caches and logs:

```bash
rm -rf ~/Library/Caches/Homebrew ~/Library/Logs/Homebrew
```

**Git and Apple's command line tools:** only if `git --version` did not work before you started (step 1). This needs your Mac password:

```bash
sudo rm -rf /Library/Developer/CommandLineTools
```

### 14.9 Undo the Terminal settings, and clean up

Homebrew (step 1), pipx (step 3) and sometimes LM Studio added lines to two hidden settings files in your home folder. Open each one in TextEdit:

```bash
open -e ~/.zprofile
```

```bash
open -e ~/.zshrc
```

(If one says it does not exist, skip it.) In TextEdit, delete only these lines, if you see them, and save with **Cmd + S**:

- a line containing `brew shellenv`, and an empty line just above it;
- a line starting with `# Created by` that mentions `pipx`, and the line right after it containing `.local/bin`;
- if LM Studio added it (it can do so by itself): the lines from `# Added by LM Studio CLI (lms)` to `# End of LM Studio CLI section`, including the `.lmstudio/bin` line between them;
- if you did the optional step at the end of step 11: the line `# Scopecraft: no OpenCode model list download` and the two `export OPENCODE_DISABLE_...` lines after it. Also run `launchctl unsetenv OPENCODE_DISABLE_FREE_MODELS` and `launchctl unsetenv OPENCODE_DISABLE_MODELS_FETCH`.

Leave every other line alone. If a file did not exist before you started and is now empty, you can delete it (for example `rm ~/.zprofile`).

Finally:

1. In your **Downloads** folder, delete the installers and ZIP files you downloaded for this guide.
2. Empty the **Trash** (Finder > Empty Trash).
3. Quit Terminal and open it again. Check that the commands are gone (each should say `command not found`, for the tools you removed):

   ```bash
   scopecraft --version
   ```

   ```bash
   opencode --version
   ```

   ```bash
   brew --version
   ```

**What cannot be removed this way.** macOS itself keeps small traces that no app uninstall clears: entries in the system logs, the list of recently opened apps and files, and records that apps were downloaded and opened. They hold no Scopecraft data, settings or project content.
