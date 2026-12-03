"""The environment of programs Scopecraft starts (M9 threat review, F1).

The proxy holds the cloud key in an environment variable (`cloud.apiKeyEnv`), and
every program it starts would inherit it. Some of those programs read
configuration the agent can write: `git` runs in project folders and honours the
project's `.git/config`, whose `core.fsmonitor` names a program git starts. So:

* `child_env()` is the environment for every program Scopecraft starts: the
  caller's environment without any variable registered with `hide_variable`
  (the loader registers `cloud.apiKeyEnv` whenever it loads the global config).
* `PROJECT_GIT_OPTIONS` go before every git command run in a folder Scopecraft
  does not own (a user project, the folder of a redaction profile or map), so the
  repository's own config cannot make git start a program.

`scopecraft proxy start` also removes the key variable from its own environment
once the cloud client has read it (`proxy/cloud_client.forget_key`).
"""

from __future__ import annotations

import os

#: Options for git commands run in folders Scopecraft does not own. `core.fsmonitor`
#: is the setting that makes read-only commands such as `rev-parse` and
#: `check-ignore` start a program named in the repository's config.
PROJECT_GIT_OPTIONS: tuple[str, ...] = ("-c", "core.fsmonitor=false")

#: Hidden from the start, before any config is loaded: the default of `cloud.apiKeyEnv`
#: (config/models.py; a test keeps them equal). The loader adds the configured name
#: (M9 security review, finding 4).
DEFAULT_KEY_VARIABLE = "GROQ_API_KEY"

_hidden: set[str] = {DEFAULT_KEY_VARIABLE}


def hide_variable(name: str) -> None:
    """Keep the environment variable `name` out of every program Scopecraft starts."""
    if name:
        _hidden.add(name)


def hidden_variables() -> frozenset[str]:
    """The variable names `child_env` leaves out (for tests and doctor)."""
    return frozenset(_hidden)


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """This process's environment without hidden variables, plus `extra`."""
    env = {name: value for name, value in os.environ.items() if name not in _hidden}
    if extra:
        env.update(extra)
    return env
