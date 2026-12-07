#!/usr/bin/python
"""Prepare rootless service identities and their systemd managers in one host call."""

from __future__ import annotations

import grp
import os
import pwd
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.quadlet_host import (
    Account,
    HostBatch,
    trusted_parent,
    users_spec,
)


@dataclass(frozen=True)
class Desired:
    """Only account metadata, never containers, environment or secrets."""

    name: str
    home: str
    shell: str
    uid: int | None

    def validate(self) -> None:
        """Reject unsafe input before looking up or modifying accounts."""
        if self.name in ("", ".", "..") or "/" in self.name:
            raise ValueError("invalid service account name")
        path = Path(self.home)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("home must be an absolute path without '..'")

    def modifications(self, entry: pwd.struct_passwd, gid: int | None) -> list[str]:
        """Match usermod for the four fields managed by the role; never move home contents."""
        flags = []
        if self.uid is not None and self.uid != entry.pw_uid:
            flags.extend(["--uid", str(self.uid)])
        if entry.pw_gid != gid:
            flags.extend(["--gid", self.name])
        if entry.pw_dir != self.home:
            flags.extend(["--home", self.home])
        if entry.pw_shell != self.shell:
            flags.extend(["--shell", self.shell])
        return flags


def command(*args: str) -> str:
    """Keep exec failures local so the batch can report earlier successful steps."""
    completed = subprocess.run(
        args,
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": os.defpath + ":/usr/sbin:/sbin", "LC_ALL": "C"},
    )
    if completed.returncode:
        raise ValueError(
            f"{args[0]}: {completed.stderr.strip() or completed.returncode}"
        )
    return completed.stdout.strip()


def home_mode() -> int | None:
    """Match the Linux user module: HOME_MODE overrides UMASK when login.defs exists."""
    try:
        lines = Path("/etc/login.defs").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    mask = 0o022
    for line in lines:
        fields = line.partition("#")[0].split()
        if len(fields) >= 2:
            if fields[0] == "HOME_MODE":
                return int(fields[1], 8)
            if fields[0] == "UMASK":
                mask = int(fields[1], 8)
    return 0o777 & ~mask


def create_home(path: Path, entry: pwd.struct_passwd) -> None:
    """Populate and chown the skeleton under a private parent before publishing it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        tree = Path(stage, "home")
        skel = Path("/etc/skel")
        if skel.is_dir():
            shutil.copytree(skel, tree, symlinks=True)
        else:
            tree.mkdir()
        mode = home_mode()
        if mode is not None:
            tree.chmod(mode)
        for directory, dirs, files in os.walk(tree):
            for name in dirs + files:
                os.lchown(os.path.join(directory, name), entry.pw_uid, entry.pw_gid)
        os.chown(tree, entry.pw_uid, entry.pw_gid)
        tree.rename(path)


def ensure_home(path: Path, entry: pwd.struct_passwd, check: bool) -> bool:
    """Do not modify existing homes or materialize placeholder homes."""
    if str(path) in ("/nonexistent", "/dev/null", "/var/empty"):
        return False
    try:
        parent, shared = trusted_parent(path.parent)
    except ValueError:
        # Only the account may traverse a user-controlled parent to check its home.
        if Account(entry).run(["test", "-d", str(path)]).returncode == 0:
            return False
        raise
    if os.path.lexists(parent / path.name):
        return False
    if shared:
        raise ValueError(f"{path}: unsafe creation in shared {parent}")
    if not check:
        create_home(parent / path.name, entry)
    return True


def group_id(name: str) -> int | None:
    """Use NSS, as the standard group and user modules do."""
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        return None


def observe(name: str, accounts: dict) -> pwd.struct_passwd:
    """Publish the host's current identity, even if a subsequent operation fails."""
    entry = pwd.getpwnam(name)
    accounts[name] = {"uid": entry.pw_uid, "home": entry.pw_dir}
    return entry


def prepare(user: Desired, check: bool, rows: list, accounts: dict) -> None:
    """Finish one account before moving on; record a step only after it succeeded."""

    def change(step: str, *argv: str) -> None:
        if not check:
            command(*argv)
        rows.append({"name": step, "changed": True})

    user.validate()
    try:
        entry = observe(user.name, accounts)
    except KeyError:
        entry = None
    if user.uid == 0 or (entry and entry.pw_uid == 0):
        raise ValueError("a rootless service account must not have UID 0")
    gid = group_id(user.name)
    if gid is None:
        change("group", "groupadd", "--system", "--", user.name)
        if not check:
            gid = grp.getgrnam(user.name).gr_gid
    if entry is None:
        uid_args = [] if user.uid is None else ["--uid", str(user.uid)]
        change(
            "account",
            "useradd",
            "--system",
            "--add-subids-for-system",
            "--gid",
            user.name,
            "--home-dir",
            user.home,
            "--shell",
            user.shell,
            "--no-create-home",
            *uid_args,
            "--",
            user.name,
        )
        if check:
            return  # No host UID, linger or user manager until the account actually exists.
        entry = observe(user.name, accounts)
    flags = user.modifications(entry, gid)
    if flags:
        change("attributes", "usermod", *flags, "--", user.name)
        if not check:
            entry = observe(user.name, accounts)
    if ensure_home(Path(user.home), entry, check):
        rows.append({"name": "home", "changed": True})
    if not Path("/var/lib/systemd/linger", user.name).exists():
        change("linger", "loginctl", "enable-linger", "--", user.name)
    unit = f"user@{entry.pw_uid}.service"
    if command(
        "systemctl", "show", "--property=ActiveState", "--value", "--", unit
    ) not in (
        "active",
        "activating",
    ):
        change("manager", "systemctl", "start", "--", unit)


def main():
    """Publish only host-observed identities, including in check mode."""
    module = AnsibleModule(
        argument_spec={
            "users": users_spec(
                {
                    "uid": {"type": "int"},
                    "home": {"type": "path"},
                    "shell": {"type": "str", "default": "/usr/sbin/nologin"},
                }
            )
        },
        supports_check_mode=True,
    )
    batch = HostBatch()
    accounts: dict = {}
    for item in module.params["users"]:
        name = item["name"]
        rows: list = []
        try:
            user = Desired(
                name,
                item["home"] if item["home"] is not None else f"/var/lib/{name}",
                item["shell"],
                item["uid"],
            )
            prepare(user, module.check_mode, rows, accounts)
        except (OSError, KeyError, ValueError) as error:
            batch.record(name, rows, "name")
            batch.fail(module, name, str(error), accounts=accounts)
        batch.record(name, rows, "name")
    module.exit_json(accounts=accounts, **batch.result())


if __name__ == "__main__":
    main()
