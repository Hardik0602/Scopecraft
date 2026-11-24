"""A synthetic ServiceNowDocs-like git repo, built at test time under `tmp_path`.

Tests point a temporary global git config at it with `url.<file>.insteadOf`, so
the default `docs.repo` URL (https://github.com/ServiceNow/ServiceNowDocs.git)
is fetched from this local folder and no test touches the network.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

DEFAULT_REPO_URL = "https://github.com/ServiceNow/ServiceNowDocs.git"
RAW = "https://raw.githubusercontent.com/ServiceNow/ServiceNowDocs"

#: An https URL that the fixture git config routes to a folder that does not exist.
MISSING_REPO_URL = "https://github.com/ServiceNow/NoSuchRepo.git"


def git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return result.stdout.strip()


class DocsRepo:
    """Upstream working repo with one commit per `commit()` call, per branch."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True)
        git("init", "--quiet", "--initial-branch", "brazil", cwd=root)

    def checkout(self, branch: str, *, new: bool = False) -> None:
        if new:
            git("checkout", "--quiet", "-b", branch, cwd=self.root)
        else:
            git("checkout", "--quiet", branch, cwd=self.root)

    def write(self, rel: str, text: str | bytes) -> None:
        """Write a repo-relative file (use `markdown/...` for notes)."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")

    def delete(self, rel: str) -> None:
        (self.root / rel).unlink()

    def commit(self, message: str = "update") -> str:
        git("add", "-A", cwd=self.root)
        git("commit", "--quiet", "--allow-empty", "-m", message, cwd=self.root)
        return git("rev-parse", "HEAD", cwd=self.root)


def link(branch: str, rel: str, fragment: str = "") -> str:
    """Raw-GitHub URL of a note under `markdown/`, as the real docs write it."""
    return f"{RAW}/{branch}/markdown/{rel}" + (f"#{fragment}" if fragment else "")


def seed_brazil(repo: DocsRepo) -> str:
    """Standard synthetic content for the `brazil` branch; returns the commit."""
    repo.write("llms.txt", "# ServiceNow docs (synthetic)\n")
    repo.write("legal/README.md", "Legal folder outside markdown/; never synced.\n")
    repo.write(
        "markdown/api-reference/glide-record.md",
        "# GlideRecord\n\nQuery `incident` with GlideRecord.\n\n"
        f"See [business rules]({link('brazil', 'build/business-rules.md', 'when')}).\n",
    )
    repo.write(
        "markdown/build/business-rules.md",
        "# Business rules\n\n## When\n\nRuns on `x_acme_widget`.\n\n"
        f"Uses [GlideRecord]({link('brazil', 'api-reference/glide-record.md')}), "
        f"[old page]({link('australia', 'api-reference/glide-record.md')}) and "
        f"[missing]({link('brazil', 'api-reference/gone.md')}).\n",
    )
    repo.write("markdown/better-together/acme-widget-overview.md", "# Acme widgets\n")
    repo.write("markdown/build/empty.md", "")
    repo.write("markdown/build/blank.md", "  \n\n\t\n")
    repo.write("markdown/build/image/diagram.PNG", b"\x89PNG fake")
    repo.write("markdown/.DS_Store", b"\x00\x01")
    repo.write("markdown/build/latin1.md", b"caf\xe9\n")
    return repo.commit("brazil docs")


def use_fixture_repo(
    repo_root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, url: str = DEFAULT_REPO_URL
) -> None:
    """Route `url` to the local fixture repo through a temporary global git config.

    Every other https URL is routed to a missing local folder, so a test can never
    reach the network through git (git picks the longest matching `insteadOf`).
    """
    gitconfig = home / ".gitconfig-fixture"
    blocked = home / "no-network"
    gitconfig.write_text(
        "[user]\n\tname = Fixture\n\temail = fixture@acme.example\n"
        f'[url "file://{repo_root}"]\n\tinsteadOf = {url}\n'
        f'[url "file://{blocked}/"]\n\tinsteadOf = https://\n'
        "[init]\n\tdefaultBranch = brazil\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
