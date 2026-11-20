# action-prettier-markdown

Forgejo-Action to format code with Prettier and lint Markdown files with Markdownlint, then automatically commit any fixes.

## Jobs

- Extract the current branch name for proper checkout
- Checkout the repository with full history
- Discover which prettier plugins the repository declares
- Restore/install Prettier and its plugins in a cached temp toolkit directory
- Run Prettier
- Run Markdownlint (non-blocking first pass)
- Commit and push any formatting/linting fixes automatically
- Run Markdownlint again in blocking mode to show issues still present in the pipeline state

## Requirements

- Repository with write access for the action to commit changes
- Compatible with any runner that supports composite actions (needs `node`/`npm`, as before)

## Inputs

| Input                                                                         | Description                                                                                                                                 | Required | Default          |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- | -------- | ---------------- |
| `prettier_plugins`                                                            | Prettier plugins to install, space-separated. `auto` infers them from the repository (see below). An explicit list overrides the inference. | No       | `auto`           |
| `prettier_options`                                                            | Prettier CLI options                                                                                                                        | No       | `--write .`      |
| `markdownlint_globs`                                                          | Glob pattern for markdownlint                                                                                                               | No       | `**/*.md`        |
| `skip_checkout`                                                               | Skip the checkout step (useful when the calling workflow already checked out the code)                                                      | No       | `false`          |
| `skip_commit`                                                                 | Skip the commit and push step                                                                                                               | No       | `false`          |
| `commit_message` / `commit_user_name` / `commit_user_email` / `commit_author` | Auto-commit settings                                                                                                                        | No       | see `action.yml` |

## Plugin discovery (`prettier_plugins: auto`)

With the default `auto`, the plugin set is inferred from the repository, so a caller does not have to
repeat it in the workflow:

1. the `plugins` entries of the resolved prettier config (`.prettierrc*`, `prettier.config.*`, or the
   `prettier` key in `package.json`), and
2. every `prettier-plugin-*` entry in the `dependencies`/`devDependencies` of `package.json`.

Scoped packages such as `@htnabe/prettier-plugin-hugo-post` are supported: the scope is part of the
package name and is kept when the set is inferred from the config or from `package.json`.

`prettier-plugin-merge` is always loaded last, because it has to wrap the other plugins.

```js
// .prettierrc.cjs — declare once, use in editor and CI
module.exports = {
  plugins: [
    "prettier-plugin-toml",
    "prettier-plugin-sh",
    "prettier-plugin-merge",
  ],
};
```

If nothing is found, the action emits a warning and only prettier's builtin languages are formatted.

## No repository files are modified

Prettier and the plugins are installed into `$RUNNER_TEMP/prettier-toolkit-<hash>` and cached with
`actions/cache`, keyed on the plugin set, the node version and the ISO week (so a floating prettier
version cannot pin the cache forever). The workspace is never used for installation:

- the repository config is **not** rewritten, and no `.prettierrc` is generated;
- no `node_modules` entry is created or symlinked in the workspace;
- when the config lists bare plugin names (prettier resolves those relative to the config file, with
  an ESM import that ignores `NODE_PATH`), a temporary merged config is written to `$RUNNER_TEMP`.
  It spreads the repository config and points every plugin at its toolkit copy, and is passed via
  `--config`. Options from the repository config are preserved.
- a `.mjs` repository config gets an `.mjs` temp config (loaded with `import()`); everything else
  gets CommonJS.

Limitation: passing `--config` disables prettier's own config search, so nested per-directory
prettier configs in the repository are not applied.

## Example usage

```yaml
name: Format and Lint

on:
  pull_request:
    types: [opened, synchronize, reopened]
  push:
    branches: [main]

jobs:
  format-and-lint:
    runs-on: ubuntu-latest
    steps:
      - uses: https://git.h.oluflorenzen.de/finkregh/actions/actions/prettier-markdown@v1
        # no inputs needed: plugins come from .prettierrc.cjs / package.json
```

## Configuration

The action uses default configurations but can be customized by:

- Prettier: <https://prettier.io/docs/options>
- Markdownlint: <https://github.com/DavidAnson/markdownlint-cli2>

## Notes

- Commits are made with the user "ci-linting" to distinguish automated changes
- The action continues on error during the first Markdownlint pass to allow fixes to be committed
- A second, blocking Markdownlint run ensures the repository meets all linting standards
