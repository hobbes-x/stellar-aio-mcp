# stellar-aio-mcp

An unofficial [MCP](https://modelcontextprotocol.io) server and async Python client for the
[Stellar AIO Public API](https://api.stellaraio.com/v1/openapi.json). It lets an MCP client such as
Claude read and control your Stellar desktop apps: tasks, statuses and logs, tag groups, checkouts,
backups and updates.

Not affiliated with or endorsed by Stellar AIO.

**Read this first.** This connector can start tasks, and a started task can spend money. It was
built and tested against one instance (Stellar 4.1.1 on Windows, later the same instance restored
on macOS; a US-English computer, one account's sites and settings); [what was
tested](#what-was-tested-against-a-real-instance) says exactly what, and what was not. Another
version of the app, another language or another site may behave differently: run the
[check](#check-it-against-your-own-instance) against your own instance before you rely on it, and
try a new kind of task stopped first. It is licensed under Apache-2.0 and comes with no warranty
(see `LICENSE`); what your tasks buy, enter or change is yours to answer for.

## Before you start

The API passes each request to a running Stellar desktop app (an "instance"). On every computer you
want to reach:

1. Open Stellar and go to Settings, Account, Public API.
2. Create a key (it is shown once) and choose its scopes.
3. Turn on **Allow Public API**.

A closed app is not listed and cannot be reached.

| Scope | Needed for |
| --- | --- |
| `read` | instances, task groups, tasks, statuses, logs, schema, proxy and profile group names |
| `tasks.write` | creating, editing and deleting tasks and task groups |
| `tasks.run` | starting, stopping and restarting tasks |
| `accounts` | listing accounts and clearing their cookies |
| `orders` | checkouts and declines |
| `tags` | tag groups and their products |
| `app` | backups and updates |

A key with only `read` and `orders` gives a connector that can look but not change anything.
Start with that, and add scopes when you want it to act.

The key goes in the MCP client's configuration or in a file (below), never in a chat: Stellar's
own guide says to keep it out of AI chats, screenshots and shared code. Delete a key in the app
to revoke it at once.

## Install

With [uv](https://docs.astral.sh/uv/), nothing to install first. Claude Code:

    claude mcp add stellar -e STELLAR_API_KEY=<your key> -- uvx stellar-aio-mcp

Claude Desktop and other clients (`mcpServers` in their config file):

    {
      "mcpServers": {
        "stellar": {
          "command": "uvx",
          "args": ["stellar-aio-mcp"],
          "env": { "STELLAR_API_KEY": "<your key>" }
        }
      }
    }

| Variable | Meaning |
| --- | --- |
| `STELLAR_API_KEY` | The API key. |
| `STELLAR_ENV_FILE` | Instead of the key: a file of `STELLAR_...=value` lines, for example `STELLAR_API_KEY=...`. Keep it outside any repository and readable by you only (`chmod 600`). The environment wins over the file. |
| `STELLAR_API_KEY_REF` | Instead of the key: its 1Password reference (`op://Vault/item/credential`). Read once with the 1Password CLI on the first tool call and kept in memory only, so the key is in no config file. |
| `STELLAR_TIMEZONE` | Optional zone for times, e.g. `America/New_York`. Default: this computer's zone. |
| `STELLAR_INSTANCES` | Optional names for your instances: `office=<instance id>,server=<instance id>`. Ids come from `list_instances`. |

## Using it

Restart the MCP client after adding the server, then ask in plain words. The model picks the
tools; you approve each call unless you have allowed that tool. A first session might go:

- "Which Stellar instances are online, and what is running?" (`list_instances`, then
  `list_task_groups` with `only_running`)
- "What did my Target group do in the last hour? Summarise the errors." (`group_log_summary`,
  `task_log`)
- "How many checkouts and declines today, by site?" (`orders_summary`, `list_orders`,
  `list_declines`)
- "Show me the fields a Target shipping task takes." (`site_schema`)
- "Make ten stopped Target shipping tasks in group X for TCIN 12345678, one per profile of my
  group Y, with proxy group Z. Do not start them." (`list_profile_groups`, `list_proxy_groups`,
  `create_tasks`) Then look at one in the app before the first start.
- "Add 12345678 to my tag group 'restocks'." (`add_tag_products`) Tasks that follow the group pick
  it up while they run.
- "Set the delay of every task in group X to 4000." (`list_tasks`, `edit_tasks`: up to 2,000
  tasks a call)
- "Start group X, tell me what the tasks say after ten seconds, and stop any that say
  'Corrupted Task Data'." (`start_tasks`, `group_statuses` with `wait_seconds`, `stop_tasks`)
- "Is a Shape harvester for Target running? If not, start one." (`list_harvesters`,
  `start_tasks`)

Habits that keep it safe:

- Create tasks stopped (they always are), read one back, and start one before you start a
  hundred.
- Say "do not start" when you only want tasks made. Nothing starts unless `start_tasks` or
  `restart_tasks` is called.
- Deleting and replacing show a preview first; read it before you confirm.
- Read Stellar's guide for a site before the first task of a new kind
  (https://guides.stellaraio.com/stellar): a mode can need an account, a signed-in session or a
  harvester that no schema mentions.

## Tools

**Read (change nothing):** `list_instances`, `list_task_groups`, `list_harvesters`, `list_tasks`,
`get_task`, `group_statuses`, `task_log`, `group_log_summary`, `site_schema`, `list_proxy_groups`,
`list_profile_groups`, `list_account_groups`, `list_tag_groups`, `tag_group_products`, `list_orders`,
`orders_summary`, `list_declines`, `list_backups`, `check_update`.

**Write:** `create_task_group`, `rename_task_group`, `create_tasks`, `edit_tasks`, `start_tasks`,
`stop_tasks`, `restart_tasks`, `create_tag_group`, `add_tag_products`, `create_backup`.

**Destructive:** `delete_task_group`, `delete_tasks`, `replace_tag_products`, `delete_tag_products`,
`clear_account_cookies`, `install_update`. Without `confirm=true` these only show what they would do.

`instance` is optional while exactly one instance is online. A group can be given by id, by exact
name, or as `Site/name` when several sites have a group of that name. Times are epoch milliseconds
or ISO 8601; without a zone they are read in your zone, and answers show times in your zone.

The API says how many groups of an instance have running tasks, not which. So
`list_task_groups` with `only_running` reads the statuses of the groups, five at a time, until it
has found that many, and answers with those groups, how many tasks run in each and what they say
most often. When nothing runs it reads no statuses at all. One call reads at most 50 groups,
because the API allows 60 status reads a minute; when groups are left it says how many and how to
go on.
`group_statuses` can wait up to 30 seconds before it reads (`wait_seconds`): a model cannot wait
between two calls, and right after a start the tasks say little. For a task that is using an
account it names the account (`account`: id, name, email, group), which is the only place where
the account of a task made without one shows.

The API has no call for harvesters, and needs none for the Shape ones: each Shape harvester of
the app's Harvesters tab is a task group of the site `ShapeV2` that holds one task. The app's
list of sites leaves that site out, which is why it is easy to miss. `list_harvesters` puts them
in one answer: for each its task and group, the site it makes cookies for, its browser, cookies
per task and proxy group, whether it runs and what it says. The task tools then work on a
harvester as on any task: `start_tasks` and `stop_tasks`, `edit_tasks` for its browser, cookies
per task or proxy group (`site_schema("ShapeV2", mode)` names the fields), `task_log`,
`create_tasks` for one more harvester inside an existing harvester group, `delete_tasks`. Only
a new harvester group has to be made in the app. Captcha harvesters are not in the API.

An instance can hold thousands of profiles and accounts, and the API returns them all at once:
megabytes, more than a model can read. So `list_profile_groups` and `list_account_groups` answer
with the groups and their counts, and with one group a page at a time when you name it (`group`,
`limit`, `offset`); `q` finds a profile by name or an account by name or email, in one group or in
all. Each profile comes with `ref` (`<groupId>:<profileId>`), which is what `create_tasks` takes.

Starting or restarting tasks can check out and spend money. Your MCP client asks before each tool
call unless you have allowed that tool; allow the read tools freely and think before allowing the
rest.

## What it never shows

- The API key: not in tool results, errors, logs or `repr`.
- Task-group webhooks (they hold webhook URLs).
- Passwords and sessions kept in a task's settings (account-making modes have a password field): shown as `<hidden>`.
  A yes/no switch is shown as it is, whatever its name.
- Anything the API itself withholds: addresses, cards, proxies, account passwords and cookies.

## Good to know

- Limits per key per minute: 300 reads, 60 writes (start, stop and restart count), 60 status
  snapshots. The client waits and retries when the API says how long.
- Every write carries an `Idempotency-Key`, so a retry cannot run a change twice.
- An argument a tool does not have is refused, and the answer names the tool's arguments. The MCP
  SDK would drop it without a word, and the caller would believe a filter or a setting was applied.
- After `instance_timeout` on a write nothing is retried: the change may have gone through. Read the
  state first.
- A wrongly shaped task can be created and then stop at once with "Start Failed - Corrupted Task
  Data", so check `group_statuses` after the first start of a new kind of task.
- A task can follow a tag group instead of fixed products: give `"tag:<tag group name or id>"` in its
  `tags` field and `create_tasks` writes the reference the app uses. Such a task picks up products
  added to the group while it runs, and stops at start ("No Tags Found!") while the group is empty.
- An empty account field is not always guest checkout. For some sites the app then looks for a
  saved account whose email is the profile's email and uses it; once the task runs,
  `group_statuses` says which account that is. For some a mode needs an account whatever the
  schema says (eleven modes whose schema calls the account optional stopped at once with
  "Account Not Found" when started without one). Stellar's own guide has a page per
  site that says what each mode does and needs (https://guides.stellaraio.com/stellar): read it
  before starting a kind of task for the first time.
- Some sites need a harvester: a Shape harvester (Stellar's guide names Target, Bandai and
  SportChekCa) or a captcha harvester; the guide's page for a site says which modes need one. The
  API's description names no harvester, and paths such as `/harvesters` answer `not_found`. The
  Shape harvesters are in it all the same, as tasks (see [Tools](#tools)): `list_harvesters`
  shows them and `start_tasks` starts one. Versions 0.2.0 and earlier said here that the API
  could neither see nor start a harvester; that was wrong. Captcha harvesters were not found in
  the API: open those in the app. A task that needs a Shape harvester and finds none running
  does not fail, it waits: a Target task that had to sign in said "Waiting for Shape Cookies
  (Init OTP Login)" for as long as it ran. With harvesters running, a wait of some seconds is
  normal (twelve, once). A task that gets cookies the site refuses says "Shape Ban" and tries
  again, several times a minute when it was seen; stop it and change the harvester's browser
  or proxy group (`edit_tasks`), or the task's proxy group. `group_statuses`, and
  `list_task_groups` with `only_running`, say both under `hints`.
- A task that checks out uses its profile from the moment it starts, not from the moment it finds
  stock. Seen with a product that does not exist: one mode (Crunchyroll `normal`) sent the
  profile's card to be verified within two seconds of its start, one (Walmart `checkout`) began to
  sign in with the profile's email, and others sent the profile's email and address to a new cart.
  Give a task a profile you are willing to have used that way.
- A profile the schema marks optional can still be needed: some modes crash at their start
  without one ("Crashed - Restart Task"), and some are refused when created. Give a profile
  unless you know the mode runs without.
- A start or end time on a task does not start it. The task has to be started; it then waits
  ("Starting at:" with the day and the time) and stops at its end time ("Stopped (End Time
  Exceeded)"). It is written as the app writes it, a weekday and a time with the hour in two
  digits: `["Tuesday 09:05:00 AM"]`, in the time of the computer the app runs on. The app
  ignores `9:05:00 AM` without a word, so the connector writes two digits whatever it is given.
- "Use Bulk CSV List" in the app's form is `csv_list` on `create_tasks`: one task per line. It is
  not a setting, and no task holds it.

## How a task's settings are checked

The API stores almost anything it is given as a task's `details`. Tested against a real instance: a
misspelt field name is stored and the task ignores it; a choice that does not exist is stored; yes
or no given as the text `"false"` stays text; a start time given as text is dropped; a field the
app's own form would hide is dropped; a list of discount codes given as plain text is stored, and
the task then does not start. The task is created all the same, and nothing says that it will not
do what was meant.

So `create_tasks` and `edit_tasks` look every field up in the site's schema before anything is sent:

| What | What happens |
| --- | --- |
| A field name the mode does not have | Refused. The answer names the nearest field and lists them all. |
| A value of a `list` or `multilist` field that is not one of its choices | Refused, with the choices. Case does not matter. |
| A number given as text, yes or no given as text, a product id given as a number | Put in the form the app's own form stores (`3000`, `true`, `"12345678"`). |
| Something that cannot be what the field takes (`"soon"` for a number) | Refused. |
| An entry of a `tags` field (a product id, a discount code) | Written as the option object the app's form stores. The API does this for a product list only; any other list it stores as given, and the app does not start a task that holds one as plain text. |
| A start or end time, a date (`daytime`, `datetime`) | Must be in the form the app writes: `["Tuesday 12:00:00 AM"]`, `"12/31/2030 12:00:00 AM"`. Case and missing seconds are put right, a single text is put in a list, and the hour, and a date's month and day, are written in two digits. Any other form is refused: the API stores it, and the task then runs as if it had no time. |
| A moment (`time`, the cart scheduler) | Stored as epoch seconds, which is what the app writes. ISO 8601 text (in your zone when it names none) and epoch milliseconds are converted. |
| A ticked box with a text (`check-input`: a discount, a store password) | Stored as that text. |
| A CSV list given as a setting (`csvList`) | Refused: the app stores no such field. Give the lines as `csv_list`. For a mode that has no CSV list `csv_list` is refused too: the API would make one identical task per line. |
| A field left out that the app's form starts with a value for | Filled in with that value (creating only). The API does not do this. |
| A field the app's form hides for the other values given | Sent, with a note that the app drops it. |
| A mode the site does not have | Refused, with the site's modes. |
| A change to tasks of a mode the schema no longer lists (the app keeps such tasks) | There is no field list to look it up in, so it is checked against what there is. A field that listed modes of the site also have is treated as they define it. Any other must be a setting the tasks already hold, and the value of the kind they hold. Anything else is refused; `notes` says what was checked against what. |
| A profile, an account or a proxy group that is not on the instance | Refused. The API stores any id, and the task would start without what was meant. |
| A proxy group given by its name | Sent as its id. |

Nothing is sent when anything is refused, and one answer names every problem. What was changed or
filled in comes back as `notes`. `site_schema(site, mode)` says how to write each field (`sendAs`).

The forms were read from tasks made in the app itself. For two site-specific switches of Shopify
no such task was at hand; `sendAs` says "not verified" for them, their values are sent as given,
and a note says so. `strict=false` sends unknown names, choices, modes and forms as given, for an
app that is newer than its schema.

The forms of times and dates were read on a US-English computer, from one task each. No task
made in the app held an hour of one digit, so the app was asked by starting tasks: with a start
time written with two digits (`09:05:00 AM`) a task waited and began at that moment, and with
such an end time it stopped; with one digit (`9:05:00 AM`) it started at once and did not stop,
exactly as with a text that is no time at all. A start or end time therefore always goes out
with two digits. A date (a reservation's Start Date) goes out with its month and day in two
digits, which is how a task made in the app holds them (`01/05/2027 12:00:00 AM`). The form's
date picker stores midnight only, so no date with an hour of one digit was seen; the hour is
padded like the rest.

The schema says in three ways when the app's form hides a field, and each was measured with
stopped tasks: `{field: value}`; `{field: [values]}`, met by any of them, where `""` stands for a
field left empty; and, for `showWhen`, a bare field name, met when that field has a value (so an
OTP choice is dropped from a task that has no account). A `hideWhen` given as a bare field name
dropped nothing, so no note is made for it.

Required fields are left to the app: it refuses a task that lacks one and names it. It also
refuses a mode that needs a profile or a checkout proxy group and gets none, and a few modes want
a profile although their schema does not say so.

The schema is not the whole app. Seen on a real instance:

- The list of sites left out two (`Shape` and `ShapeV2`) whose schema is served all the same when
  asked for by name. `site_schema()` names such a site under `unlisted` when a task group of the
  instance uses it. The app refused to make a task group for either through the API (`Unknown
  site`), so their groups are made in the app.
- An instance can hold tasks of a mode its schema no longer lists (one was seen). The
  app refuses a new task of such a mode (`Unknown mode`). `edit_tasks` still changes such a task,
  and checks the change against the site's listed modes and against what the tasks hold (see the
  table above); `strict=false` sends it as given.

Products of a tag group are put in the form the API takes too (`sku` as text, `maxPrice` and `qty`
as numbers), and a key it does not know is refused. The app keeps only the product fields the site
of the group uses: a group for Target keeps the title and the price limit, not the quantity, and
so did a group made for every site.

## What was tested against a real instance

Through the server itself, over stdio, the way a model calls it. Everything below was done with
the app on Windows unless it says macOS:

- **Every mode of every site** (222 modes of 79 sites at the time): a task was created stopped,
  read back, edited, read back again and deleted. 219 were created (the other three need an
  account, and the instance had none for their site); all 1,703 field values came back as sent (a
  password comes back as `<hidden>`); all 217 edits held (two modes have no setting of the kind
  the check edits).
- **The same on macOS:** the instance was later restored from a backup on a Mac (the same app
  version, a newer engine). Its schema was the same, 222 modes of 79 sites, with one field more.
  The [check](#check-it-against-your-own-instance) was run there with its write pass on every
  site: 34 checks, none failed; the same 219 modes were created, all 1,709 values came back as
  sent and all 217 edits held.
- **Against tasks made in the app:** for 24 modes in use on the instance, the settings of up to
  25 tasks made in the app itself were given to `create_tasks` the way a caller writes them
  (texts, numbers, lists of texts), and the stopped task the connector made was compared with the
  app-made one, setting by setting. 256 tasks were copied, and 1,121 of 1,128 settings were stored
  exactly as the app's form had stored them. Six of the seven others are a price limit on a task
  that only watches: the form hides it there, the API drops it, and the connector says so in
  `notes`. The seventh is a reference to a tag group, with which the app's form also stores three
  keys of its own select control (`groupSize`, `isDisabled`, `isGroupHeader`); a task holding the
  connector's shorter form was seen to follow its tag group. Five tasks could not be copied: four
  hold a choice their mode no longer offers, one lacks a setting its mode now requires.
- **One change to many tasks made in the app:** one setting (the OTP input) was changed on about
  two thousand tasks of several modes with `edit_tasks`, a handful first and then 250 a call.
  Every task was read back: the setting had changed, the app had set its own IMAP session beside
  it, and every other setting was as before. Most of them were of a mode the schema no longer
  lists.
- **A start time and an end time:** six tasks that only watch a product, alike but for the time,
  were started a few minutes before a moment, written once with a one-digit hour and once with
  two. Only the two-digit form was honoured (above); each task held afterwards exactly what was
  sent. Repeated on macOS, the one-digit form written straight through the API because the
  connector now pads it: the same result, task for task.
- **The tools**: 98 checks over 29 of the 34 tools: the shape of every answer, that no answer
  holds a webhook, a password, a cookie or a card, that no answer is larger than a model can read,
  paging, names in place of ids, tasks made per profile, per account and in copies, proxy groups,
  every preview of a deleting tool, and each refusal named above. Then 14 more on three running
  tasks: `start_tasks`, `stop_tasks` and `restart_tasks` by group and by task id, a staggered
  start, `group_statuses`, `task_log` and `group_log_summary`. `create_backup` was run once: it
  made a backup, and the app removed its oldest one. `create_tag_group` was run once too
  (below). That made all 34 there were then; `list_harvesters` came later and is covered below.
- **What is running:** on an instance with about 45 task groups, one of them running,
  `list_task_groups` with `only_running` named that group and how many of its tasks ran after
  reading ten groups, in four seconds. The statuses of every group, read one by one straight
  from the API, gave the same group and the same number. With no early stop (every group read)
  the search took sixteen seconds. A status read with `wait_seconds=5` answered after five and a
  half seconds. Nothing was started for this.
- **Kinds of field read from tasks made for the purpose:** seven tasks were made in the app with
  the settings no earlier task had: start and end times, a reservation's dates, a cart scheduler,
  ticked boxes with a text, and a CSV list of one line and of two. Each was then copied through
  `create_tasks`, its settings written loosely the way a caller might (`"tuesday 12:00 am"`, a
  moment as ISO 8601, numbers as text, choices in lower case). 40 of 41 settings were stored
  exactly as the app's form had stored them (a store password, which the connector hides, was
  not compared). The other is a product in a `tags` list: the app's
  form wrote it without the key `__isNew__` this time, and the connector writes that key (the
  form writes both, and a task holding the connector's form was seen to start).
- **A CSV list:** two lines given as `csv_list` made two tasks holding the same settings as the
  two the app's own form made from those lines. Seen besides: the API does not use the name
  column (the form names the task with it); a column whose field the form hides for the other
  settings is dropped; a price limit from a line is stored as text; and for a mode that has no
  CSV list the API makes one identical task per line, which is why the connector refuses that.
- **Starting tasks that only watch:** one task per mode that only watches a product (45 modes of
  43 sites; no profile, no account, a product that does not exist, a proxy group on each) was
  started with `start_tasks`, read with `group_statuses` for a few seconds, stopped with
  `stop_tasks` and its log read with `task_log`. This was done twice: with the required settings
  only, and with every optional setting of a verified kind filled in and its switches on. Both
  times 44 started and gave the app's ordinary statuses ("Product Not Found", "Monitoring", "Out
  of Stock"); none said "Start Failed - Corrupted Task Data"; none was running after its stop.
  One was not created: it needs a date, a kind of field whose form was not known then.
- **Starting tasks that check out:** one task per mode that checks out (90 modes of 70 sites; a
  profile, a proxy group, no account, a product that does not exist, every optional setting of a
  verified kind filled in, switches off except guest mode) was started and stopped the same way,
  the stop sent 4 to 9 seconds after the start. 88 started; two need an account and the instance
  had none for their site. None was running after its stop, and the instance recorded no order
  and no decline. 60 went to work (looked for the product, passed antibot checks, tried the cart,
  reported no stock); 12 stopped at once for want of an account or a session; 8 said the made-up product was
  the wrong kind of input; 4 that the profile's country is not served; 3 that the module is
  disabled. One said "Start Failed - Corrupted Task Data": its list of discount codes had been
  stored as plain text. The connector now writes such a list in the app's form, and the same
  task then started.
- **None of those tasks reached checkout.** The product did not exist and every task was stopped
  within seconds, so nothing was bought. Settings the app uses only at checkout (a discount
  code, a payment method, a gift card, a shipping or pickup choice) were stored and accepted at
  the start, and never used. A start does read some of them (the plain-text discount list above
  was refused at the start); whether it reads all of them is not known. What these tests show
  is that the app takes each task as one it can run, and that it stops when told.
- **One task went through checkout: declined once, then an order** (macOS). A Target `shipping`
  task made through the connector for a product that exists (quantity 1, a profile whose account
  was signed in, no account named) was started with `start_tasks` while two Shape harvesters
  ran. In 18 seconds it checked the sign-in, the cart and the shipping address, found the
  product, waited twelve seconds for Shape cookies, put the product in the cart, submitted the
  checkout and stopped by itself with "Payment Declined": the card of that profile was refused.
  No order was made. `list_declines` showed the decline with the product's title, the mode and
  the quantity, and the orders were as before. The task was then given another profile in the
  app and started with `start_tasks` again. Three seconds later its status named the account
  the app had taken, and in 38 seconds it went through "Submitting Shipping", "Adding to Cart",
  "Submitting Payment", "Submitting Checkout", "Waiting 25s" and "Checking Order" to "Checked
  Out!". `list_orders` showed the order with the product's title, the price and the quantity
  (the order number and the product id of that row were empty), and `orders_summary` counted
  it. So a task made and started through the connector has placed an order.
- **A sign-in the site refused** (macOS): a copy of that task whose profile matched an account
  with no saved session had to sign in. With the same two harvesters running it said "Shape
  Ban (Init OTP Login)" again and again ("retrying in 2s", later "in 8s") for as long as it
  ran, in two runs, and the connector's hint for that came with the first status. Five minutes
  later the same two harvesters served the checkout above, which needed no sign-in.
- **Starting the rest:** 68 more modes were started the same way, with a product, an address or
  an event that does not exist, no account where the mode allows none, and a stop after 8
  seconds: the 33 that watch with a profile, and 35 that enter a draw, a raffle or a queue,
  request an invite, or act on an account or an order. All were created and started; none said
  "Corrupted Task Data"; none was running after its stop. Most ended at once ("Account Not
  Found", "Invalid Raffle URL", "product not found"). One thing the schema does not say came
  out: two watch modes whose profile is marked optional say "Crashed - Restart Task" without one
  and run with one. Two things it does say were confirmed: one raffle mode is refused by the app
  without a profile or an account (its `uiParams` say `requiredWithoutAccount`), and a date a
  mode marks as required is refused by the API when missing, with the field's name. (Versions
  up to 0.3.0 counted all three as things the schema does not say.)
- **Not started:** 22 of the 222 modes. 19 make or change something real whatever the product
  is (14 make an account, 4 reset a password, 1 signs up to a newsletter), and 3 need an account
  of a site the instance had none for. For these, the comparison with tasks made in the app is
  the only check there is: in a second, deeper run 274 tasks of seven such modes were copied,
  and all 758 settings were stored the same.
- **A site the list leaves out** (`ShapeV2`): the app makes no task group for it through the API,
  so both its modes were created stopped inside an existing group of that site, read back, edited
  and deleted; wrong names and choices were refused. A mode the schema no longer lists cannot be
  made at all; the change to the tasks of one (above) was sent before the connector checked
  such changes, and the check itself is covered by the connector's own tests and by refusals
  tried against those tasks, which send nothing.
- **A tag group made through the API:** `create_tag_group` without a site made a group for every
  site. It was listed with no products, found by its name, took a product and gave it up again.
  Of that product's optional fields it kept the title and the price limit; the quantity and the
  offer id came back empty. The API cannot delete a tag group, so it was removed in the app.
- **A task that needs a harvester:** one Target `draw` task was started with a profile whose
  account had no saved session, while no harvester ran. The app found the account by the
  profile, loaded the sign-in page and then said "Waiting for Shape Cookies (Init OTP Login)"
  until it was stopped three minutes later. Asked for the statuses of that group meanwhile,
  the connector added its hint about a Shape harvester.
- **Shape harvesters, through the task tools** (macOS): the instance held ten Shape harvesters
  made in the app: ten task groups of the site `ShapeV2`, one task each. `list_harvesters`
  listed them in five seconds with their sites (nine for Target, one for another site),
  browsers, cookies per task and whether they ran. Two ran, and their logs showed them serving
  the task that went through checkout ("Generating ATC Header"). A stopped one was started
  with `start_tasks`: it said "Starting" and, seven seconds later, "Sufficient cookies
  available, waiting..."; it was listed under `only_running`, and `stop_tasks` stopped it. One
  more harvester task was made inside its group with `create_tasks`, started, stopped, changed
  with `edit_tasks` (browser, cookies per task, proxy group: all three were stored) and
  deleted. `create_task_group` for that site was refused by the app (`Unknown site`). One
  harvester held a browser the schema's choices do not name, chosen in the macOS app; to set
  such a value, pass `strict=false`. Not looked at: whether the app's Harvesters tab shows a
  harvester task made through the API, and captcha harvesters. The API gives no count of a
  harvester's cookies and has no call to clear them.
- **A task that signed in and entered a draw:** the same kind of task (a Target `draw` task made
  through the connector with a profile, no account and the OTP input `AYCD`) was started in the
  app while a Shape harvester ran. The app found the account by the profile, waited a minute for
  Shape cookies, asked for the emailed code and had it 36 seconds later, signed in and entered
  the draw ("Entered Future Drawings!"): under two minutes from start to entry. This was on
  macOS. On Windows, shortly before, every sign-in of that task had ended in "Shape Ban"; the
  task was the same, the computer and its harvester were not. It is the one task so far that
  did what it was made for on a real site.
- **Run only as far as their previews:** `clear_account_cookies` and `install_update`.
- **A switch that one store has** (Shopify's "Add Membership?", `mattel-rlc-confirm`): a task
  made in the app with the box ticked holds a plain `true`, and the club in a field of its own.
  Copied through the connector, all eleven settings of that task were stored the same.
- **A kind of field whose form is not verified** (`sendAs` says so): one site-specific switch of
  Shopify (`stanley-cashback-confirm`, "Use Rakuten?"), which the app offered for none of the
  stores it listed. Its value is sent as given.
- **Left to the app:** an app-made task also holds a few settings its schema does not list
  (`cartSchedulerStart: 0` on every mode, an IMAP session beside an OTP choice). The connector
  does not write them, and the tasks it made started all the same.

## Check it against your own instance

The package comes with the check behind the first of the numbers above (every mode of every
site). It starts the server the way an MCP client does and calls its tools, so it checks what a
model would get. It uses the
same key and settings as the server (`STELLAR_API_KEY` or `STELLAR_ENV_FILE`, and so on).

    stellar-aio-mcp-check                          # reads only
    stellar-aio-mcp-check --write --sites Macys,Target
    stellar-aio-mcp-check --write --all-sites
    stellar-aio-mcp-check --cleanup                # after a run that died

- **Without `--write` it changes nothing.** It calls every reading tool and checks that each
  answers, that no answer is larger than a model can read, that none shows a webhook, a password,
  a cookie, a card or a token, and that an argument a tool does not have is refused.
- **With `--write`** it makes one task group per site, named `zz-mcp-check` (`--name` changes
  that), and in it one stopped task per mode. Each task is read back and compared with what was
  sent, edited, read back again; one is deleted through the preview and the confirmation; then
  the group is deleted. It also checks that a wrong field name, a profile and a proxy group that
  do not exist are refused before anything is sent.
- **It never starts a task.** It never touches a task group of yours, a tag group, a backup,
  cookies or updates, and it does not run while a group of the scratch name exists.
- A mode that needs a profile, a proxy group or an account gets one from your instance by
  reference; a stopped task does nothing with it. Products, links and texts are made up.
- It prints sites, modes, field names and counts, never a key, an email or a name from your
  instance. The details go to `stellar-aio-mcp-check.json` (`--results`); the exit status is 1 when a
  check failed. A mode the app refuses to create (it needs an account and the instance has none
  for the site, say) is listed as not checked and is not a failure.
- All sites take about 17 minutes (79 sites, 222 modes): writes are paced at one a second to stay
  under the API's limit of 60 a minute.

## Using the client alone

    import asyncio
    from stellar_aio.client import StellarClient

    async def main():
        stellar = StellarClient("<your key>")
        for instance in await stellar.instances():
            print(instance["id"], instance["appVersion"], instance["runningTasks"])
        await stellar.aclose()

    asyncio.run(main())

## Development

    uv sync
    uv run --no-sync python -m pytest tests -q

The tests fake the API; they never reach Stellar and need no key.
