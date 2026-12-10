# sift

**See what fills your Mac's disk and what can be made again. Move what you don't need to the Trash, and undo it if you change your mind.** sift runs on your Mac and opens in your browser.

> **Today's sift can still lose a file.** If an app saves a file at the very moment Undo puts something back in the same place, Undo can replace that file. Try sift on files you have a copy of, and check the Trash before you empty it.

```bash
uvx --refresh --from git+https://github.com/JacopKane/sift sift
```

![A survey running. The map fills as sift reads the folders. Then the plan appears, with a notice about what went unjudged and rows with a verdict and a size.](media/scan.gif)

This film runs in real time on a small made-up folder, without a key. A real survey takes longer.

## Start it

You need a Mac, git and [uv](https://docs.astral.sh/uv/getting-started/installation/). The command above starts sift. `--refresh` makes uv look for the newest version. Press Ctrl-C in the terminal to stop sift.

sift works without a key. Rules name the folders they know, and the rest stays unjudged. A model can judge more of it if you set a key first. Gemini is the default.

**With a key, names and full paths go to the model.** Read [what leaves your Mac](#what-leaves-your-mac) before you set one.

Google sets rules on which keys may be used where. Read [its Gemini API terms](https://ai.google.dev/gemini-api/terms) before you use a Gemini key.

```bash
export GOOGLE_API_KEY=your-key
```

The same line works in a `.env` file in the folder you start sift from. The terminal says at the start whether sift has a key.

To survey a folder at once, add it to the end of the command, such as `sift ~/Projects`. `sift /` surveys the whole startup disk. Write the full path or start with `~`, not `sift .`. With a short path the rules for places such as `~/.ssh` do not match, and Undo later works only from the same start folder.

## The tour

The pictures and the film show a made-up home folder. They were taken without a key, so only the rules judge.

### 1. Choose a place

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="media/start-dark.png">
  <img src="media/start-light.png" alt="The first screen. It asks where to look and offers folders on this Mac, such as Downloads and Desktop.">
</picture>

Pick one of these, or drop any folder on the box to look at it. Only this first screen takes drops. A dropped folder sends nothing to a model. With a key, picking a place sends the model the names, paths, sizes and ages of what no rule could name, whatever this screen says. [The full list](#what-leaves-your-mac) is further down.

### 2. Read the plan

![The plan. At the top, a notice says that 20 things went unjudged because sift has no key. Below it are the Ask box and the rows. The map is on the left and the Trash panel is on the right.](media/plan.png)

Each row shows a verdict, a size and how long ago something in it was last opened or changed. Point at a row and press its info button to see where it is and how to get it back. When the model gave the verdict, its reason is there too.

**Suggestions** holds what rebuilds itself, by a rule or in the model's opinion, and duplicate copies once you look for them. The model can be wrong, so look before you take a row. **Everything else** starts closed. It holds what needs your decision and what can't be replaced.

If the model does not answer, or there is no key, you keep the survey and what the rules found. A notice above the list says how many things went unjudged and why. What nobody judged gets no row of its own. Without a key, the list has rows only for what the rules know and for duplicates. You can survey again for the rest.

### 3. Ask in plain words

Type *"delete the screenshots on my desktop"*. The model looks through the survey and lists matching files, with its reason. Nothing moves yet. You add one file or all of them to the Trash panel. Ask needs a model.

### 4. Find duplicates

![Duplicates in a Downloads folder. The row Harbour Festival Promo.mov ×2, 1.0 GB, is open. It marks Harbour Festival Promo.mov to keep and Harbour Festival Promo copy.mov as a copy.](media/duplicates.png)

Press **Also look for duplicates**. sift compares the contents of files with the same length, on your Mac. It marks the oldest file to keep and offers the copies. Nothing stops you from also taking the kept file, alone or with its folder, so check the Trash panel before you press **Empty**.

### 5. Fill the Trash panel and empty it

![After Empty. At the top, sift says it moved 136.7 MB to the Trash. The Trash panel is empty.](media/basket.png)

Press **+** on a row or drag it to the panel. **Empty** counts down five seconds, and you can cancel. Then what can move goes to the macOS Trash.

The panel shows the verdict of everything you pick, and the record keeps it.

### 6. Undo

![After Undo. At the top, sift says it put 1 back.](media/undo.png)

Undo puts back everything in the record that can still come back, newest first. What can't go back stays in the Trash and in the record, so a later Undo can try again. Undo still works after you restart sift.

## The verdicts

A 12 GB `node_modules` and 12 GB of holiday photos look the same on a size chart. One comes back with `npm install`. The other is gone. So sift sorts by what you can get back.

| | Verdict | What it means |
|---|---|---|
| ↺ | **rebuilds itself** | A command or an app makes it again. |
| ? | **needs a decision** | It is mixed or unclear, so look first. |
| ✕ | **can't be replaced** | Nothing makes it again. You can still take it. |

Rules come first. In a survey, the model gets only what no rule could name. **Ask** can look at every file the survey lists.

```mermaid
flowchart TD
    A[sift reads names, sizes and dates] --> B{{Does a rule know it?}}
    B -- yes --> V[A row with a verdict]
    B -- no, 40 largest --> M[One question to the model]
    B -- no, the rest --> N[No row]
    M -- answer --> V
    M -- no answer --> N
```

The rules are a plain list in [`catalog.yaml`](sift/catalog/catalog.yaml). Some verdicts are fixed there on purpose. A `src` folder next to a `package.json` can't be replaced, whatever a model says. In a test, two models disagreed about a `src` folder. One said that `npm run build` brings it back, but a build needs the source and does not make it.

## What Empty and Undo do with a file

```mermaid
flowchart TD
    A[Trash panel] -- Empty --> B[5 seconds to cancel]
    B --> C[sift writes down the old place]
    C --> D{{Can it move in one step?}}
    D -- no --> E[It stays]
    D -- yes --> F[macOS Trash]
    F -- Undo --> G{{Is the old place free?}}
    F -- you empty it --> J[Gone]
    G -- yes --> H[Back]
    G -- no --> I[Still in the Trash]
```

- **sift does not delete your files.** It renames them into the Trash. You get the space back when you empty the Trash in Finder.
- **No verdict refuses you.** It is your disk. sift says no when it can't move something safely, when the page is out of date, or when a file or folder has become another kind of thing, such as a link. When something does not move or come back, sift says why.
- **sift does not check for edits.** A file you changed after the survey goes along, and so does a different file or folder with the same name.
- **Undo is sift's own, not the Finder's.** Things get names such as `0000-photos` in the Trash. Use Undo in sift and not Put Back in Finder. Keep the `~/.sift` folder, because Undo needs the record in it.
- **Undo does not overwrite.** If something new is in the old place, the old copy stays in the Trash. Only an empty folder makes room for a folder.
- **The record is yours.** It is in `~/.sift/record.json` and says what moved, from where and with which verdict.

## What leaves your Mac

```mermaid
flowchart TD
    subgraph mac[Your Mac]
        B[File contents, dropped folders, duplicate search] ~~~ A[Survey and Ask]
    end
    A -- paths, names, sizes, ages,<br/>file types, counts, your words --> M[Model provider]
    A -- the same, if tracing is on --> L[LangSmith]
```

What has no arrow stays on your Mac. sift never sends file contents to the model. The full paths it sends hold your user name and your folder names.

- **A survey** sends up to 40 things that no rule could name. When you pick Documents, Desktop or Pictures itself, that includes things inside it. Each one goes with its full path, size, age, number of files, up to 6 file types and the names of up to 5 of its largest files.
- **Ask** sends your words, totals by file type, and the full path, name and size of the 10 largest files and of the files it looks up, up to 60 for each lookup. It can also look into folders that a rule named, such as Documents or `~/.ssh`.
- **Free Gemini keys.** Google may use what a free key sends to improve its products, and people may read it. Google says to send nothing personal. [Its terms](https://ai.google.dev/gemini-api/terms) have other rules for the European Economic Area, Switzerland and the United Kingdom.
- **Keys from other tools count.** sift uses a key from your environment or from a `.env` file in the start folder. Even when the terminal says there is no key, its model library can find one such as `GEMINI_API_KEY`. With `GOOGLE_GENAI_USE_VERTEXAI=true`, a Google Cloud login is enough.
- **To run without a model**, run `export SIFT_PROVIDER=none` before you start sift. No provider has that name, so nothing is sent. The terminal says "no key for none", and a survey still shows what the rules know. If something is left, the page says that the model could not be reached. Ask says that the model could not answer.
- **LangSmith** gets the same names, paths and words if its tracing is on in your environment.

sift answers only on `127.0.0.1`, and only its own page may use it. A website open in your browser cannot make it survey or move things, and cannot show it in a hidden frame. Other programs on your Mac still can, so press Ctrl-C when you are done. A link on another website that names a folder, such as `/?root=/`, opens sift's first screen and surveys nothing. Typing the same address still surveys at once, and so do a bookmark, starting sift with a folder, and a link from another program on your Mac, such as a mail app.

## What it costs

| Action | Model calls |
|---|---|
| Survey, with a key | 1, or 0 when the rules name everything |
| Ask | about 3 to 6 for each question |
| Drop a folder, find duplicates, Empty, Undo | 0 |

sift can repeat a call that failed. After something moves, it uses the answers it already has. With a folder in the command, each reload of the page surveys and asks the model again.

<details>
<summary><b>Switch the model</b></summary>

Gemini, OpenAI and Claude work the same way. Set the provider, the model and its key together.

```bash
export SIFT_PROVIDER=openai          # or google_genai, anthropic
export SIFT_MODEL=gpt-5.4-mini
export OPENAI_API_KEY=your-key       # or GOOGLE_API_KEY, ANTHROPIC_API_KEY
```

</details>

## Known limits

- **A row such as `source` gives one folder per press**, even when it stands for one in each project. Empty, then press **+** again for the next. A row that rebuilds itself, such as `node_modules`, goes whole in one press.
- **A dropped folder is only for looking.** The browser reads its names and sizes, up to 50,000 files. Only rules that go by folder name, such as `node_modules`, judge it, and nothing in it can go to the Trash. Choose a place or name the folder in the command to do more.
- **Ask finds files, not folders.**
- **Another disk.** sift moves things only within one disk, so things on an external drive stay.
- **Only the 40 largest unknown things are judged.** Smaller ones get no row.
- **Duplicates** smaller than 4 KB are skipped. Comparing a file that is only in the cloud downloads it.
- **Leave the `uv cache` row alone when you started sift with `uvx`.** uv keeps the running sift in that cache, so taking it can break sift and its Undo.
- **Not built yet:** judging by file contents, knowing that an archive is a backup, rules for Windows and Linux, and a native app.

## If something goes wrong

- **The space did not come back.** Empty the Trash in Finder.
- **Something stayed.** The box above the list says why.
- **A folder looks empty or too small.** macOS may block it. Give your terminal Full Disk Access in System Settings > Privacy & Security, then start sift again.
- **The port is in use.** sift takes the next free one and prints it. With `--port` it stops instead.
- **It looks like an older version.** Start it with `--refresh`.

<details>
<summary><b>Developing</b></summary>

```bash
uv sync && uv run sift
uv run pytest -m "not slow"          # no key needed
uv run playwright install chromium   # once, for the tests that click the page
uv run pytest -m slow                # uses the real model, which costs money
cd web && npm install && npm run build
```

Tests come first, in Gherkin, and nothing is mocked. See [CLAUDE.md](CLAUDE.md).

</details>

## License

[MIT](LICENSE). Keep the copyright line.
