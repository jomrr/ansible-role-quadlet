"""Shared execution and change reporting for the rootless Quadlet host batches."""

import os
import pwd
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Account:
    """Identity resolved on the managed host, never from caller-supplied UID metadata."""

    entry: pwd.struct_passwd

    @classmethod
    def resolve(cls, name: str):
        """Refuse to run a rootless operation as root."""
        entry = pwd.getpwnam(name)
        if entry.pw_uid == 0:
            raise ValueError(f"{name}: a rootless service account must not have UID 0")
        return cls(entry)

    def environment(self) -> dict[str, str]:
        """Do not inherit root's XDG paths, Podman overrides or D-Bus address."""
        user = self.entry
        runtime = f"/run/user/{user.pw_uid}"
        return {
            "PATH": os.defpath + ":/usr/sbin:/sbin",
            "LC_ALL": "C",
            "HOME": user.pw_dir,
            "USER": user.pw_name,
            "LOGNAME": user.pw_name,
            "XDG_RUNTIME_DIR": runtime,
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
        }

    def assume(self) -> None:
        """Permanently drop all root credentials in the dedicated filesystem worker."""
        user = self.entry
        os.initgroups(user.pw_name, user.pw_gid)
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
        os.environ.clear()
        os.environ.update(self.environment())
        os.chdir("/")

    def run(self, args: list[str], *, data=None, stdin=None, env=None):
        """Exec as the service account; confidential data is never a command argument."""
        user = self.entry
        return subprocess.run(
            args,
            input=data,
            stdin=stdin,
            capture_output=True,
            check=False,
            cwd="/",
            env=self.environment() | (env or {}),
            user=user.pw_uid,
            group=user.pw_gid,
            extra_groups=os.getgrouplist(user.pw_name, user.pw_gid),
        )


def users_spec(options: dict) -> dict:
    """All host modules take named groups of module-specific entries."""
    return {
        "type": "list",
        "required": True,
        "elements": "dict",
        "options": {"name": {"type": "str", "required": True}, **options},
    }


class HostBatch:
    """Return only explicit item results, grouped by the service user who owns them."""

    def __init__(self):
        self.users = {}
        self.changes = {}
        self.diffs = []

    def record(self, name: str, rows: list, key: str, **metadata) -> None:
        """Commit completed (including partially completed) work to the host report."""
        self.users[name] = {"results": rows, **metadata}
        changed = [row[key] for row in rows if row["changed"]]
        if changed:
            self.changes[name] = changed

    def result(self) -> dict:
        """This projection is also safe to return on failure."""
        return {
            "changed": bool(self.changes),
            "users": self.users,
            "changes": self.changes,
            "diff": self.diffs,
        }

    def fail(self, module, name: str, message: str, **details):
        """Include prior users and the safe progress of the failing user."""
        message = f"{name}: {message}"
        module.fail_json(msg=message, invocation={}, **self.result(), **details)

    def run_users(self, module, operation):
        """Stop on the first failure and retain earlier entries of this account and host."""
        for user in module.params["users"]:
            rows = []
            name = user["name"]
            try:
                operation(Account.resolve(name), user, rows)
            except (OSError, KeyError, ValueError) as error:
                self.record(name, rows, "name")
                self.fail(module, name, str(error))
            self.record(name, rows, "name")
        module.exit_json(invocation={}, **self.result())
