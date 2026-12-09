#!/usr/bin/env python3
"""
GitHub One-Click Pusher
-----------------------
Run this script from anywhere. It uploads the folder containing this script
to a GitHub repository using Git and the GitHub CLI (gh).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def run(command: list[str], *, cwd: Path, capture: bool = False) -> subprocess.CompletedProcess:
    """Run a command and return its result."""
    return subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        check=False,
        capture_output=capture,
    )


def require_program(program: str, install_hint: str) -> None:
    if shutil.which(program) is None:
        print(f"\nERROR: '{program}' was not found.")
        print(install_hint)
        raise SystemExit(1)


def main() -> None:
    project_dir = Path(__file__).resolve().parent

    print("\n" + "=" * 48)
    print("             GITHUB ONE-CLICK PUSHER")
    print("=" * 48)
    print(f"\nProject folder: {project_dir}")

    require_program(
        "git",
        "Install Git first. See the README section 'Install Git'.",
    )
    require_program(
        "gh",
        "Install GitHub CLI (gh) and then run: gh auth login\n"
        "See the README section 'Install GitHub CLI'.",
    )

    auth = run(["gh", "auth", "status"], cwd=project_dir, capture=True)
    if auth.returncode != 0:
        print("\nERROR: GitHub CLI is not authenticated.")
        print("Run: gh auth login")
        if auth.stderr:
            print(auth.stderr.strip())
        raise SystemExit(1)

    repo_name = input(
        "\nEnter the GitHub repository name "
        "(or owner/repository): "
    ).strip()

    if not repo_name:
        print("ERROR: Repository name cannot be empty.")
        raise SystemExit(1)

    if any(ch.isspace() for ch in repo_name):
        print("ERROR: Repository name cannot contain spaces.")
        raise SystemExit(1)

    visibility = input("Make the repository public? [y/N]: ").strip().lower()
    visibility_flag = "--public" if visibility in {"y", "yes"} else "--private"

    git_dir = project_dir / ".git"
    if not git_dir.exists():
        print("\nInitializing Git repository...")
        result = run(["git", "init", "-b", "main"], cwd=project_dir)
        if result.returncode != 0:
            result = run(["git", "init"], cwd=project_dir)
            if result.returncode != 0:
                print("ERROR: Could not initialize Git.")
                raise SystemExit(result.returncode)
            run(["git", "branch", "-M", "main"], cwd=project_dir)

    branch_result = run(["git", "branch", "-M", "main"], cwd=project_dir)
    if branch_result.returncode != 0:
        print("ERROR: Could not set the current branch to 'main'.")
        raise SystemExit(branch_result.returncode)

    print("\nStaging project files...")
    result = run(["git", "add", "-A"], cwd=project_dir)
    if result.returncode != 0:
        print("ERROR: Could not stage files.")
        raise SystemExit(result.returncode)

    staged = run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=project_dir,
    )
    has_commit = run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=project_dir,
        capture=True,
    ).returncode == 0

    if staged.returncode == 1:
        message = input("\nCommit message [Update project]: ").strip()
        if not message:
            message = "Update project"
        result = run(["git", "commit", "-m", message], cwd=project_dir)
        if result.returncode != 0:
            print(
                "\nERROR: Commit failed. Check your Git name/email configuration:\n"
                "  git config --global user.name \"Your Name\"\n"
                "  git config --global user.email \"you@example.com\""
            )
            raise SystemExit(result.returncode)
    elif staged.returncode != 0:
        print("ERROR: Could not check staged changes.")
        raise SystemExit(staged.returncode)
    elif not has_commit:
        print(
            "\nERROR: There are no files to commit. Add at least one project file "
            "and try again."
        )
        raise SystemExit(1)
    else:
        print("No new changes to commit; the existing commit will be pushed.")

    print("\nChecking GitHub repository...")
    view = run(
        ["gh", "repo", "view", repo_name, "--json", "url", "-q", ".url"],
        cwd=project_dir,
        capture=True,
    )

    if view.returncode == 0:
        repo_url = view.stdout.strip()
        print(f"Repository already exists: {repo_url}")
    else:
        print(f"Creating {visibility_flag[2:]} GitHub repository...")
        create = run(
            ["gh", "repo", "create", repo_name, visibility_flag],
            cwd=project_dir,
        )
        if create.returncode != 0:
            print(
                "\nERROR: Could not create the repository. It may already exist "
                "under another account, or the name/owner may be invalid."
            )
            raise SystemExit(create.returncode)

        view = run(
            ["gh", "repo", "view", repo_name, "--json", "url", "-q", ".url"],
            cwd=project_dir,
            capture=True,
        )
        if view.returncode != 0:
            print("ERROR: Repository was created, but its URL could not be retrieved.")
            raise SystemExit(view.returncode)
        repo_url = view.stdout.strip()

    if not repo_url:
        print("ERROR: GitHub returned an empty repository URL.")
        raise SystemExit(1)

    remote = run(
        ["git", "remote", "get-url", "github"],
        cwd=project_dir,
        capture=True,
    )
    if remote.returncode == 0:
        result = run(
            ["git", "remote", "set-url", "github", repo_url],
            cwd=project_dir,
        )
    else:
        result = run(
            ["git", "remote", "add", "github", repo_url],
            cwd=project_dir,
        )

    if result.returncode != 0:
        print("ERROR: Could not configure the GitHub remote.")
        raise SystemExit(result.returncode)

    print("\nPushing to GitHub...")
    result = run(
        ["git", "push", "-u", "github", "main"],
        cwd=project_dir,
    )
    if result.returncode != 0:
        print(
            "\nERROR: Push failed. Check your network connection, repository "
            "permissions, and whether the remote contains commits that are not "
            "in your local project. No force-push was attempted."
        )
        raise SystemExit(result.returncode)

    print("\n" + "=" * 48)
    print("                 PUSH SUCCESSFUL")
    print("=" * 48)
    print(f"\nGitHub repository: {repo_url}\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nCancelled.")
        raise SystemExit(130)
