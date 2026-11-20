# action-hugo-build-rsync

Forgejo-Action to build a hugo site and rsync it somewhere.

Jobs:

- install required packages
  - curl, bash, openssh-client, rsync, tar, zstd
- restore cached `resources` and `hugo_cachedir`
- set variables depending on if it started from a PR or not
- run `hugo build`
- save/update caches for `resources` and `hugo_cachedir`
- rsync `public/*` somewhere
- if started from PR: add a comment to the PR pointing to where the build can be accessed (if the comment does not yet exist)

## Requirements

- alpine based image, e.g. `hugomods/hugo:exts-0.148.1`
- variable `SSH_KNOWN_HOSTS` (if using below example)
- secret `SSH_PRIVATE_KEY` (if using below example)

## PR builds and Branch builds

PR builds and branch builds behave differently from main branch builds and use the `pr_` prefixed variables.

### PR builds

The domain/folders/etc. are combined from `pr_domain`, `pr_subdomain` and `-pr-{TheCurrentPRsID}`.

Example:

- `pr_domain: development.example.com`
- `pr_subdomain: prod-test`
- PR ID: `1312`
- run with [hugoBaseurl](gohugo.io/methods/site/baseurl/) = <http://prod-test-pr-1312.development.example.com> (uses `pr_protocol`, defaults to `http`)
- rsync the files in `public/` to the directory `prod-test-pr-1312.development.example.com/`
- create a comment with a link to the build in the PR (once)

#### Deriving the PR inputs (`derive_pr_inputs`)

With the default `derive_pr_inputs: true`, every empty `pr_*` input is filled from the main build,
so a caller only sets what really differs for preview builds:

| input             | derived from                                                                                                                 |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `pr_subdomain`    | `main_domain`, lowercased and stripped of `.`/special characters (`template.polystammtisch.de` → `templatepolystammtischde`) |
| `pr_rsync_server` | `main_rsync_server`                                                                                                          |
| `pr_rsync_user`   | `main_rsync_user`                                                                                                            |
| `pr_rsync_args`   | `main_rsync_args`                                                                                                            |
| `pr_rsync_rsh`    | `main_rsync_rsh`                                                                                                             |

Not derived, because they are specific to the preview target: `pr_domain` (required for preview
builds), `pr_rsync_destination_basedir` (a path on the preview server, unrelated to
`main_rsync_destination_dir`) and `pr_protocol`.

With `derive_pr_inputs: false` every `pr_*` input is used verbatim and has to be set by the caller;
nothing is inherited from the main build.

### Branch builds

Branch builds (pushes to non-default branches) work similarly to PR builds but use the branch name instead of PR number. Forward slashes (`/`) in branch names are replaced with underscores (`_`).

The domain/folders/etc. are combined from `pr_domain`, `pr_subdomain` and `-branch-{SanitizedBranchName}`.

Example:

- `pr_domain: development.example.com`
- `pr_subdomain: prod-test`
- branch: `feature/new-component`
- run with [hugoBaseurl](gohugo.io/methods/site/baseurl/) = <http://prod-test-branch-feature_new-component.development.example.com> (uses `pr_protocol`, defaults to `http`)
- rsync the files in `public/` to the directory `prod-test-branch-feature_new-component.development.example.com/`
- does not create a PR comment, as there is no associated pull request

`pr_subdomain` can usually be omitted, see [Deriving the PR inputs](#deriving-the-pr-inputs-derive_pr_inputs).

## Server configuration

### rsync/ssh

This can be combined with [rrsync](https://man.archlinux.org/man/rrsync.1) to limit where the SSH key can write into via rsync.

If you add this to your `~/.ssh/authorized_keys` the specified key can only write into `/srv`; [`-munge`](https://man.archlinux.org/man/rsync.1#munge-links) is a security feature that breaks symlinks, that you can not access e.g. files outside of `/srv`.

```text
command="/usr/bin/rrsync -munge /srv",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding ssh-something YOUR KEY HERE
```

### Webserver

I use [caddy](https://caddyserver.com/) with this configuration for the PR builds:

```text
*.development.example.com:80 {
    root /srv
    rewrite /{host}{uri}
    @forbidden {
        path /.*
    }
    respond @forbidden 404
    file_server
}
```

It listens only on HTTP (tcp/80), as I do not want to have ACME certificates for every PR build (or setup wildcard certs).
Any subdomain under `.development.example.com` can be used, files are expected in `/srv/somesubdomain.development.example.com/` e.g. `/srv/myblog-pr-1.development.example.com`.

## Example usage

The values that have to be set are not commented, the commented ones show their default values.

```yaml
name: publish

on:
  pull_request:
    types: [opened, synchronize, reopened]
  push:
    branch: main
  workflow_dispatch:

jobs:
  build-and-publish:
    runs-on: docker
    container:
      # alpine based image with hugo installed
      image: "hugomods/hugo:exts-0.148.1"
    steps:
      - uses: actions/checkout@v4
        with:
          submodules: recursive
          fetch-depth: 1
      - uses: https://git.h.oluflorenzen.de/finkregh/actions/actions/hugo-build-rsync@main # or pin to version, e.g. @0.0.1
        with:
          #hugo_cachedir: "/tmp/hugo_cache"
          pre-build-cmds: '["hugo mod get -u ./..."]'
          #hugo_args: "--minify"
          main_domain: productiondomain.example.com
          # these will be combined to `prod-test-pr-${number}.testdomain.example.com`
          pr_domain: development.example.com
          # `derive_pr_inputs` (default true) computes pr_subdomain from main_domain and
          # inherits pr_rsync_server/user/args/rsh from their main_* counterparts.
          #pr_subdomain: prod-test
          #derive_pr_inputs: "true"
          # rsync to the users' $HOME
          main_rsync_destination_dir: ""
          #pr_rsync_destination_basedir:
          main_rsync_server: prod-rsync-host.example.com
          pr_rsync_server: development-rsync-host.example.com
          main_rsync_user: hopefully-not-root
          pr_rsync_user: caddy
          #main_rsync_rsh: "ssh"
          #pr_rsync_rsh: "ssh"
          #main_rsync_args: "-atv --progress --delete"
          #pr_rsync_args: "-atv --progress --delete"
          #main_protocol: "https"
          #pr_protocol: "http"
          ssh_known_hosts: ${{ vars.SSH_KNOWN_HOSTS }}
          ssh_secret_key: ${{ secrets.SSH_PRIVATE_KEY }}
          #forgejo_curl_source: "https://git.h.oluflorenzen.de/mirrors/forgejo-curl/raw/branch/main/forgejo-curl.sh"
```
