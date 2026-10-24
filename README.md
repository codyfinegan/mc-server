# mc-server
A python utility to manage my Minecraft server

[![pre-commit.ci status](https://results.pre-commit.ci/badge/github/codyfinegan/mc-server/main.svg)](https://results.pre-commit.ci/latest/github/codyfinegan/mc-server/main) ![python tests](https://img.shields.io/github/actions/workflow/status/codyfinegan/mc-server/python-test.yml) ![license](https://img.shields.io/github/license/codyfinegan/mc-server) ![language](https://img.shields.io/github/languages/top/codyfinegan/mc-server) | [![codecov](https://codecov.io/gh/codyfinegan/mc-server/branch/main/graph/badge.svg?token=H0Q8D38QJP)](https://codecov.io/gh/codyfinegan/mc-server)

## Installation

### System packages
mctl drives a few external programs. On Debian 13 (or Ubuntu with the same packages available):

```sh
sudo apt install openjdk-25-jre-headless screen
sudo apt install --no-install-recommends restic
```

restic's recommended packages only serve its offline HTML manual (jQuery, Sphinx theme, fonts) and `restic mount` (FUSE), neither of which mctl uses.

| Program | Used for | Notes |
|---|---|---|
| Java 25+ | MCA Selector, packwiz, and the server itself | Any vendor works, e.g. Eclipse Temurin from the [Adoptium apt repo](https://adoptium.net/installation/linux/). Set `[java] path` if it isn't `/usr/bin/java`. |
| `screen` | Runs the server console | Tested with 4.9. |
| `restic` | Backups | Only needed if you configure `[restic]`. |

### Jars
These aren't packaged; download them and point the config at them.

- [MCA Selector](https://github.com/Querz/mcaselector/releases) 2.9 (`mcaselector-2.9.jar`) for chunk pruning, `[mca] jar`.
- [packwiz-installer-bootstrap](https://github.com/packwiz/packwiz-installer-bootstrap/releases) (`packwiz-installer-bootstrap.jar`) for mods, `[packwiz] bootstrap_jar`.

### mctl
Install with [uv](https://docs.astral.sh/uv/): clone the project and run `uv tool install .` to put `mctl` on your PATH. uv fetches Python 3.13 itself if the system doesn't have it.

### Configure
1. Copy `config.example.toml` to `~/.config/mctl/config.toml` and edit it. Leave out any optional section you don't use.
2. In the server's `server.properties`, set:
   ```properties
   enable-rcon=true
   rcon.password=<something long>
   management-server-enabled=true
   management-server-port=25585
   management-server-tls-enabled=false
   ```
   and `chmod 600 server.properties`, since it holds both passwords.
3. Run `mctl doctor` to check everything is in place.

## Development
Run `uv sync` to create the virtualenv with dev dependencies, then `uv run pytest` to run the tests.
Linting and formatting use ruff (`uv run ruff check .` / `uv run ruff format .`).

Project uses pre-commit. Install using `uv run pre-commit install` and then confirm the webhook passes.

Commit messages must follow [Conventional Commits](https://www.conventionalcommits.org/) (e.g. `feat: add backup pruning`, `fix(mca): handle empty region`).
The pre-commit `commit-msg` hook enforces this locally, and CI checks every commit in a pull request plus the PR title.
Use `uv run cz commit` for an interactive prompt.

Releases are automated with [release-please](https://github.com/googleapis/release-please): merging to `main` updates a release PR with the next version and changelog, and merging that PR tags the release. The package version comes from that tag via setuptools_scm.
