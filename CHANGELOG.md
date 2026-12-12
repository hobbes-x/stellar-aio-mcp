# Changes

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
