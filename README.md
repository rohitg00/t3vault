# t3vault

An owner-only store for the API keys your coding agents use. One Python file, standard library only.

Keys sit in one dotenv file that only your user can read. An agent gets them by running a command through `t3vault run`, so you do not have to paste a key into a chat, a prompt or a project's `.env` file. No t3vault command prints a value.

```sh
t3vault set OPENAI_API_KEY          # hidden prompt, then one check with the provider
t3vault list                        # the vault path and the stored names
t3vault run --only OPENAI_API_KEY -- python experiment.py
```

t3vault was written for sessions in [T3 Code](https://github.com/pingdotgg/t3code) and works with any agent or terminal. It is an independent project, not affiliated with T3 Code or its authors.

## Install

macOS or Linux, with Python 3.9 or later.

```sh
git clone https://github.com/rohitg00/t3vault
cd t3vault
less t3vault                                  # one file: read what will hold your keys
mkdir -p ~/.local/bin                         # or any directory on your PATH
install -m 755 t3vault ~/.local/bin/t3vault
```

The script starts `/usr/bin/python3`, whichever environment you call it from. If your Python lives elsewhere, change the first line.

To update, run `git pull`, read the diff, and run the `install` line again. t3vault never updates itself.

There is no t3vault package on PyPI, npm or Homebrew. A package with this name there is not this project.

## Commands

| Command | What it does |
|---|---|
| `t3vault set NAME [NAME ...]` | Asks for each value at a hidden prompt and stores it |
| `t3vault set NAME --from-file PATH` | Takes the value from a file, or from a pipe: `t3vault set NAME < key.txt` |
| `t3vault list` | Prints the vault path, then the stored names |
| `t3vault check [NAME ...]` | Asks each provider whether its key works |
| `t3vault rm NAME [NAME ...]` | Deletes keys |
| `t3vault run -- COMMAND ...` | Runs the command with every stored key in its environment |
| `t3vault run --only NAME,NAME -- COMMAND ...` | Runs the command with the named keys, and takes every other stored name out of its environment |
| `t3vault path` | Prints the vault file path, for dotenv loaders |

t3vault never takes a value as a command-line argument, so storing a key leaves nothing in shell history or in a process's argument list. Everything after `set` is read as a name: a key typed there is in your shell history, and if it happens to be a valid name, t3vault asks for its value.

`set` undoes the usual paste shapes (`export NAME=value`, `NAME=value`, quotes around the value). It refuses a value that has a line break, a control character, an invisible character or a single quote.

`run` passes the rest of the command line to the command untouched, and exits with the command's status. The command inherits the caller's environment, and a stored value replaces a variable of the same name there.

`--only` limits the stored names: the command gets the ones you list, and any other stored name is removed even when the caller's environment already has it. A variable that the vault does not hold is left alone. A listed name that is not in the vault stops the run before anything starts.

## Use with coding agents

Give the agent a rule in the instructions file it reads:

```
API keys are in t3vault. Run a command that needs keys with
`t3vault run --only NAME -- <command>`. Never print a key, the vault file
or the environment. If a key is missing, ask me to run `t3vault set NAME`.
```

- Add keys yourself with `t3vault set`. The value goes from the hidden prompt to the file and never enters the agent's context.
- Pass the fewest keys a command needs with `--only`.
- Keep `t3vault run` and `t3vault set` off an agent's list of commands that need no approval. `run` starts any command, and whatever `set` stores reaches every later one. `t3vault list` prints the vault path and the names, never a value.

## Provider checks

`check` sends one read-only request per key, and `set` does the same for the key it just stored unless you add `--no-check`. The result is "works", "rejected by the provider" or "could not verify".

`check` exits with status 1 when a key is rejected or is not in the vault, and 0 otherwise. Status 0 does not mean that every key was verified, so read the lines.

| Variable | Checked at |
|---|---|
| `OPENAI_API_KEY` | api.openai.com |
| `ANTHROPIC_API_KEY` | api.anthropic.com |
| `GEMINI_API_KEY`, `GOOGLE_API_KEY` | generativelanguage.googleapis.com |
| `OPENROUTER_API_KEY` | openrouter.ai |
| `XAI_API_KEY` | api.x.ai |
| `HF_TOKEN` | huggingface.co |
| `GROQ_API_KEY` | api.groq.com |
| `MISTRAL_API_KEY` | api.mistral.ai |
| `DEEPSEEK_API_KEY` | api.deepseek.com |
| `TOGETHER_API_KEY` | api.together.xyz |
| `FIREWORKS_API_KEY` | api.fireworks.ai |
| `CEREBRAS_API_KEY` | api.cerebras.ai |

The variable name decides where a key is sent, so store each key under its provider's name. The request goes over HTTPS and a redirect is not followed. Any other name is stored and reported as "not checked".

## Where keys live

`~/.config/t3code-vault/.env`, or `$T3VAULT_DIR/.env` when that variable is set. The directory is `0700` and the file `0600`, and both are set again on every command.

The file is plain dotenv, so other loaders can read it:

```sh
set -a; . "$(t3vault path)"; set +a          # a shell
node --env-file="$(t3vault path)" app.js     # Node 20.6 or later
```

Loading the file directly skips the `--only` limit and the name filter described below. A shell also runs any shell syntax in a file it sources, so source the vault only if t3vault wrote every line of it.

Node's `--env-file` keeps each value as stored. Other loaders have their own rules: python-dotenv replaces `${NAME}` inside a value unless it is called with `interpolate=False`. Only `t3vault run` is sure to pass a value exactly as stored.

## Security model

What t3vault does:

- Keeps keys in one file outside every project, readable by your user only.
- Takes a value at a hidden prompt, from a file or from a pipe, and prints names and statuses only.
- Sends a key to one place: its provider, during a check.
- Refuses to store or pass on the best-known names that change how programs start, such as `PATH`, `LD_PRELOAD`, `NODE_OPTIONS`, `GIT_SSH_COMMAND` or `BROWSER`. Whatever is in the vault reaches every command started with `run`, so such a name would turn one bad entry into code that runs each time. The lists are in the script. They cover the common cases and are not a sandbox: the rule that holds is to store only keys, under names you chose.
- Treats only a line feed as the end of a line, so one stored value cannot read back as two variables.
- Writes under a lock and replaces the file in one step, so two commands at once neither lose a key nor leave a half-written file.
- Puts a `.gitignore` in a vault directory it creates, so a dotfiles repository does not pick the file up.
- Keeps no log, sends no telemetry and makes no request other than checks.

What it does not do:

- It does not encrypt. The file is plain text: turn on full-disk encryption, and remember that backups hold a copy.
- It does not stop a program that runs as your user from reading the file. That includes a coding agent and everything the agent starts. What keeps an agent from printing a key is the rule you give it and the approvals you keep.
- It does not control the command you start with `run`. That command receives the keys you pass and can print or send them.
- It does not judge other variables. A stored `OPENAI_BASE_URL` or proxy setting changes where your keys are sent, so look at `t3vault list` now and then.
- It is not a password manager: no sync, no sharing, no recovery.

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Development

```sh
python3 -m unittest discover -s tests
```

The tests use a temporary home and vault directory and make no request to a provider, so they are safe to run on a machine with a real vault.

## Sponsorship

[GitHub Sponsors](https://github.com/sponsors/rohitg00) is the only funding channel. t3vault has no token, coin or wallet: see [SPONSORS.md](SPONSORS.md).

## License

[MIT](LICENSE)
