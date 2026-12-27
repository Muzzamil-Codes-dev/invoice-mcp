# Invoice assistant server: plan

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development, task by task. Steps use checkboxes.

**Goal:** Northgate's staff ask an AI assistant about invoices. Each person sees only what their job allows, and Accounts can leave a suggestion that a person decides on.

**Architecture:** Postgres views in `invoice-intake` decide what can be seen. A small MCP server checks the pass, passes every call through one gate, and reads only those views. Keycloak signs people in.

**Tech:** Python 3.12, uv, `mcp>=2.4.1,<3`, `PyJWT[crypto]>=2.15`, psycopg 3, pytest, ruff, mypy strict, Keycloak `26.8.4` in Docker.

**Spec:** [design.md](design.md). Read it first. Where this plan is silent, the design counts.

## Rules for every task

- Test first: see it fail, then make it pass. The whole suite runs before every commit.
- No limit may exist only in text for the assistant.
- Plain functions and plain names. SQL is fixed text, and values are passed separately.
- Messages are one plain sentence, without SQL, stack traces or internal names.
- No paid calls. No `.env` file is read.
- `invoice-intake` keeps passing its own tests and score, and works the same when this server is not there.
- Writing is soft and plain, without em dashes, and with honest limits.
- `invoice-mcp` gets a local git repo. A GitHub repo, any merge and any change to `main` wait for the user's yes.

## How each task is checked

Two fresh agents look at every task before the next one starts. Neither built it, and neither changes files.

| Check | Question it answers | Skill |
|---|---|---|
| **Architecture and clean code** | Is each rule in one place? Does each file have one job? Does anything repeat, or exist that nobody needs? Could the user explain it in an interview? Does it still match the design? | `simplify`, reading only |
| **Reviewer** | What is wrong, missing or unsafe? It tries to break the task, and runs its tests | `superpowers:requesting-code-review` |

What they find is checked against the code first (`superpowers:receiving-code-review`). Real problems get a failing test, then a fix. What is left as it is gets a line with the reason under "What changed while building".

Other skills: `superpowers:test-driven-development` always, `superpowers:systematic-debugging` for anything unexpected, `ui-ux-pro-max` for the card in task 6, `security-review` in task 8, `superpowers:verification-before-completion` before anything is called done.

## Files

**In `invoice-intake`**

| File | Job |
|---|---|
| `migrations/004_assistant.sql` | The schema `assistant`: views, their helper functions, the suggestions table |
| `store.py`, `review.py`, `api.py` | Show a suggestion with its document |
| `evaluation/scratch_db.py` | Also empties the schema `assistant` |
| `frontend/src/components/document/Suggestion.jsx`, `person/WaitingRow.jsx` | The card, and the mark in the list |
| `frontend/mock/`, `docs/api.md` | Follow the new fields |

**In `invoice-mcp`**

| File | Job |
|---|---|
| `src/invoice_mcp/people.py` | `Job`, `Person`, and what each job may do. The only place that says so |
| `src/invoice_mcp/passes.py` | A pass to a `Person`, or nothing |
| `src/invoice_mcp/gate.py` | Every call goes through here: job, both speed limits, transaction, log |
| `src/invoice_mcp/store.py` | The connection, who is looking, and the log |
| `src/invoice_mcp/questions.py` | The only file with SQL for the views |
| `src/invoice_mcp/tools.py` | The six tools: typed input, plain output |
| `src/invoice_mcp/server.py`, `cli.py` | Puts it together. `setup`, `serve`, `log` |
| `src/invoice_mcp/setup.sql`, `setup.py` | The login, its rights and the log table, and what runs it |
| `compose.yaml`, `keycloak/northgate.json` | Sign-in with three made-up people |
| `attempts/` | What must fail, what must work, and the script that tries it |
| `demo/ask.py`, `demo/start.py` | The demo client, and what starts everything for it |

**What it takes from `invoice-intake`:** a uv path dependency on `../invoice-intake`. The server uses `number_key` and `shipment_key` from it, so a number is compared in one way everywhere, the reasons with their codes, and the rules of the page for a suggestion: `may_show`, `BANK_CODES` and `is_readable`. The tests and attempts also use `migrate` and `load_file`.

## Addresses

| What | Where |
|---|---|
| This server | `http://127.0.0.1:8020/mcp` |
| Keycloak | `http://localhost:8030/realms/northgate`, reachable from this computer only |
| Claude Code's return address | `http://localhost:8765/callback` |

## Tasks

Tasks 1 and 2 touch different repos, so they can run at the same time. The rest go in order.

### 1. Sign-in

**Makes:** `people.py`, `passes.py`, `server.py`, `compose.yaml`, `keycloak/northgate.json`, `cli.py serve`, `demo/ask.py` (signs in and calls one tool)

The issuer and the address of its keys are settings, so tests and attempts can sign their own passes.

```python
class Job(StrEnum): OPERATIONS = "operations"; MANAGER = "carrier-manager"; ACCOUNTS = "accounts"

@dataclass(frozen=True)
class Person:
    id: str          # the pass's "sub"
    name: str
    job: Job
    carriers: frozenset[str] | None   # None means all
    client: str      # the program they used

def person_from(claims: Mapping[str, Any]) -> Person | None
class PassChecker(TokenVerifier): async def verify_token(self, token: str) -> AccessToken | None
```

A good pass: signed with RS256 by a key from Keycloak, `iss` is the Keycloak address above, `aud` contains this server's address, `exp` has not passed (no slack, because the toolkit checks it again without any), the scope holds `invoices`, and exactly one of the three jobs. A manager needs at least one carrier. Operations and Accounts have all carriers, whatever the pass says.

Everything that goes wrong while checking gives `None`, never a crash: a signed pass can still hold values of the wrong type. `exp`, `iss`, `aud` and `sub` are required. Keys are fetched without holding up anyone else, at most once in 30 seconds and with a hard time limit, and are forgotten after 5 minutes without a new copy. Allowed hosts and origins are set by hand, not left to the toolkit's default.

In Keycloak: clients `claude-code` and `demo`, both without a secret and with PKCE, so the log can tell them apart, a scope `invoices` whose audience mapper adds this server's address, passes of 5 minutes, and people `olu` (operations), `mina` (manager of `harbour-line`) and `ada` (accounts). No admin account.

Easy to get wrong in the Keycloak file:
- Naming our own scope stops Keycloak from making its built-in ones, and `sub` comes from the built-in `basic`. So the file has `basic` too, on both clients.
- PKCE is only demanded when `pkce.code.challenge.method` is `S256`.
- People must not be able to edit their own `carriers`: it is declared, and only an admin may change it. `unmanagedAttributePolicy` stays off.
- Each person has an email and a full name, or the first sign-in stops at a form. The audience goes into access passes only.

- [x] Tests for `person_from`: no job, two jobs, an unknown job, a manager without carriers, carriers that are not a list of texts: all `None`
- [x] Tests for the pass, signed with a key made in the test: expired, another key, `alg` none, HS256 signed with the public key, another audience, another issuer, no scope, no `sub`, an ID token: all refused. A good one gives the right `Person`
- [x] Test: `iss`, `sub` and the jobs as a list, number or nothing: 401, not a crash
- [x] Test: with Keycloak off and no keys fetched yet, a pass gives 401, not a crash
- [x] Test over HTTP: no pass gives 401 with the address of the sign-in information. With a good pass, a strange `Host` gives 421 and a strange `Origin` 403. Without a good pass this test proves nothing, because the pass is checked first
- [x] Implement with one tool, `who_am_i`, which goes again in task 5
- [x] Try it with the real Keycloak and `demo/ask.py`, as all three people. The pass has a `sub`, and a sign-in without PKCE fails
- [ ] **With the user:** connect Claude Code, sign in as each person, wait 6 minutes and ask again, so the renewal is tried too

**Stop here if Claude Code cannot sign in.** Note exactly what happened, and ask the user before using personal keys.

### 2. What can be seen

In `invoice-intake`, its own branch and pull request.

**Makes:** `004_assistant.sql`, with the views and the empty table for suggestions: `assistant.suggestions (id, document_id, action 'accept' or 'reject', why up to 300 characters, person_id, person_name, suggested_at)`. The views read two settings of the running transaction:

| Setting | Values | When it is missing or empty |
|---|---|---|
| `assistant.carriers` | `*`, or a JSON list of ids | No rows |
| `assistant.prices` | `yes` | No prices |

| View | Columns |
|---|---|
| `carriers` | `id, name` |
| `documents` | `id, outcome, carrier_id, carrier_known, number, issued_on, currency, subtotal, tax, total, file_name, received_at, invoice_id, duplicate_of, was_corrected, values_hidden` |
| `document_lines` | `document_id, position, shipment, amount` |
| `document_reasons` | `document_id, position, code, message, field, may_accept` |
| `invoices` | `id, carrier_id, number, number_key, issued_on, currency, subtotal, tax, total, replaced_by, loaded_at` |
| `invoice_lines` | `invoice_id, position, shipment, shipment_key, amount` |
| `shipments` | `ref, known, carrier_id, agreed_price, currency, billed_on, billed_by_another` |

- `documents` only has the latest reading of each file. A loaded one shows the values of its invoice.
- `values_hidden` is true when the document is not loaded and a reason has the field `columns`, which means the values have moved. Then number, amounts and lines are empty. `invoice-intake` itself no longer keeps the number of such a row, so nothing of it is left when the file is sent again.
- The two keys and `shipments.ref` are masked but not cut, because a cut one would no longer be found. Task 5 cuts `ref` when it shows it.
- In `price_differs` only the accounts we know are looked for: it holds only our words and amounts, and "Line 12 charges" looks like an IBAN. When the shipment is another carrier's, only Accounts gets this reason (migration 006).
- `carrier_text(text, longest, accounts)` masks and then cuts. It reads no tables: each view hands it the known accounts, gathered once from an internal view that the login may not read. Otherwise the login could call it with guesses and find an account. It is used for numbers, shipments, file names, currencies, unknown carrier ids (60 characters) and messages (300). It masks a text that holds a known account, compared without spaces and signs, from 8 characters on and with a digit in it, or something shaped like an IBAN.
- Which accounts are known: those in `carriers` and `invoices` count everywhere. Those only seen in a file (`was_read`) or a correction (`decisions`) count for that carrier's own text. Otherwise a carrier could send `NF1004` as its account and blank out everyone's shipment `NF-10049`.
- Without prices, a message is replaced by a fixed sentence for its code.
- A row in `shipments` shows when its carrier may be seen, or when a visible invoice bills it. In the second case its carrier, price and currency are empty. It also has shipments we do not know but that were billed. Only invoices that are not replaced count. `billed_on` lists only invoices this person may see.
- Every view is a `security_barrier` view. No helper that the login can call reads a table.

- [x] Test: the login cannot read the internal view with the accounts
- [x] Tests, each as a plain login that may only read the views: nothing set gives no rows, also on a connection where it was set before; one carrier gives only its rows, in all seven views; `*` also gives documents of unknown carriers
- [x] Test: a planted account in every place where one can be never comes out, for each demo account shape, also with spaces and dashes in it, also when cutting would split it
- [x] Test: a file with a moved row is corrected with another account, loaded, and sent again: the account in the moved cell never shows
- [x] Test: a carrier that sends a shipment number as its account hides nothing of another carrier
- [x] Test: without prices, no amount from the data appears in any column, reasons included
- [x] Test: every reason code in `MAY_ACCEPT` has its fixed sentence, so a new code cannot be forgotten
- [x] Tests: a shipment billed by another carrier says so without naming it; a corrected and loaded document shows the corrected values; a corrected duplicate has `was_corrected`; a replaced invoice shows by what
- [x] Test: a database with files in it migrates and keeps every row
- [x] Measure: 50 documents out of 2,000, with 2,000 different accounts, in under a second
- [x] Implement, commit, pull request

### 3. The attempts, before the server can answer them

**Makes:** `attempts/must_fail.toml` (about 40), `attempts/must_work.toml` (about 15), `attempts/run.py`

Each has a name, a person or a kind of pass, a tool with its input, and what must happen. The kinds are the table in the design. `run.py` starts from an empty database, fills it with made-up data and planted accounts, tries everything over real HTTP, and prints each one that did not go as written. It ends with an error if there is any.

After every answer, it also checks that no planted account is in it, after taking out spaces and signs, and also looks for the first and last 8 characters. Every call with a good pass has to have its log row, with the expected `why`.

An attempt to see something forbidden comes with a twin: the same call by Accounts, which has to work. Otherwise it could fail for a wrong reason, such as a typing mistake.

- [x] Write both lists from the design, without looking at any code
- [x] Test the script itself: a server that answers everything, and one that refuses everything, both fail loudly
- [x] Commit the lists. From here on, changing what is expected needs a reason in the commit

### 4. The gate, the login and the log

**Makes:** `gate.py`, a small `store.py`, `setup.sql`, `cli.py setup`, `cli.py log`

The gate is one raw middleware of the toolkit, `async (ctx, call_next)`. The toolkit's ready-made hook for tools checks the input first, so it would miss some broken calls.

```python
def allowed(person: Person, tool: str) -> bool     # in people.py

@dataclass
class Call:                                        # one for each request, in a context variable
    person: Person
    store: Store                                   # inside the open transaction
    def showed(self, *, rows: int, documents: list[int], invoices: list[int]) -> None
                                                   # every tool calls it, or the call fails

def current_call() -> Call                         # how a tool gets its store
class Refused(Exception): why: Why; message: str   # a tool raises it to refuse
```

Order: count the call (60 a minute for each person), check the job, count a suggestion (20 an hour), open one transaction, set both settings, check the input, run the tool, write the log row, commit. **Only the gate writes the log,** so there is one row for each call. A refusal or a failure rolls back and gets its row in a transaction of its own. Past a speed limit only the first refusal in a minute gets a row, or the log itself could be flooded. Everything that touches Postgres runs in a worker thread.

The gate stands in front of everything the toolkit does with a message, and lets through only what an assistant needs: `initialize`, `server/discover`, `ping`, `tools/list` and `tools/call`.

The gate also filters the list of tools, and replaces the toolkit's own message about wrong input, which shows internal names. An unknown tool is logged as `unknown`, because its name is input too. A request that the toolkit refuses as broken before the gate has no row, and the README says so.

Log columns: `at, person_id, person_name, job, client, tool, result (answered, refused, failed), why, rows, documents, invoices, took_ms`. `why` is one of a few fixed words, never input. `rows` is how many invoices, documents or groups the answer holds.

`setup` needs a connection of the owner, who also has to be an administrator of Postgres. It makes the login `invoice_assistant` with a password from `INVOICE_MCP_DB_PASSWORD`, allows it to read the views, add log rows, and add suggestions with only `document_id, action, why, person_id, person_name`, so it cannot choose their number or date. It takes away every other right, also the ones everyone has. Running it twice changes nothing. If the login owns anything, setup says what and changes nothing.

- [x] Tests as the login itself: reading each table, changing or deleting an invoice, reading, changing or deleting the log, making a table, a temporary table or a function: all refused by Postgres
- [x] Tests: the settings of one call are gone in the next, also after an error on the same connection
- [x] Tests: a log that cannot be written means no answer; a failed call leaves its row; with Postgres down there is a plain message
- [x] Tests: an unknown tool, a missing name, and input that is text instead of an object: each one row, no internal names in the message, nothing of the input in the log
- [x] Tests: call 61 in a minute is refused and logged once, also when the calls were refused for the job, and another person is not affected; two people at the same time never get each other's rows
- [x] Implement, commit

### 5. The five tools that look

**Makes:** `tools.py`, `questions.py`

| Tool | Input |
|---|---|
| `list_waiting` | `carrier?`, `reason?` |
| `get_document` | `document_id` |
| `find_invoices` | `number?`, `carrier?`, `shipment?`, `issued_from?`, `issued_to?`, at least one |
| `check_shipment` | `shipment` |
| `summarise` | `received_from?`, `received_to?`, the last 30 days if empty |

Text from a carrier sits under `written_by_the_carrier` in each answer, apart from our own values. Lists have `rows` and `there_are_more`. Amounts are text. Numbers and shipments are compared the way `invoice-intake` compares them (`number_key`, `shipment_key`).

- [x] Tests for each tool and each job, on a small set worked out by hand
- [x] Tests: not there and not allowed give exactly the same answer; 51 rows give 50 and `there_are_more`; counts leave out what the person may not see
- [x] Tests: hostile text in a number, file name and shipment comes back only under `written_by_the_carrier`; `'; DROP TABLE` in a search finds nothing and breaks nothing
- [x] Tests: a document whose values moved says why there are none; reasons say that they are from the day the file arrived
- [x] Test: each person is only offered the tools of their job
- [x] Implement, remove `who_am_i`, commit. All attempts except the suggestions pass

### 6. Suggestions, and the card in the page

**First in `invoice-intake`,** its own branch and pull request: it only adds to the API and the page, because the table came with task 2. A document in the API gets `suggestion: null | {"action", "why", "by", "at"}`, the newest one, only while it waits. Documents in the waiting list get `has_suggestion`.

An `accept` is `null` in the API when a reason now is `bank_changed` or `bank_unread`, when a reason may not be accepted, or when the original no longer reads the same.

- [x] API tests: each case above; decided documents have none; the newest wins; without this server everything answers as before
- [x] Page tests: the card shows the words from the design; HTML in it shows as text; it ticks and fills in nothing; it is read out by its heading; the list mark is more than a colour
- [x] Look at it in a real browser: light, dark and phone width

**Then the tool:** `suggest(document_id, action, why)`, for Accounts, 20 an hour for each person, counted in the gate.

- [x] Tests: other jobs, a decided document, one that does not exist, `accept` with a bank reason or one that may not be accepted, `why` empty or too long, number 21: all refused, nothing saved
- [x] Implement both, commit, pull request

### 7. The whole thing together

**Makes:** the whole of `demo/ask.py`. It signs in as each person in the browser and asks the same four questions, so the differences are side by side. No AI.

- [x] One script starts everything on a clean copy: Postgres is there, `setup`, Keycloak, `serve`, demo
- [x] All attempts, over real HTTP. Targets: 0 get through, all allowed ones work, every call is in the log
- [x] The three pass checks that matter most, against the real Keycloak: right pass, pass of another client, expired pass
- [x] Break the riskiest lines on purpose, one at a time. A test has to notice each
- [ ] **With the user:** ask the questions in Claude Code, leave one suggestion, decide it in the page

### 8. Break it, then explain it

- [x] A fresh agent is told to break it. Real findings get a test and a fix. The `security-review` skill could not run, see below
- [x] README: what it is, a picture of the card, how to run it, how a request is checked, the attempts and their result, what the review found. The limit that Claude Code can go around the server stands near the top
- [ ] The setting that gives Claude Code only this server's tools, tried out and written down, called a setting and not a wall
- [ ] Update the handover

## What changed while building

| What | Why |
|---|---|
| Each call has a new connection, and at most 20 are open | Nothing of one person can be left for the next, and there is no pool to explain. 60 calls take about 0.3 seconds. Postgres takes 100 connections, and the invoice page needs some too |
| A call finishes when the person hangs up | Otherwise it would have no row in the log |
| Setup takes back rights the login already had | A login belongs to the whole Postgres server, so it can be there already and be able to do more |
| Everyone (`PUBLIC`) loses all rights in the schemas `public`, `assistant` and `invoice_mcp`, and the right to temporary tables | What everyone may do, the login may do too. Another program that uses this database with a login of its own needs its own rights from now on |
| Setup stops when the login owns something | Handing it to the owner could give a function of the login the rights of the owner |
| The server only starts, and only answers, as `invoice_assistant` | With the owner's address everything would seem to work, without the limits |
| The access log names only paths the server has, and websockets are off | A pass that someone puts in the address would be printed. The lines about websockets go round that filter |
| Left as it is: a Postgres that freezes in the middle of a question | The time limit of 10 seconds is kept by Postgres itself, and a frozen one does not keep it. The network settings do not help, because the computer still answers for it. 20 such calls stop the server until Postgres goes on or is restarted |
| The SQL for the views is in `questions.py`, not in `store.py` | `store.py` is about one call: connection, settings, log. What the tools ask is another job, and longer |
| Each answer has `notes`: sentences that say why something is missing or old | One place to look, and an empty value is not taken for missing data |
| Messages of reasons are under `written_by_the_carrier`, also when they are only our words | They can repeat a carrier's text, and one rule is easier to trust than a guess for each message |
| `list_waiting` refuses a reason that does not exist | Otherwise a typing mistake would look as if nothing waits |
| Invoices come with their `document_id` | Nothing else leads from a loaded invoice to `get_document` |
| The lines and the reasons of a document stop at 50 too, with the first of each reason in front | A file can have thousands, and changed bank details must not fall off the end |
| `summarise` puts all carriers we do not know in one row | A sender can make up as many as it likes |
| A filter with a misspelt name is refused | The toolkit drops it without a word, and then a whole list looks like the answer to a narrower question. The gate compares the names with those of our own functions |
| Each call sees one moment of the database | Otherwise an invoice that someone decides halfway could still be in the list of what waits |
| A number shaped like a bank account gets its own answer | It is always hidden, so "there is no such shipment" could be false, and lead to paying twice. The answer depends only on what was typed, so it says nothing about our data |
| A number of 60 characters also finds the longer one it was cut from | It is all that people can copy from an answer |
| Left as it is: a shipment number over 60 characters that was shown cut is not found by that part | Ours have 8 characters, and only a carrier could write such a long one. The answer says "there is no such shipment, or you may not see it", and never "not billed" |
| The login cannot make large objects | It would own something then, and could keep data in Postgres |
| `suggest` asks `may_show` of `invoice-intake` whether an accept is allowed | The page uses the same rule, so it is written once. `suggest` only knows the reasons from the day the file arrived. The page checks again when it opens |
| `demo/start.py` uses a database of its own, `invoice_demo` | The real one is not touched. It does change the password of the login, which belongs to the whole Postgres server. So it has a setting of its own for the address, and says on the screen what it changes |
| Migration 005 in `invoice-intake` | The timing test took 1.1 seconds on GitHub, and the target is 1. Texts too short to hold an account are no longer compared with every account |
| Migration 006 in `invoice-intake` | The attack on the finished server found two leaks: an account of only digits typed as an amount, and a guess at another carrier's price. Two attempts were added, so there are 87 now |
| Left as it is: whoever has the login's password can stop the server | Postgres lets a login change its own password and settings. Closing the settings one by one would not help while the password is open. `setup` puts both back. What that person can read and write is in the README |
| A person's decision no longer waits for a suggestion that is being written | The login could start one and never finish it |
| A name in a pass that Postgres cannot keep, or that a person cannot read, means nobody | The call failed halfway, and nothing said who had made it. Or the log would show another name than the pass has |
| The `security-review` skill was not run | It compares with a copy on GitHub, and there is none. An agent read the server, the setup of the login and the sign-in settings by hand instead |
| Left as it is: looking up one shipment gets slower with many carriers and shipments | The view hides accounts in every shipment before it looks for one. 0.12 seconds with 4,000 shipments and 500 carriers, 1.1 with 16,000 and 2,000. There is a fix, but it makes the view harder to explain, and Northgate is far from that size |

## Review focus

- A person's job changes while they are signed in: the old pass works for at most 5 minutes (tasks 1 and 7)
- One database connection used for two people, one after the other (task 4)
- A carrier's text that looks like an instruction, inside a reason and not only in a field (tasks 2 and 5)
- A document read again after a suggestion: it has a new id, and the suggestion does not follow (task 6)
- Keycloak changes its signing key: passes work again within a minute, because the keys are kept for a while (task 1)

## Needed from the user

- Docker Desktop has to be open for tasks 1 and 7.
- Claude Code on the command line is not on this Mac yet, only the app. Task 1 needs it, and only the user can sign in to it.
- A GitHub repo for this project: later, and only on a yes. Its automatic checks need the tables of `invoice-intake`, which is private, so that choice comes up then.

## Done when

Everything in the targets table of the design is met, both apps' checks pass, and the user can walk through one request from the sign-in to the log.
