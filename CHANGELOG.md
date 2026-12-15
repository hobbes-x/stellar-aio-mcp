# Changes

## 0.5.0

- `install_update` no longer says `done` when it has only sent the install. After the call it
  watches the update state for up to 30 seconds and says `installedNow` only when the instance
  reports the new versions; otherwise it gives the state, what it means and what to do. On
  macOS an install sent through the API downloaded the update and then waited, state "ready",
  for a click on Install & Restart in the app; quitting the app and opening it again installed it.
- Its preview names the groups that have running tasks and gives the steps to take first: stop
  the tasks, close the captcha harvesters in the app (they are not in the API), install, check.
  `force` is described as what was seen: it stops the tasks, and they come back after the
  restart only if the app's Auto-Start Tasks on Restart setting says so.
- `check_update` adds `hints` that say what the state means ("ready": downloaded, not installed).
  `updateAvailable` of `list_instances` was seen to stay true after an install; trust
  `check_update`.

## 0.4.0

- `start_tasks` and `restart_tasks` say under `hints` when the tasks are of a site that uses
  Shape harvesters (Target, Bandai, SportChekCa) and no harvester for it is running. The tasks
  are started all the same: the look comes after the start and never refuses one. It costs one
  status read for each harvester group, reads nothing for other sites, stops at the first
  harvester found running for the site, and is limited to 30 status reads a minute and fifteen
  seconds.
- Shopify's "Use Rakuten?" (`stanley-cashback-confirm`) is a verified kind now: true or false. A
  task made through the connector with a plain `true` showed the box ticked in the app. Every
  kind of field in the schemas seen has a verified form; "not verified" stays for a kind a later
  schema may bring.
- A text is checked against the `pattern` of its field and refused with the schema's own message
  (`patternError`), when the schema gives the pattern as text. The one field seen with a pattern
  (Shopify's Price Check) comes with an empty one from the API: its text is sent as before, now
  with a note that passes the form's message on, and `site_schema` puts that message in `sendAs`.
- With `strict=false`, `notes` names each choice that went out although the schema does not list
  it (a harvester's browser the schema does not name, or a slip).
- `group_statuses` passes on `cartEvents`, `checkoutEvents` and `declineEvents` when a status has
  them. The API's description does not list them.
- The wiki says what is known of Target's `login` mode and of a tag product's `maxPrice` (the
  app keeps it; whether a task uses it was not tested).
- `group_statuses` says under `hints` when tasks say "Invalid Mode": the app took their start
  and did not run them. Seen on a task of a mode its site no longer lists.
- Ten modes that make an account, reset a password or sign up to a newsletter were started for the first time
  (What was tested).

## 0.3.2

- Documentation only; the server, the client and the check are as in 0.3.1.
- The README is now a short start: what this is, the warning, a quick start, the settings and
  the tools. The rest moved to the wiki (https://github.com/hobbes-x/stellar-aio-mcp/wiki), a
  page for each subject: Setup, Using it, Harvesters, How settings are checked,
  Troubleshooting, What was tested, Check your own instance, Python client, Development.
- New there: which scope of the key each tool needs, how to update, a page on what an error or
  a task's status means and what to do, and a page on the Python client.

## 0.3.1

- `group_statuses` names the account a task is using (`account`: id, name, email, group). A task
  made without an account gets one from the app, by its profile's email, and the task's status
  is the only place that says which. A key without the `accounts` scope gets the account's id.
- An order has been placed: a Target task made and started through the connector checked out,
  and `list_orders` showed the order. The README's tested section says how it went, and what
  happened when a sign-in was refused by the site's Shape protection.
- Correction in the README: two of the "three things the schema does not say" are in the schema
  (`uiParams.profile.requiredWithoutAccount`, and a required date).

## 0.3.0

- **Correction: Shape harvesters are in the API.** Versions up to 0.2.0 said, in the README, in
  the server's instructions and in `hints`, that the API can neither see nor start a harvester.
  It can: each Shape harvester of the app's Harvesters tab is a task group of the site `ShapeV2`,
  which the app's list of sites leaves out.
- New tool `list_harvesters`: every Shape harvester with its task, the site it makes cookies for,
  its browser, cookies per task and proxy group, whether it runs and what it says. The task
  tools work on a harvester by that task id: `start_tasks`, `stop_tasks`, `edit_tasks`,
  `task_log`, and `create_tasks` for one more inside an existing harvester group.
- `hints` and the server's instructions now point to `list_harvesters` and say that a wait of a
  few seconds for Shape cookies is normal while a harvester runs.
- Fixed: a start or end time on a Thursday was refused ("must be a weekday and a time"). Every
  earlier version had the bug.
- A date (`datetime`) is written with its month, day and hour in two digits, as a task made in
  the app holds it.
- Shopify's "Add Membership?" (`mattel-rlc-confirm`) is a verified kind now: true or false.

## 0.2.0

- `list_task_groups` takes `only_running`: the groups that have running tasks, how many run in
  each and what they say most often, in one call. Before, the statuses of every group had to be
  asked for one by one.
- `group_statuses` takes `wait_seconds` (up to 30): it waits before it reads, so that a start can
  be followed by "what do the tasks say by now".
- `group_statuses` and `list_task_groups` with `only_running` say under `hints` when running
  tasks wait for a harvester (Shape cookies, a captcha) or are refused by a site's Shape
  protection ("Shape Ban"). The API can neither see nor start a harvester; it has to be opened
  or changed in the app.
- The client's `User-Agent` names the installed version.
- Checked against an instance on macOS as well as on Windows (the README says what was run
  where).

## 0.1.1

- The PyPI page links to the repository.

## 0.1.0

- First release.
