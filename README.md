# stellar-aio-mcp

An unofficial [MCP](https://modelcontextprotocol.io) server and async Python client for the
[Stellar AIO Public API](https://api.stellaraio.com/v1/openapi.json). It lets an MCP client such as
Claude read and control your Stellar desktop apps: tasks, statuses and logs, Shape harvesters, tag
groups, checkouts, backups and updates.

Not affiliated with or endorsed by Stellar AIO.

**Read this first.** This connector can start tasks, and a started task can spend money. It was
built and tested against one instance (Stellar 4.1.1 on Windows, later the same instance restored
on macOS; a US-English computer, one account's sites and settings);
[What was tested](https://github.com/hobbes-x/stellar-aio-mcp/wiki/What-was-tested) says exactly what, and what was not. Another version of the
app, another language or another site may behave differently: run the
[check](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Check-your-own-instance) against your own instance before you rely on it, and try a
new kind of task stopped first. It is licensed under Apache-2.0 and comes with no warranty (see
`LICENSE`); what your tasks buy, enter or change is yours to answer for.

## Quick start

1. On every computer whose app you want to reach, open Stellar and go to Settings, Account,
   Public API. Create a key (it is shown once), choose its scopes and turn on **Allow Public
   API**. A key with only `read` and `orders` gives a connector that can look but not change
   anything: start with that.
2. Add the server to your MCP client. With [uv](https://docs.astral.sh/uv/) there is nothing to
   install first. Claude Code:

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

3. Restart the client and ask: "Which Stellar instances are online, and what is running?"

The key goes in the MCP client's configuration or in a file, never in a chat: Stellar's own guide
says to keep it out of AI chats, screenshots and shared code. Delete a key in the app to revoke
it at once.

[Setup](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Setup) has every step: what each scope allows, keeping the key in a file or in
1Password, several instances, updating, and how to see that it works.

## Settings

| Variable | Meaning |
| --- | --- |
| `STELLAR_API_KEY` | The API key. |
| `STELLAR_ENV_FILE` | Instead of the key: a file of `STELLAR_...=value` lines, for example `STELLAR_API_KEY=...`. Keep it outside any repository and readable by you only (`chmod 600`). The environment wins over the file. |
| `STELLAR_API_KEY_REF` | Instead of the key: its 1Password reference (`op://Vault/item/credential`). Read once with the 1Password CLI on the first tool call and kept in memory only, so the key is in no config file. |
| `STELLAR_TIMEZONE` | Optional zone for times, e.g. `America/New_York`. Default: this computer's zone. |
| `STELLAR_INSTANCES` | Optional names for your instances: `office=<instance id>,server=<instance id>`. Ids come from `list_instances`. |

## What to ask

- "Which Stellar instances are online, and what is running?"
- "What did my Target group do in the last hour? Summarise the errors."
- "How many checkouts and declines today, by site?"
- "Make ten stopped Target shipping tasks in group X for TCIN 12345678, one per profile of my
  group Y, with proxy group Z. Do not start them."
- "Set the delay of every task in group X to 4000."
- "Start group X, tell me what the tasks say after ten seconds, and stop any that say
  'Corrupted Task Data'."
- "Is a Shape harvester for Target running? If not, start one."

Nothing starts unless `start_tasks` or `restart_tasks` is called, and tasks are always created
stopped. [Using it](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Using-it) goes through each job and the habits that keep it safe.

## Tools

**Read (change nothing):** `list_instances`, `list_task_groups`, `list_harvesters`, `list_tasks`,
`get_task`, `group_statuses`, `task_log`, `group_log_summary`, `site_schema`, `list_proxy_groups`,
`list_profile_groups`, `list_account_groups`, `list_tag_groups`, `tag_group_products`, `list_orders`,
`orders_summary`, `list_declines`, `list_backups`, `check_update`.

**Write:** `create_task_group`, `rename_task_group`, `create_tasks`, `edit_tasks`, `start_tasks`,
`stop_tasks`, `restart_tasks`, `create_tag_group`, `add_tag_products`, `create_backup`.

**Destructive:** `delete_task_group`, `delete_tasks`, `replace_tag_products`, `delete_tag_products`,
`clear_account_cookies`, `install_update`. Without `confirm=true` these only show what they would do.

Starting or restarting tasks can check out and spend money. Your MCP client asks before each tool
call unless you have allowed that tool; allow the read tools freely and think before allowing the
rest.

## What it never shows

- The API key: not in tool results, errors, logs or `repr`.
- Task-group webhooks (they hold webhook URLs).
- Passwords and sessions kept in a task's settings (account-making modes have a password field): shown as `<hidden>`.
  A yes/no switch is shown as it is, whatever its name.
- Anything the API itself withholds: addresses, cards, proxies, account passwords and cookies.

## Documentation

| Page | What is in it |
| --- | --- |
| [Setup](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Setup) | Every step from the key to the first answer; scopes, the key in a file or in 1Password, updating. |
| [Using it](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Using-it) | What to ask, job by job: seeing what runs, making and changing tasks, starting, tag groups, checkouts. |
| [Harvesters](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Harvesters) | Shape harvesters through the task tools, and what "Waiting for Shape Cookies" and "Shape Ban" mean. |
| [How settings are checked](https://github.com/hobbes-x/stellar-aio-mcp/wiki/How-settings-are-checked) | What `create_tasks` and `edit_tasks` refuse, change and fill in, and why. |
| [Troubleshooting](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Troubleshooting) | What an error or a task's status means, and what to do. |
| [What was tested](https://github.com/hobbes-x/stellar-aio-mcp/wiki/What-was-tested) | What was run against a real instance, with the numbers, and what was not. |
| [Check your own instance](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Check-your-own-instance) | The check that comes with the package. |
| [Python client](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Python-client) | The client without MCP. |
| [Development](https://github.com/hobbes-x/stellar-aio-mcp/wiki/Development) | Running the tests and a copy of your own. |

What changed from version to version:
[CHANGELOG.md](https://github.com/hobbes-x/stellar-aio-mcp/blob/main/CHANGELOG.md).
