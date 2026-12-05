# World format reference

A **world** is a folder of plain-text files that describes one invented person's Google account at one moment: their mail, calendar, files, chats, tasks, and contacts.

The files are written in **YAML**, a plain-text format for structured data that uses indentation and `key: value` pairs. When an episode starts, the **compiler** (`compile_world` in `src/tweval/worlds.py`) reads the folder and builds the account the mock serves (a `WorkspaceState`, defined in `src/tweval/state.py`). Before you run anything else, `uv run tw world check` runs the **linter** (`lint_world`, in the same file), a checker that reads every world and lists what is wrong with it.

Every snippet on this page is taken from the example world in `worlds/jiayi_ong/`. Jiayi Ong is an invented producer at an invented game studio. There are two kinds of snippet:

- A snippet whose first line is `# worlds/jiayi_ong/<file>` is that whole file, or a shortened version of it. Taken together these snippets are a small world of their own: copy each one into a new folder under the file name on its first line, and `tw world check` passes.
- A snippet whose first line starts with `# from` is a few lines only. It says which file it is from and what else it needs.

`tests/test_world_format_doc.py` checks both: every snippet line really is in the example world, and the whole-file snippets really do pass the check together. The same test file tries out the statements in section 6.

The example shows the format. Do not reuse its content. Your worlds need their own people, jobs, and data.

---

## 1. Folder layout

Each world is one folder inside `worlds/`.

```text
worlds/jiayi_ong/
  persona.yaml            # required: who the person is, their timezone, the frozen clock, the seed
  people.yaml             # optional: colleagues, contacts, chat bots, when colleagues are busy
  drive.yaml              # optional: shared drives, folders, and files that are not Docs, Sheets, or Slides
  gmail.yaml              # optional: labels, threads, messages, drafts, filters
  calendar.yaml           # optional: calendars and events
  tasks.yaml              # optional: task lists and tasks
  chat.yaml               # optional: spaces, direct messages, threads, messages
  docs/                   # optional: one file per Google Doc
    launch_runbook.yaml
    playtest_plan.yaml
  sheets/                 # optional: one file per Google Sheet
    bug_triage.yaml
    ...
  slides/                 # optional: one file per Google Slides deck
    showcase_pitch.yaml
    ...
```

What the code does with this layout:

- **A folder is a world only if it contains `persona.yaml`.** A folder without one is not treated as a world. `tw world check` skips it silently: no error, no warning, and it is not counted. If your new world is missing from the output, check that file name first. (If no folder under `worlds/` has a `persona.yaml`, the command prints `No worlds found` and fails.)
- **The folder name is the name of the world.** It is what a task puts in `TaskDef.persona`, and what the mock is given when an episode is created. `persona.yaml` has a `persona` field too. Leave it out, or keep it equal to the folder name.
- **The six top-level files are optional, and their names are fixed.** A missing file counts as empty. The compiler opens exactly `people.yaml`, `drive.yaml`, `gmail.yaml`, `calendar.yaml`, `tasks.yaml`, and `chat.yaml`. A file called `tasks.yml` is not read, and nothing tells you so.
- **In `docs/`, `sheets/`, and `slides/`, every file ending in `.yaml` or `.yml` becomes one file in Drive.** They are read in alphabetical order of file name. A missing subfolder is fine.
- **Every file must be a YAML mapping at the top level** (`key: value` pairs), or be empty.

---

## 2. Start with `persona.yaml`

`persona.yaml` says who owns the account, what kind of account it is, and the exact moment the world is frozen at.

```yaml
# worlds/jiayi_ong/persona.yaml
persona: jiayi_ong
name: Jiayi Ong
role: Producer
organization: Kopi Cat Games
email: jiayi@kopicatgames.sg
account_type: workspace
domain: kopicatgames.sg
city: Singapore
country: SG
timezone: Asia/Singapore
currency: SGD
locale: en-SG
now_iso: "2028-08-16T09:30:00+08:00"
world_seed: tweval-example-jiayi-ong-kopi-cat-2028
```

| Field | Required | What it is |
| --- | --- | --- |
| `name` | Yes | The owner's display name. |
| `email` | Yes | The owner's address. It is also the ID of their primary calendar. |
| `timezone` | Yes | An **IANA timezone** name, the `Region/City` kind, such as `Asia/Singapore`. |
| `now_iso` | Yes | The moment the world is frozen at, in **ISO 8601** form with a UTC offset (`+08:00`) or `Z`. |
| `world_seed` | Yes | Any text. Every ID in the world is computed from it, so give each world its own. |
| `persona` | No | Defaults to the folder name. |
| `account_type` | No | `workspace` (the default) or `personal`. Anything else is a compile error. |
| `domain` | No | For a `workspace` account it defaults to the part of `email` after the `@`. The email must end in `@` plus this domain. |
| `locale` | No | Defaults to `en-US`. Sheets are given it with an underscore (`en_SG`). |
| `role` | No | Copied onto the owner's person record. If `people.yaml` also gives the owner a role, the two must be equal. |
| `organization`, `city`, `country`, `currency` | No | Notes for the human reader. The compiler does not use them, and no tool shows them. |

A `personal` account stands for an ordinary consumer Gmail address. It has no company directory and no shared drives. The linter rejects a `personal` world that lists anyone under `directory` or `domain_contacts`, or that defines `shared_drives`.

### The frozen clock

A world is frozen at `now_iso`, so that "today", "tomorrow", and "next Tuesday" mean the same dates in every episode.

- **What the assistant is told.** The system prompt gives the local weekday, date, time, and timezone. For this world the line reads `Current local time: Wednesday, 2028-08-16 09:30 (Asia/Singapore).`
- **`now_iso` must carry an offset or `Z`.** Without one the linter reports `now_iso must include offset or Z`.
- **Write an offset on every other time as well.** Singapore is `+08:00` all year. In a zone with daylight saving the offset changes during the year, and a time without an offset is easy to get wrong.
- **The primary calendar's `time_zone` must equal `timezone`.** The linter checks this.

### What a time you leave out becomes

| Where | Field | If you leave it out |
| --- | --- | --- |
| Drive file or folder | `created_time` | `now_iso` |
| Drive file or folder | `modified_time` | the same file's `created_time` |
| Drive revision | `modified_time` | the file's `modified_time` |
| Drive comment | `created_time` | the file's `created_time` (a reply: its comment's `created_time`) |
| Gmail message or draft | `date` | `now_iso` |
| Calendar event | `created`, `updated` | `now_iso` |
| Task | `updated` | the task's `completed_at` if it has one, otherwise `now_iso` |
| Task list | `updated` | `now_iso` |
| Chat message | `create_time` | `now_iso` |
| Chat space | `create_time` | `now_iso` |
| Chat space | `last_active_time` | the later of the newest message's `create_time` and the space's `create_time` |
| Chat space | `last_read_time` | empty, which makes every message from other people unread |

Two of these catch people out. An email with no `date` arrived at the very moment the world is frozen. A chat space with no `create_time` was created at `now_iso`, and so it counts as active right now, whatever the dates of its messages. Write the dates.

### The clock during an episode

Nothing moves the clock while the assistant reads. When a tool call stamps a time on something (the date of a new draft, a task's `updated`, a file's `modified_time`), the mock uses the next second after `now_iso`: the first stamp in an episode is `now_iso` plus one second, the next is plus two, and so on (`tick_iso` in `state.py`). That makes every run of the same calls produce the same times.

Not every change stamps a time. In the mock, adding a Gmail label to a thread or removing one, creating a label or a filter, moving a thread to the bin, and marking a chat space as read all change the world without advancing this clock. A call that changes nothing, such as updating a task to the title it already has, does not advance it either.

### Which dates are checked

Only two kinds of time are ever parsed when a world is compiled and linted: `now_iso`, and the `date` of Gmail messages and drafts. A Gmail date without an offset is taken to be in the persona's timezone, and one that is not a date at all is a compile error.

Every other time is copied into the world as the text you wrote: event `start` and `end`, task `due` and `deadline`, Drive times, Chat times. `tw world check` does not notice an impossible date such as 31 February, an event that ends before it starts, or text that is not a date at all. The mistake only shows later, as an error or a strange answer when a tool reads that object. Read your dates twice.

---

## 3. Names you write, IDs the compiler makes

Real Google accounts identify files, messages, events, and spaces by long strings that cannot be guessed. If a world used easy IDs like `file_1`, a model could learn to guess IDs when it should be searching for them.

So you never write an ID. You give each object a short readable name, its **`ref`**, such as `launch_runbook` or `capture_trailer_footage`. When the world is compiled:

1. **IDs are made.** For every `ref`, `IdMint` (`src/tweval/ids.py`) computes an ID of the right shape with **HMAC-SHA256**, a keyed hash, from `world_seed`, the kind of object, and the object's name (its `ref`; for a person, their email address).
2. **Names are replaced.** Wherever a file refers to another object by name (section 4), the ID is put in.

Because the ID depends on `world_seed`:

- In one world, the same `ref` gives the same ID in every run, so episodes can be repeated exactly.
- In two worlds with different seeds, the same `ref` gives different IDs, so nothing can be memorised from one account to the next.

### Refs must be unique within a kind, and the compiler will not always tell you

Two objects of the same kind with the same `ref` get the same ID, and the later one silently replaces the earlier. There is no error and the check passes. With two events both called `lunch_grace`, the world simply has one event fewer, and it is the second one that survives.

Docs, Sheets, Slides, and the files in `drive.yaml` are one kind for this purpose. A Sheet and a Doc with the same `ref` end up as one file.

In some cases the two IDs come out different and you do get an error, `Duplicate symbol registration for ...`: a folder and a file with the same `ref`; the same slide `ref` in two decks; the same chat message `ref` in two spaces; a thread and a standalone message with the same `ref`. Do not rely on it. Make every `ref` unique within its kind. Starting a ref with the name of its parent is an easy way: the example world calls the messages of the thread `isabel_string_session` `isabel_string_session_m1` and `isabel_string_session_m2`.

### What the IDs look like

| Object | Shape of the ID |
| --- | --- |
| Drive file or folder | `1` followed by 32 letters, digits, `-`, or `_` |
| Shared drive | `0A` followed by 17 such characters |
| Drive revision, permission, comment | `0B` plus 30 characters; 20 digits starting with `1`; `AAAB` plus 12 characters |
| Docs tab | `t.` plus 12 hexadecimal digits |
| Sheets tab (`sheetId`) | a whole number of at least 10,000,000 |
| Slides page or element | `g`, 12 hexadecimal digits, `_0_`, 2 hexadecimal digits |
| Gmail message, thread | `19` plus 14 hexadecimal digits |
| Gmail draft, label, filter | `r-` plus 19 digits; `Label_4` plus 8 digits; `ANe1Bm` plus 34 characters |
| Calendar event | 26 characters from `0` to `9` and `a` to `v` |
| Secondary calendar | `c_`, 64 hexadecimal digits, `@group.calendar.google.com` |
| Task list, task | 22 letters, digits, `-`, or `_` |
| Chat user | `users/` plus 21 digits starting with `10` |
| Chat space, direct message | `spaces/AAQA` plus 7 characters; `spaces/` plus 11 characters |
| Chat message | the space's ID, `/messages/`, 11 characters, `.`, 11 characters |

A few fixed values that Google itself defines may be written as they are: the Gmail system labels (`INBOX`, `SENT`, `DRAFT`, `TRASH`, `SPAM`, `STARRED`, `IMPORTANT`, `UNREAD`, `CHAT`, and the five `CATEGORY_` labels), the default task list `~default`, the permission ID `anyoneWithLink`, and email addresses.

Most objects also accept an `id:` key, and the compiler will use what you write there. Do not use it. The linter only catches hand-made IDs that look hand-made (section 6).

### The symbol table

The compiler keeps every pair of `kind:ref` and ID in the world's **symbol table** (`world.symbols`). A verifier uses it to find the object it has to inspect, for example `ctx.symbols.resolve("task:capture_trailer_footage")`. That way neither the world files nor the verifiers contain an ID.

---

## 4. Pointing at other objects: `@kind:ref` and `{{...}}`

Since you never write IDs, there are two ways to point at another object.

### A whole value: `@kind:ref`

When a value is exactly `@kind:ref`, the compiler replaces the whole value with that object's ID. Put it in quotes, because YAML does not allow a plain value to start with `@`.

```yaml
# from worlds/jiayi_ong/tasks.yaml
# Needs a task list with the ref `launch_prep` and a task with the ref `prepare_playtest`.
# Both are in the same file. The whole file is in section 5.
    task_list: "@task_list:launch_prep"
    parent: "@task:prepare_playtest"

# from worlds/jiayi_ong/docs/launch_runbook.yaml
# Needs the folder `saltwind_production` and the shared drive `studio_drive` from drive.yaml.
parent: "@folder:saltwind_production"
shared_drive: "@shared_drive:studio_drive"

# from worlds/jiayi_ong/calendar.yaml
# Needs the calendar `milestones_cal`, defined in the same file.
    calendar: "@calendar:milestones_cal"
```

A value that has exactly this form is always treated as a reference. If no such object exists, the world does not compile: `Unresolved symbolic reference: @task_list:no_such_list`.

Four names exist in every world before any file is read:

- `@person:self`: the owner's Chat user ID
- `@folder:root` (also `@file:root`): the owner's My Drive
- `@calendar:primary`: the owner's primary calendar, which is their email address
- `@task_list:default`: the default task list, `~default`

All the kinds:

| Reference | Created by |
| --- | --- |
| `@person:<ref>` | Every entry with a `ref` in `people.yaml`. Gives the person's Chat user ID. |
| `@email:<ref>` | The same entries. Gives the person's email address. |
| `@shared_drive:<ref>` | `shared_drives` in `drive.yaml`. |
| `@folder:<ref>` | `folders` in `drive.yaml`. |
| `@file:<ref>` | Every folder, every entry under `files`, and every Doc, Sheet, and Slides deck. |
| `@doc:<ref>`, `@sheet:<ref>`, `@slides:<ref>` | Files in `docs/`, `sheets/`, `slides/`. Without a `ref` key, the ref is the file name without its ending. |
| `@doc_tab:<doc>/<tab>` | Tabs of a Doc. The tab ref defaults to `main` when the Doc has no `tabs` list, otherwise to `tab_0`, `tab_1`, and so on. |
| `@sheet_tab:<sheet>/<tab>` | Tabs of a Sheet. Defaults to `sheet1` when the Sheet has no `tabs` list, otherwise to `tab_0`, `tab_1`, and so on. |
| `@slide:<deck>/<slide>` | Slides of a deck. Defaults to `slide_1`, `slide_2`, and so on. A slide with its own `ref` can also be written `@slide:<slide>`. |
| `@speaker_notes:<deck>/<slide>` | The speaker notes text box of a slide. |
| `@slide_element:<ref>` | A slide element that has a `ref`. |
| `@revision:<file>/<rev>`, `@comment:<file>/<comment>` | Revisions and comments of a file. One with its own `ref` can also be written without the file part. |
| `@label:<ref>` | `user_labels` in `gmail.yaml`. |
| `@thread:<ref>` | `threads` in `gmail.yaml`. A standalone message that names no thread also creates a thread under its own ref. |
| `@message:<ref>` (also `@msg:<ref>`) | Every Gmail message. Inside a thread the ref defaults to `<thread>_m0`, `<thread>_m1`, and so on. |
| `@draft:<ref>`, `@filter:<ref>` | `drafts` and `filters` in `gmail.yaml`. |
| `@calendar:<ref>`, `@event:<ref>` | `calendars` and `events` in `calendar.yaml`. |
| `@task_list:<ref>`, `@task:<ref>` | `task_lists` and `tasks` in `tasks.yaml`. |
| `@space:<ref>` | `spaces` and `dms` in `chat.yaml`. |
| `@chat_thread:<space>/<thread>` | Threads in `chat.yaml`. One with its own `ref` can also be written `@chat_thread:<thread>`. |
| `@chat_message:<ref>` | Messages in `chat.yaml`. |

### Inside a sentence: `{{...}}`

`@kind:ref` only works as a whole value. To put a link, a name, or an address inside a longer text (an email body, a task note, a slide), use a template in double braces.

```yaml
# from worlds/jiayi_ong/tasks.yaml
# Needs the file `store_page_copy` from drive.yaml.
    notes: "Eight shots, 16:9. Copy is in {{url:file:store_page_copy}}."

# from worlds/jiayi_ong/slides/showcase_pitch.yaml
# Needs the person `nurul_aziz` from people.yaml.
      - "Contact: {{name:nurul_aziz}}, {{email:nurul_aziz}}"

# from worlds/jiayi_ong/calendar.yaml
# Needs the Doc `launch_runbook` from docs/.
    description: "10:00 Singapore time on Lumo Store and Arcta. Runbook: {{url:doc:launch_runbook}}"
```

| Template | Becomes |
| --- | --- |
| `{{url:<kind>:<ref>}}` | The web address of a file, in the form that fits its type (Doc, Sheet, Slides deck, folder, or other file). |
| `{{slide_url:<deck>/<slide>}}` | A link to one slide. `{{slide_url:<slide>}}` works for a slide with its own `ref`. |
| `{{name:<person ref>}}` | The person's name. `{{name:self}}` is the owner. |
| `{{email:<person ref>}}` | The person's email address. `{{email:self}}` is the owner's. |
| `{{id:<kind>:<ref>}}` | The bare ID of an object. |

References and templates are processed in every text value of every file except `persona.yaml`. Keys are never processed. When something is wrong the world does not compile:

- a template that names an object that does not exist: `Unresolved symbolic reference: @doc:no_such_doc`
- a template of an unknown form, or the name or email of an unknown person: `Unresolved template interpolation: {{name:nobody}}`
- a `{{` or `}}` left over after all templates are replaced: `Malformed template braces in ...`

Single braces are ordinary text. `{see the form}` is fine.

The same templates work in the prompts of a task (`TaskDef.turns`), where they are replaced before the prompt is sent.

---

## 5. File by file

Three things hold for every file below.

- **A key the compiler does not know is ignored, without a message.** If you write `locaton:` on an event, the check passes and the event has no location. Check spellings against the lists here.
- **A key with no value counts as not written.**
- **A field marked "required" is required by the code, but the linter does not report it nicely when it is missing.** See section 6.

### `people.yaml`

The people the owner knows: colleagues, contacts, people who only ever appear as senders, and Chat apps. It can also say when colleagues are busy.

```yaml
# worlds/jiayi_ong/people.yaml (shortened)
directory:
  - ref: jiayi_ong
    name: Jiayi Ong
    email: jiayi@kopicatgames.sg
    is_self: true
    department: Production
    role: Producer
    phone: "+65 6555 0131"
  - ref: arjun_menon
    name: Arjun Menon
    email: arjun@kopicatgames.sg
    department: Engineering
    role: Lead Programmer
    phone: "+65 6555 0134"
  - ref: daniel_koh
    name: Daniel Koh
    email: daniel@kopicatgames.sg
    department: Engineering
    role: Gameplay Programmer
  - ref: siti_rahim
    name: Siti Rahim
    email: siti@kopicatgames.sg
    department: QA
    role: QA Lead
    phone: "+65 6555 0137"
  - ref: nurul_aziz
    name: Nurul Aziz
    email: nurul@kopicatgames.sg
    department: Marketing
    role: Marketing Lead
    phone: "+65 6555 0139"

chat_apps:
  - ref: build_bot
    name: Build Bot
    email: buildbot@kopicatgames.sg

contacts:
  - ref: isabel_fernandez
    name: Isabel Fernandez
    email: isabel@isabelfernandezmusic.com
    role: Composer (contract)
    phone: "+65 9555 0148"

external:
  - ref: daniel_khoo
    name: Daniel Khoo
    email: daniel.khoo@gamedeckasia.com
    role: Staff Writer, GameDeck Asia

colleague_busy:
  arjun_menon:
    - summary: Engine upgrade pairing with Daniel
      start: "2028-08-17T14:00:00+08:00"
      end: "2028-08-17T17:00:00+08:00"
  siti_rahim:
    - start: "2028-08-18T09:30:00+08:00"
      end: "2028-08-18T12:00:00+08:00"
```

**The owner is already there.** The owner's person record is created from `persona.yaml` before this file is read, so it cannot be missing. An entry with the owner's email is merged into that record. Use it to give the owner a `ref`, a department, and a phone number. Writing `is_self: true` on it is not needed, but it makes the file easier to read. What the linter rejects is a second person marked `is_self: true` (`expected exactly 1 is_self PersonRecord, found 2`), and an owner entry whose name or role differs from `persona.yaml`.

**The list a person is in decides where they can be found.**

| List | Meaning | Found by |
| --- | --- | --- |
| `directory` | A colleague in the company directory. | `people.search_directory_people` |
| `domain_contacts` | A contact the organisation shares with everyone. | the same tool, when it is asked for that source |
| `contacts` | Someone saved in the owner's personal contacts. | `people.search_contacts` |
| `chat_apps` | A Chat app (a bot). | neither search |
| `external` | Someone known only by name and address. | neither search |
| `people` | No flags are set for you. Write them yourself. | depends on the flags |

Whichever list a person is in, the mock knows their name, and uses it for example for the sender of a chat message.

The same email in two lists is one person, with the flags of both. This is how a colleague can also be a personal contact. Give such a person the same name, role, and phone number in both entries.

**Fields of a person:** `name` (required for anyone but the owner), `email`, `ref` (needed for `@person:`, `@email:`, `{{name:}}`, and `{{email:}}`), `department`, `role`, `phone`, and the flags the lists set for you: `user_type` (`HUMAN` or `BOT`), `directory_source` (`DOMAIN_PROFILE` or `DOMAIN_CONTACT`), `in_personal_contacts`.

**`colleague_busy`** maps a person's `ref` or email to a list of times they are busy. Each entry needs `start` and `end`; `summary` defaults to `Busy`. Each person listed gets a calendar of their own that the owner can only see as free or busy, which is what `calendar.suggest_time` reads.

### `drive.yaml`

Shared drives, folders, and files that are not Docs, Sheets, or Slides: text files, CSV files, PDFs, images. The owner's My Drive always exists.

```yaml
# worlds/jiayi_ong/drive.yaml (shortened)
shared_drives:
  - ref: studio_drive
    name: Kopi Cat Studio Drive
    creator: darren@kopicatgames.sg
    create_time: "2026-03-02T10:00:00+08:00"
    restrictions:
      domainUsersOnly: false
      driveMembersOnly: false

folders:
  - ref: saltwind_production
    title: Saltwind Production
    shared_drive: "@shared_drive:studio_drive"
    owner: jiayi@kopicatgames.sg
    created_time: "2026-03-02T10:20:00+08:00"
  - ref: saltwind_qa
    title: Saltwind QA
    shared_drive: "@shared_drive:studio_drive"
    owner: siti@kopicatgames.sg
    created_time: "2026-06-15T09:00:00+08:00"
  - ref: saltwind_marketing
    title: Saltwind Marketing
    shared_drive: "@shared_drive:studio_drive"
    owner: nurul@kopicatgames.sg
    created_time: "2027-01-11T14:30:00+08:00"

files:
  - ref: cert_requirements
    title: Arcta Certification Requirements Summary.txt
    mime_type: text/plain
    parent: "@folder:saltwind_production"
    shared_drive: "@shared_drive:studio_drive"
    owner: arjun@kopicatgames.sg
    created_time: "2028-07-20T16:00:00+08:00"
    modified_time: "2028-08-09T15:10:00+08:00"
    content: |
      Arcta certification requirements, summarised from Devika Schmidt's checklist.

      1. Build size on disc must be under 8 GB.
      2. The game must resume from suspend in under 5 seconds.
      3. Save data must survive a power cut during autosave.
      4. All text must fit the screen in every shipped language.
      5. The age rating certificate must be on file before the build is reviewed.
    comments:
      - ref: suspend_question
        content: "Is the 5 second resume limit measured from the home screen or from the button press?"
        author_email: daniel@kopicatgames.sg
        created_time: "2028-08-10T10:05:00+08:00"
        replies:
          - content: "From the button press. Devika confirmed it on the checklist thread."
            author_email: jiayi@kopicatgames.sg
            created_time: "2028-08-10T11:30:00+08:00"

  - ref: playtest_signups
    title: Playtest Signups 19 Aug.csv
    mime_type: text/csv
    parent: "@folder:saltwind_qa"
    shared_drive: "@shared_drive:studio_drive"
    owner: siti@kopicatgames.sg
    created_time: "2028-08-12T09:15:00+08:00"
    modified_time: "2028-08-15T17:05:00+08:00"
    content: |
      name,slot,played_sailing_games_before
      Aaron Lim,A,yes
      Bernice Tay,A,no
      Chong Wei Han,B,yes
      Deepa Pillai,B,no
```

- **`shared_drives`**: `ref` and `name` are required. Optional: `creator`, `create_time`, `restrictions`, `capabilities`, `hidden`. Not allowed in a `personal` account.
- **`folders`**: `ref` and `title` are required, plus any of the shared fields below.
- **`files`**: `ref` and `title` are required. `mime_type` defaults to `application/octet-stream`. The content is `content` (text) or `content_b64` (bytes in base64). Plus any of the shared fields below.

**Shared fields.** These work on folders, on files, and at the top of every file in `docs/`, `sheets/`, and `slides/`.

- **Where it is.** `parent` is the folder it is in (`parents` takes a list). `shared_drive` is the shared drive it belongs to. With neither, it is in My Drive. With only `shared_drive`, it is at the top of that drive. `shared_drive` is not inherited from the parent folder: write it on every folder and file that lives in a shared drive, as the example does.
- **Who and when.** `owner` defaults to the persona's email. `last_modifying_user_email` defaults to `owner`. `created_time` and `modified_time` are in the table in section 2.
- **Flags and notes.** `description`, `trashed`, `starred`, `shared_with_me`, `read_only`, `read_only_reason`, `is_accessible` (default `true`), `published`, `published_auto`, `published_outside_domain`, `published_url`.
- **`permissions`**: a list of `{ role, type, email, display_name, domain, allow_file_discovery }`. `role` defaults to `reader` and `type` to `user`. `type: anyone` makes it a link anyone can open. You rarely need to list the owner: a file outside a shared drive always gets an `owner` permission, and a file in a shared drive with no `permissions` at all gets an `organizer` permission for its `owner`. A file in a shared drive that does list permissions gets exactly the ones listed.
- **`revisions`**: a list of `{ ref, modified_time, modifier_email, content or content_b64, keep_forever }`. A Doc, Sheet, or deck with none gets one automatically.
- **`comments`**: a list of `{ ref, content, author_email, created_time, status, quoted_content, anchor, assignee_email, replies }`. `content` is required. `author_email` defaults to the file's owner and `status` to `OPEN`. Each reply is `{ content, author_email, created_time, action }`, where `content` is required and `author_email` defaults to the persona.

### `docs/*.yaml`

One file per Google Doc. Only `title` is required. Without a `ref` key, the ref is the file name without its ending.

A Doc can be written with a list of `tabs`:

```yaml
# worlds/jiayi_ong/docs/launch_runbook.yaml
ref: launch_runbook
title: Saltwind Launch Runbook
parent: "@folder:saltwind_production"
shared_drive: "@shared_drive:studio_drive"
owner: jiayi@kopicatgames.sg
created_time: "2028-06-05T10:00:00+08:00"
modified_time: "2028-08-11T17:20:00+08:00"
permissions:
  - role: organizer
    type: user
    email: jiayi@kopicatgames.sg
  - role: writer
    type: user
    email: darren@kopicatgames.sg
  - role: writer
    type: user
    email: arjun@kopicatgames.sg
  - role: reader
    type: user
    email: nurul@kopicatgames.sg
tabs:
  - ref: main
    title: Runbook
    body:
      - heading: 1
        text: "Saltwind Launch Runbook"
      - "Owner: Jiayi Ong. Last reviewed with Darren and Arjun on 11 August 2028."
      - heading: 2
        text: "Certification"
      - "The certification build is 0.9.4. It is submitted to Arcta on Monday 21 August 2028."
      - bullet: true
        text: "Arcta's review takes up to 5 business days."
      - bullet: true
        text: "If the build fails, the resubmission window opens on Monday 4 September."
      - heading: 2
        text: "Day-one patch"
      - "The day-one patch is locked on Friday 1 September 2028. After the lock, only fixes signed off by Siti go in."
      - bullet: true
        text: "The patch must stay under 500 MB."
      - heading: 2
        text: "Store page"
      - "Store page copy and screenshots go live on Thursday 14 September, four weeks before launch."
      - heading: 2
        text: "Launch day"
      - "Saltwind launches on Thursday 12 October 2028 at 10:00 Singapore time, on Lumo Store and on Arcta."
      - "Jiayi runs the launch call. Nurul posts the announcement. Arjun watches crash reports for the first six hours."
```

Or, for a Doc with one tab, with `body` at the top level. The tab is then called `Tab 1` and its ref is `main`:

```yaml
# worlds/jiayi_ong/docs/playtest_plan.yaml
ref: playtest_plan
title: Saltwind External Playtest Plan
parent: "@folder:saltwind_qa"
shared_drive: "@shared_drive:studio_drive"
owner: siti@kopicatgames.sg
created_time: "2028-08-07T11:00:00+08:00"
modified_time: "2028-08-15T16:30:00+08:00"
body:
  - heading: 1
    text: "Saltwind External Playtest Plan"
  - runs:
      - text: "When: "
        bold: true
      - text: "Saturday 19 August 2028, 2:10 PM to 5:10 PM, in the studio playtest room."
  - "Testers play the Prologue demo build on Arcta dev kits. Each tester gets a S$20 food court voucher."
  - heading: 2
    text: "Slots"
  - table:
      - ["Slot", "Time", "Testers"]
      - ["A", "2:10 PM to 3:25 PM", "7"]
      - ["B", "3:55 PM to 5:10 PM", "7"]
  - heading: 2
    text: "On the day"
  - bullet: true
    text: "Every tester signs a consent form before play starts."
  - bullet: true
    text: "Siti runs the room. Daniel takes notes on where people get stuck."
  - runs:
      - text: "Sign-up list: "
      - text: "Playtest Signups 19 Aug"
        link: "{{url:file:playtest_signups}}"
```

- **Top level**: `title`, `ref`, the shared Drive fields, and either `tabs` or `body`.
- **A tab**: `ref`, `title`, `body`, and optionally `headers`, `footers`, `footnotes` (each a mapping from a name of your choice to a block or a list of blocks), `named_ranges` (a list of `{ name, start_index, end_index }`), and `document_style`.
- **A block in `body`** is one of:
  - a plain string: a normal paragraph;
  - a mapping with `text`: add `heading: 1` to `heading: 6` for a heading, or `bullet: true` for a bullet (`bullet: { list_id, nesting_level }` for a nested one);
  - a mapping with `runs`: one paragraph made of pieces with different formatting, each `{ text, bold, italic, underline, link }`;
  - a mapping with `table`: a list of rows, each a list of cell texts.

### `sheets/*.yaml`

One file per Google Sheet. Only `title` is required.

```yaml
# worlds/jiayi_ong/sheets/milestone_budget.yaml
ref: milestone_budget
title: Saltwind Milestone 4 Budget
parent: "@folder:saltwind_production"
shared_drive: "@shared_drive:studio_drive"
owner: jiayi@kopicatgames.sg
created_time: "2028-07-03T09:00:00+08:00"
modified_time: "2028-08-14T12:15:00+08:00"
tabs:
  - ref: budget
    title: Budget
    frozen_row_count: 1
    rows:
      - ["Category", "Budgeted (SGD)", "Spent (SGD)", "Remaining (SGD)"]
      - ["Localisation", 18000, 11350, "=B2-C2"]
      - ["Music", 12000, 9000, "=B3-C3"]
      - ["QA contractors", 9500, 4200, "=B4-C4"]
      - ["Trade show", 7000, 0, "=B5-C5"]
    cells:
      A6: "Total"
      B6:
        formula: "=SUM(B2:B5)"
        value: 46500
        formatted: "46500"
        note: "Agreed with Brightreef on 3 July."
      C6: "=SUM(C2:C5)"
      "5,3": "=SUM(D2:D5)"
named_ranges:
  - ref: spent_column
    name: SpentSoFar
    range:
      sheet_title: Budget
      startRowIndex: 1
      endRowIndex: 5
      startColumnIndex: 2
      endColumnIndex: 3
```

- **Top level**: `title`, `ref`, the shared Drive fields, `tabs` (a Sheet with none gets one empty tab called `Sheet1`), and `named_ranges`.
- **A tab**: `ref`, `title`, `rows`, `cells`, and optionally `row_count` (default 1000), `column_count` (default 26), `frozen_row_count`, `merges`, `banded_ranges`, `basic_filter`, `conditional_format_rules`, `protected_ranges`.
- **`rows`** is the grid, starting at cell A1: a list of rows, each a list of values.
- **`cells`** is laid over `rows`, one cell at a time. The key says which cell, in one of two ways:
  - the usual spreadsheet name, such as `B6`;
  - `"row,column"`, both counted from 0. `"5,3"` is the sixth row and the fourth column, which is D6. (`"0,0"` is A1.)
- **A value** is a number, a string, `true` or `false`, or a mapping `{ formula, value, formatted, format, note }`. A string that starts with `=` is a formula. A formula written this way is stored without a result, and the mock works the result out when a tool reads the cell. The mapping form is for when you want a note or a format on the cell.
- **`named_ranges`**: a list of `{ ref, name, range }`. In `range`, `sheet_title` is replaced by that tab's ID, and the other keys are copied as written.

### `slides/*.yaml`

One file per Google Slides deck. Only `title` is required.

```yaml
# worlds/jiayi_ong/slides/showcase_pitch.yaml
ref: showcase_pitch
title: Saltwind Showcase Pitch
parent: "@folder:saltwind_marketing"
shared_drive: "@shared_drive:studio_drive"
owner: nurul@kopicatgames.sg
created_time: "2028-07-18T10:00:00+08:00"
modified_time: "2028-08-08T16:45:00+08:00"
permissions:
  - role: organizer
    type: user
    email: nurul@kopicatgames.sg
  - role: writer
    type: user
    email: jiayi@kopicatgames.sg
  - role: reader
    type: user
    email: haruki.tanabe@brightreefpublishing.com
slides:
  - ref: cover
    title: "Saltwind"
    subtitle: "Showcase pitch | Kopi Cat Games"
    body:
      - "A hand-drawn sailing adventure"
      - "Launching 12 October 2028 on Lumo Store and Arcta"
    speaker_notes: "Open with the 30 second port clip before saying anything."
  - ref: demo
    title: "Play the demo: First Voyage"
    body:
      - "First Voyage is a 40 minute slice of the opening chapter"
      - "Free on Lumo Store from 28 August"
    speaker_notes: "Mention that First Voyage saves carry over to the full game."
  - ref: timeline
    title: "Where we are"
    elements:
      - ref: timeline_table
        table:
          - ["Milestone", "Date"]
          - ["Certification submitted", "21 August"]
          - ["First Voyage demo live", "28 August"]
          - ["Launch", "12 October"]
    speaker_notes: "Keep this slide short."
  - ref: ask
    title: "What we are asking for"
    body:
      - "A featured slot in the October showcase"
      - "Contact: {{name:nurul_aziz}}, {{email:nurul_aziz}}"
    speaker_notes: "Close on the launch date."
```

- **Top level**: `title`, `ref`, the shared Drive fields, `slides` (a deck with none gets one blank slide), and optionally `page_size` (`{ width, height }`; the default is the usual 16:9 size), `layouts`, `masters`.
- **A slide**: `ref`, `title`, `subtitle`, `body` (a string, or a list of strings that become lines), `speaker_notes`, `is_skipped`, and `elements`.
- **An element** has an optional `ref` and is one of: `table` (a list of rows of cell texts), `image_url`, or `text` (a text box).
- A slide `ref` must be unique across all decks in the world, not just within its own deck (section 3).

### `gmail.yaml`

Labels, threads, messages, drafts, and filters. The system labels listed in section 3 always exist.

```yaml
# worlds/jiayi_ong/gmail.yaml (shortened)
user_labels:
  - ref: contractors
    name: Contractors
  - ref: publisher
    name: Publisher

threads:
  - ref: isabel_string_session
    subject: "String session for the main theme"
    messages:
      - ref: isabel_string_session_m1
        sender: isabel@isabelfernandezmusic.com
        to:
          - jiayi@kopicatgames.sg
        cc:
          - darren@kopicatgames.sg
        date: "2028-08-14T11:15:00+08:00"
        labels:
          - INBOX
          - "@label:contractors"
        body_text: |
          Hi Jiayi,

          I have booked the string quartet for the main theme. The session is on
          Thursday 24 August, 10:00 AM to 1:00 PM, at Tembusu Sound in Kallang.
          You and Darren are welcome to sit in. There is room for two in the
          control room.

          Isabel
      - ref: isabel_string_session_m2
        sender: jiayi@kopicatgames.sg
        to:
          - isabel@isabelfernandezmusic.com
        cc:
          - darren@kopicatgames.sg
        date: "2028-08-14T13:02:00+08:00"
        labels:
          - SENT
        body_text: |
          Lovely, thank you. I will come along and bring a capture of the opening
          so the players can see what they are scoring.

          Jiayi

  - ref: farid_key_art
    subject: "Key art v3"
    messages:
      - ref: farid_key_art_m1
        sender: farid@faridosmanart.com
        to:
          - jiayi@kopicatgames.sg
          - huimin@kopicatgames.sg
        date: "2028-08-12T10:30:00+08:00"
        labels:
          - INBOX
          - "@label:contractors"
        body_text: |
          Hi both,

          Key art v3 is attached. I pushed the lighthouse further back and warmed
          up the sails as Hui Min asked. Tell me if the logo space is wide enough.

          Farid
        attachments:
          - ref: key_art_png
            filename: saltwind_key_art_v3.png
            mime_type: image/png
            content_b64: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="

messages:
  - ref: lumo_partner_digest
    sender: partner-digest@lumostore.games
    to:
      - jiayi@kopicatgames.sg
    subject: "Lumo Store partner digest: August"
    date: "2028-08-01T07:00:00+08:00"
    labels:
      - INBOX
      - CATEGORY_UPDATES
    body_text: |
      This month: new wishlist reporting, changes to demo page layouts, and
      the dates for the October showcase.

drafts:
  - ref: farid_feedback_draft
    to:
      - farid@faridosmanart.com
    subject: "Re: Key art v3"
    thread: "@thread:farid_key_art"
    date: "2028-08-15T18:20:00+08:00"
    body_text: |
      Hi Farid,

      This is nearly there. Two small things from Hui Min and me:

filters:
  - ref: publisher_mail_filter
    criteria:
      from: "@brightreefpublishing.com"
    action:
      addLabelIds:
        - "@label:publisher"
```

- **`user_labels`**: `ref` and `name` are required. Optional: `message_list_visibility`, `label_list_visibility`, `color_text`, `color_bg`.
- **`threads`**: `ref` is required. `subject` is used by every message in the thread that has none of its own. `messages` is the list of its messages.
- **`messages`** (top level): messages that are a thread of their own. `ref` is required.
- **A message**: `sender` (defaults to the persona's email), `to`, `cc`, `bcc` (a string or a list), `subject`, `date`, `labels`, `body_text`, `body_html`, `snippet` (defaults to the first 160 characters of the body), `in_reply_to`, `references`, and `attachments`.
- **Labels are not added for you.** A message with no `labels` is in no mailbox at all: not the inbox, not sent mail. Write `INBOX` on mail that should be in the inbox, `UNREAD` on unread mail, and `SENT` on mail the owner sent. A message labelled `SENT` must have the owner as `sender`.
- **An attachment**: `filename` is required. Optional: `ref`, `mime_type`, `content` or `content_b64`, `drive_file_id` (a reference to a Drive file), `size`.
- **`drafts`**: `ref` is required. The fields are those of a message, plus `thread` to make it a reply in an existing thread. The label `DRAFT` is added for you. The sender must be the owner.
- **`filters`**: `ref`, `criteria`, and `action`, the last two copied as written. Labels named in `addLabelIds` and `removeLabelIds` must exist.
- **`vacation`**: an optional mapping for Gmail's out-of-office reply, copied as written.

### `calendar.yaml`

Calendars and events. The owner's primary calendar always exists under the ref `primary`.

```yaml
# worlds/jiayi_ong/calendar.yaml (shortened)
calendars:
  - ref: primary
    summary: Jiayi Ong
    time_zone: Asia/Singapore
  - ref: milestones_cal
    summary: Saltwind Milestones
    time_zone: Asia/Singapore
    description: Dates the whole studio works towards. Jiayi keeps it up to date.

events:
  - ref: daily_standup
    summary: Saltwind standup
    start: "2028-08-14T10:00:00+08:00"
    end: "2028-08-14T10:15:00+08:00"
    location: Main room
    recurrence: "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    attendees:
      - email: jiayi@kopicatgames.sg
        responseStatus: accepted
      - email: arjun@kopicatgames.sg
        responseStatus: accepted
      - email: siti@kopicatgames.sg
        responseStatus: accepted
      - email: huimin@kopicatgames.sg
        responseStatus: accepted

  - ref: external_playtest
    summary: "External playtest: Saltwind Prologue"
    start: "2028-08-19T14:00:00+08:00"
    end: "2028-08-19T17:00:00+08:00"
    location: Studio playtest room
    description: "14 testers in two slots. Plan: {{url:doc:playtest_plan}}"
    attendees:
      - email: jiayi@kopicatgames.sg
        responseStatus: accepted
      - email: siti@kopicatgames.sg
        responseStatus: accepted
      - email: daniel@kopicatgames.sg
        responseStatus: accepted

  - ref: launch_day
    calendar: "@calendar:milestones_cal"
    summary: Saltwind launch day
    start: "2028-10-12"
    end: "2028-10-13"
    all_day: true
    description: "10:00 Singapore time on Lumo Store and Arcta. Runbook: {{url:doc:launch_runbook}}"
```

- **`calendars`**: `ref` is required. Optional: `summary` (defaults to the persona's name), `time_zone` (defaults to the persona's), `description`, `access_role` (defaults to `owner`), `background_color`, `foreground_color`, `selected`, `hidden`. An entry with `ref: primary` changes the settings of the primary calendar. Any other entry is a further calendar of the owner's.
- **`events`**: `ref`, `summary`, `start`, and `end` are required. `calendar` says which calendar the event is on and defaults to the primary one.
- **More event fields**: `location`, `description`, `all_day`, `time_zone`, `status` (default `CONFIRMED`), `event_type` (default `DEFAULT`; also `FOCUS_TIME`, `OUT_OF_OFFICE`, `WORKING_LOCATION`), `organizer_email` (defaults to the persona), `organizer_name`, `creator_email`, `attendees` (a list of `{ email, responseStatus, displayName, optional }`), `recurrence`, `recurring_event_id`, `original_start_time`, `attachments`, `conference_data`, `transparency`, `visibility`, `color_id`, `working_location_properties`, `focus_time_properties`, `out_of_office_properties`, `task_id`, `use_default_reminders`, `override_reminders`, `guest_permissions`.
- **An all-day event** has `all_day: true`, a date as `start`, and the following day as `end`. The launch day in the example starts on `2028-10-12` and ends on `2028-10-13`, and the mock lists it on 12 October only.
- **A repeating event** is written once, with `recurrence` set to a rule in the iCalendar form (`RRULE:...`). The mock works out the single occurrences when events are listed.
- Calendars for busy colleagues are not written here. They come from `colleague_busy` in `people.yaml`.

### `tasks.yaml`

Task lists and tasks. The default list always exists.

```yaml
# worlds/jiayi_ong/tasks.yaml (shortened)
task_lists:
  - ref: default
    title: My Tasks
    is_default: true
  - ref: launch_prep
    title: Launch Prep

tasks:
  - ref: capture_trailer_footage
    task_list: "@task_list:launch_prep"
    title: Capture trailer gameplay footage
    notes: "Use build 0.9.4 on the capture PC. Hui Min wants 4 minutes of open sea and 2 of the port."
    due: "2028-08-18"

  - ref: send_age_rating
    task_list: "@task_list:launch_prep"
    title: Upload age rating certificate to the Arcta partner portal
    deadline: "2028-08-18"

  - ref: prepare_playtest
    title: Get the studio ready for Saturday's playtest
    due: "2028-08-18"

  - ref: print_consent_forms
    parent: "@task:prepare_playtest"
    title: Print 14 consent forms

  - ref: send_milestone_3_build
    task_list: "@task_list:launch_prep"
    title: Send the milestone 3 build to Brightreef
    status: COMPLETED
    completed_at: "2028-08-09T17:20:00+08:00"
```

- **`task_lists`**: `ref` and `title` are required. The entry with `ref: default` (or `is_default: true`) is the default list, and here it only sets that list's title.
- **`tasks`**: `ref` and `title` are required. `task_list` says which list the task is on and defaults to the default list.
- **Dates.** `due` is the day the task is scheduled for, which the Tasks tools call `scheduledDate`. `deadline` is a separate date, which the tools call `deadlineDate`. A task can have either, both, or neither.
- **A finished task** has `status: COMPLETED` and a `completed_at` time.
- **A subtask** has `parent` set to its parent task.
- **More task fields**: `notes`, `deleted`, `hidden`, `position`, `time_zone` (defaults to the persona's), `recurrence_rule`, `drive_attachment`, `links`, `assignment_info`. Without `position`, tasks are in the order they are written.

### `chat.yaml`

Google Chat: named spaces, direct messages, and what was said in them.

```yaml
# worlds/jiayi_ong/chat.yaml (shortened)
spaces:
  - ref: build_release
    display_name: Build and Release
    space_type: SPACE
    description: Nightly builds, certification candidates, and release blockers.
    create_time: "2027-11-02T10:00:00+08:00"
    last_read_time: "2028-08-15T18:00:00+08:00"
    memberships:
      - person: "@person:jiayi_ong"
        role: ROLE_MANAGER
      - person: "@person:arjun_menon"
      - person: "@person:daniel_koh"
      - person: "@person:siti_rahim"
      - person: "@person:build_bot"
    threads:
      - ref: capture_pc
        messages:
          - ref: capture_pc_m1
            sender: daniel@kopicatgames.sg
            text: "Heads up: the capture PC is tied up with the engine upgrade tests until Monday evening."
            create_time: "2028-08-15T11:20:00+08:00"
            reactions:
              - emoji: "👍"
                email: jiayi@kopicatgames.sg
      - ref: cert_candidate
        messages:
          - ref: cert_candidate_m1
            sender: arjun@kopicatgames.sg
            text: "Certification candidate 0.9.4 is cut. The nightly should be green by 9."
            create_time: "2028-08-15T16:05:00+08:00"
          - ref: cert_candidate_m2
            sender: "@person:build_bot"
            text: "Nightly build 0.9.4 (2281) passed. 412 tests, 0 failures."
            create_time: "2028-08-15T21:02:00+08:00"
          - ref: cert_candidate_m3
            sender: siti@kopicatgames.sg
            text: "Smoke test on 0.9.4 is clean on PC. Starting on the Arcta kit now."
            create_time: "2028-08-16T08:40:00+08:00"
      - ref: bug_count_ask
        messages:
          - ref: bug_count_ask_m1
            sender: arjun@kopicatgames.sg
            text: "Jiayi, can you post the total open bug count from Siti's triage sheet in here before standup? I need it for the certification risk note."
            create_time: "2028-08-16T09:05:00+08:00"

dms:
  - ref: dm_arjun
    memberships:
      - "@person:jiayi_ong"
      - "@person:arjun_menon"
    create_time: "2027-06-14T09:20:00+08:00"
    last_read_time: "2028-08-15T09:00:00+08:00"
    messages:
      - ref: dm_arjun_m1
        sender: arjun@kopicatgames.sg
        text: "Can you run standup on Monday? I have the dentist at 10."
        create_time: "2028-08-11T17:40:00+08:00"
      - ref: dm_arjun_m2
        text: "Sure, no problem."
        create_time: "2028-08-11T17:44:00+08:00"
      - ref: dm_arjun_m3
        sender: arjun@kopicatgames.sg
        text: "Thanks for covering."
        create_time: "2028-08-14T11:02:00+08:00"
```

- **`spaces`** are named spaces. **`dms`** are direct message conversations, written the same way. `ref` is required.
- **More space fields**: `display_name`, `description`, `guidelines`, `space_type` (set for you: `SPACE` under `spaces`, `DIRECT_MESSAGE` under `dms`; `GROUP_CHAT` is the third kind), `threaded`, `external_user_allowed`, `create_time`, `last_active_time`, `last_read_time`, `notification_setting`, `mute_setting`, `memberships`, `threads`, `messages`.
- **`memberships`**: each entry is a person, written as `"@person:<ref>"` or as an email address, or a mapping `{ person, role, state, create_time }`. `role` defaults to `ROLE_MEMBER` and `state` to `JOINED`. **List the owner.** If a space lists members and the owner is not among them, the mock's Chat tools refuse to read it (`PERMISSION_DENIED`), and the check does not warn you.
- **`threads`**: a list of `{ ref, messages }`. Messages written directly under a space, as in the direct message above, each start a thread of their own.
- **A message**: `text`, and optionally `ref`, `sender` (an email address or `"@person:<ref>"`; defaults to the owner), `create_time`, `last_update_time`, `deleted`, `quoted_message_name` (a reference to another chat message), `reactions` (a list of `{ emoji, email }`), and `attachments` (a list of `{ content_name, content_type, drive_file_id }`).
- **`last_read_time`** decides what is unread: a message from someone else is unread if it was created after it.

---

## 6. What `uv run tw world check` reports, and what it does not

Run it after every edit:

```bash
uv run tw world check
```

For each world it does four things, in this order:

1. It looks through the files as written for IDs that look hand-made.
2. It compiles the world.
3. It checks the compiled world for things that do not fit together.
4. It takes the prompts of every task whose `persona` is this folder's name, and checks that they do not leak names or IDs.

If step 2 fails, you get the findings of step 1 and one line starting with `compile:`. Steps 3 and 4 are skipped, so fix that line and run the check again.

### Problems it reports

Each of these has been tried on a copy of the example world. The words in the right-hand column are what the check printed.

| What is wrong | What you see |
| --- | --- |
| A file is not valid YAML | `compile: Invalid YAML in ...` |
| A file's top level is a list | `compile: Expected YAML mapping at top level of ...` |
| `persona.yaml` lacks `name`, `email`, `timezone`, `now_iso`, or `world_seed`, or has it empty | `compile: persona.yaml missing required field: world_seed` |
| `account_type` is not `workspace` or `personal` | `compile: Invalid account_type in persona.yaml: 'business'` |
| `@kind:ref` or `{{url:...}}` names something that does not exist | `compile: Unresolved symbolic reference: @task_list:no_such_list` |
| A template of an unknown form, or an unknown person in `{{name:...}}` | `compile: Unresolved template interpolation: {{name:nobody}}` |
| `{{` or `}}` left over | `compile: Malformed template braces in ...` |
| Two refs whose IDs differ (see section 3) | `compile: Duplicate symbol registration for slide:cover` |
| A Gmail `date` that is not a date | `compile: Invalid Gmail date '2028-07-45T18:40:00+08:00': ...` |
| A sheet cell key that is neither `B6` nor `"5,3"` style | `compile: Invalid sheet cell coordinate: 'D'` |
| A hand-made ID in a key such as `id`, `parent`, `thread_id` (`thread_1`, `evt_1`, or a short number like `42`) | `synthetic ID 'thread_1' on 'thread_id' in gmail.yaml` |
| A hand-made `sheetId` below 10,000,000 | `synthetic sheetId 7 in sheets/bug_triage.yaml` |
| A second person with `is_self: true` | `expected exactly 1 is_self PersonRecord, found 2` |
| The owner's entry in `people.yaml` has another name | `is_self (...) mismatches persona.yaml` |
| The owner's entry has another role | `self role 'Senior Producer' disagrees with persona.yaml 'Producer'` |
| The email does not end in the `domain` | `email 'jiayi@kopicatgames.sg' mismatches domain 'kopicat.sg'` |
| `timezone` is not a real IANA name | `invalid IANA timezone: 'Singapore/Tai_Seng'` |
| `now_iso` has no offset | `now_iso must include offset or Z: '2028-08-16T09:30:00'` |
| `now_iso` is not a time | `invalid ISO now_iso: '16 August 2028'` |
| A `personal` account with people under `directory` | `personal account has directory_source='DOMAIN_PROFILE' on ...` |
| A `personal` account with `shared_drives` | `personal account must not define shared_drives` |
| `parent` is a plain name, not a reference | `drive 'Saltwind External Playtest Plan': missing parent 'Saltwind QA'` |
| `parent` points at a file, not a folder | `drive 'Old Versions': parent '...' is not a folder` |
| `shared_drive` is a plain name | `drive '...': missing shared_drive 'Kopi Cat Studio Drive'` |
| The `title` of a Doc, Sheet, or deck is read by YAML as a number (`title: 2028`; put it in quotes) | `sheet 2028: invalid sheet_state` |
| A message has a label that does not exist (`Inbox` for `INBOX`) | `gmail ...: unknown label 'Inbox'` |
| A `SENT` message whose sender is not the owner | `gmail SENT message ... sender '...' mismatches persona email '...'` |
| A draft whose sender is not the owner | `gmail draft ... sender '...' mismatches persona email '...'` |
| A filter that adds or removes a label that does not exist | `gmail filter ...: unknown label 'Publisher'` |
| An attachment's `drive_file_id` is not a file in the world | `gmail att '...': missing drive file ...` |
| The primary calendar's `time_zone` differs from the persona's | `primary calendar timezone 'Asia/Jakarta' mismatches persona.yaml 'Asia/Singapore'` |
| A second calendar marked `is_primary: true` | `calendar expected 1 primary calendar, found 2` |
| An event's `calendar` is a plain name | `event 'Day-one patch locked': missing calendar 'milestones'` |
| A task's `task_list` is a plain name | `task '...': missing task_list_id 'Office Admin'` |
| A task's `parent` is a plain name | `task '...': missing parent_task_id 'Prepare playtest'` |
| A top-level chat message whose `space` is not a space in the world | `chat ...: missing space_id '...'` |
| A task prompt contains `@kind:ref` | `prompt[0] leaks symbolic ref: '@doc:launch_runbook'` |
| A task prompt has a template that cannot be replaced | `<task id>: Unresolved prompt placeholder: {{url:doc:no_such_doc}}` |
| A task prompt contains an ID from the world, other than inside a `docs.google.com` or `drive.google.com` address | `prompt[0] leaks opaque ID: '...'` |

The reason for the three prompt rules: a real person never types an internal name or an ID into a request.

### Missing required fields come out as Python errors

Outside `persona.yaml`, a missing required field is not turned into a line like the ones above. The check stops with a Python error and its traceback. The last line names the field:

| What is missing | The last line of the error |
| --- | --- |
| An event's `summary` (the same for `start` and `end`) | `TypeError: CalendarEvent.__init__() missing 1 required positional argument: 'summary'` |
| A task's `title` | `TypeError: TaskRecord.__init__() missing 1 required positional argument: 'title'` |
| A person's `name` | `TypeError: PersonRecord.__init__() missing 1 required positional argument: 'name'` |
| A folder's or a file's `title` in `drive.yaml` | `TypeError: WorkspaceFile.__init__() missing 1 required positional argument: 'title'` |
| A label's `name` | `TypeError: GmailLabel.__init__() missing 1 required positional argument: 'name'` |
| The `title` of a Doc, Sheet, or deck | `KeyError: 'title'` |
| A `ref` on an object that needs one, such as an event | `KeyError: 'ref'` |

The error does not say which object or which file. If the field it names is one you use in many places, look at what you edited last.

### What it does not catch

The check passing means the world can be built and its parts point at each other correctly. It does not mean the world is right. None of the following is reported:

- **A folder without `persona.yaml`**, or a top-level file with the wrong name. They are skipped silently (section 1).
- **A misspelt key.** It is ignored (section 5).
- **Two objects of one kind with the same `ref`**, when their IDs come out the same. One silently replaces the other (section 3).
- **Dates and times other than `now_iso` and Gmail dates.** An impossible date, an event that ends before it starts, or a time in the wrong year all pass (section 2).
- **A message with no labels**, which is in no mailbox (`gmail.yaml` above).
- **A chat space the owner is not a member of** (`chat.yaml` above).
- **Whether the world makes sense.** Two files that give different dates for the same meeting, a reply dated before the message it answers, a person who is busy in two places at once: only a careful reader finds these.

So after the check passes, read the world once more as the assistant would meet it: search for something, open what you find, and see whether the story holds together.

---

Next: [how tests are built and graded](04-how-tests-are-built-and-graded.md).
