# sift

**See what fills your Mac's disk and what can be made again. Move what you don't need to the Trash, and undo it if you change your mind.** sift runs on your Mac and opens in your browser.

> **Today's sift can still lose files, and parts of this page are ahead of it.** On `main`, the + on a row for loose files takes the whole folder around them. A crash, a full disk or a second sift running at the same time can damage the record that Undo needs. Until this is fixed, try sift on files you have a copy of, and check the Trash before you empty it.
>
> The text and pictures come from a newer build. Today's sift has no Whole folders, for example. Its Undo brings back everything in its record, not only the newest emptying. It also does not check whether something new is in the old place, so look there before you press it.

```bash
uvx --refresh --from git+https://github.com/JacopKane/sift sift
```

![A survey running. The map fills with folders, then the plan appears as a list of rows with a verdict and a size.](media/scan.gif)

The real survey takes longer. This film speeds up the reading of the folders and shortens the wait for the model.

https://github.com/user-attachments/assets/3e3655f6-ee9a-4787-99d5-7c3ef9de2e07

The video has captions and goes from the first screen to Undo, without Ask. It speeds up the reading of the folders too, and shortens the waits for the model and the duplicate search.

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

The pictures and films show a made-up home folder. The model in them is OpenAI's `gpt-5.4-mini`, while sift's default is Google's `gemini-3.1-flash-lite`. The picture of the notice in step 2 was taken without a key. A model can judge the same thing differently in the next survey, so some counts differ from picture to picture.

### 1. Choose a place

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="media/start-dark.png">
  <img src="media/start-light.png" alt="The first screen. It asks where to look and offers folders on this Mac, such as Downloads and Desktop.">
</picture>

Pick one of these, or drop any folder on the box to look at it. Only this first screen takes drops. A dropped folder sends nothing to a model. With a key, picking a place sends the model the names, paths, sizes and ages of what no rule could name, whatever this screen says. [The full list](#what-leaves-your-mac) is further down.

### 2. Read the plan

![The plan. The map is on the left, the rows are in the middle and the Trash panel is on the right.](media/plan.png)

Each row shows a verdict, a size on disk and how long ago something in it was last opened or changed. Point at a row and press its info button to see where it is and how to get it back. When the model gave the verdict, its reason is there too.

**Suggestions** holds what rebuilds itself, by a rule or in the model's opinion, and duplicate copies once you look for them. The model can be wrong, so look before you take a row. **Everything else** starts closed. It holds what needs your decision and what can't be replaced. **Whole folders** is for taking a project or another folder in one piece, as [step 5](#5-fill-the-trash-panel-and-empty-it) shows.

![A notice above the plan that says how many things went unjudged and why.](media/not-judged.png)

If the model does not answer, or there is no key, you keep the survey and what the rules found. What nobody judged gets no row of its own. Without a key, the list has rows only for what the rules know, for duplicates and for whole folders. A whole folder also takes what nobody judged in it. You can survey again for the rest.

### 3. Ask in plain words

![Someone types a request to delete the screenshots on the desktop. The model lists five screenshots and says why. Add all 5 puts them in the Trash panel.](media/ask.gif)

Type *"delete the screenshots on my desktop"*. The model looks through the survey and lists matching files, with its reason. Nothing moves yet. You add one file or all of them to the Trash panel. Ask needs a model.

### 4. Find duplicates

![A stack of identical files, opened to show the one that is kept and its copies.](media/duplicates.png)

Press **Also look for duplicates**. sift compares the contents of files with the same length, on your Mac. It marks the oldest file to keep and offers the copies. Nothing stops you from also taking the kept file, alone or with its folder, so check the Trash panel before you press **Empty**.

### 5. Fill the Trash panel and empty it

![Two rows go into the Trash panel. Empty counts down and is cancelled once. The second time, the rows leave the list and the map.](media/basket.gif)

Press **+** on a row or drag it to the panel. **Empty** counts down five seconds, and you can cancel. Then what can move goes to the macOS Trash.

![The group Whole folders, with a + on each row. recipe-app is taken. In the Trash panel it has a ?, and under it are the sizes and names of what rebuilds itself, what can't be replaced and what is not yet judged.](media/whole-folder.png)

Under **Whole folders**, one **+** takes a project with everything in it. Most other folders that the list shows in pieces are there too.

You see what you picked. The panel shows the verdict of everything you pick, and the record keeps it. A whole folder with mixed verdicts gets a **?** and a list of its parts by verdict, with sizes and the names of the biggest. Everything in the folder goes along, even what was added after the survey.

### 6. Undo

![Undo says what it brings back, then the two rows return to the list and the map.](media/undo.gif)

Above the buttons, sift says what the next Undo brings back. Each press puts back one emptying, the newest one from which something can still come back. Undo still works after you restart sift.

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
- **No verdict refuses you.** It is your disk. sift says no when it can't move something safely, when the page is out of date, or when a file or folder has become something else, such as a link. When something does not move or come back, sift says why.
- **sift does not check for edits.** A file you changed after the survey goes along. A whole folder goes with the new files in it.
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

sift answers only on `127.0.0.1`, and only its own page may use it. A website open in your browser cannot make it survey or move things, and cannot show it in a hidden frame. Other programs on your Mac still can, so press Ctrl-C when you are done. A link to sift with a folder in it, such as `/?root=/`, still opens the page, and the page then surveys that folder and may ask the model.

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

- **A row can stand for several folders**, such as each `node_modules` in a project folder. **+** takes one of them. Empty, then press **+** again for the next.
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
