#!/usr/bin/python
"""Converge one user's directories or files before dropping root for user-owned paths."""

import os
import pwd
import stat
import subprocess
import tempfile

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.common.json import Direction, get_module_encoder


class PathModule(AnsibleModule):
    """Expose the diff request received from the Ansible action."""

    @property
    def show_diff(self):
        """Whether to return content and metadata differences."""
        return self._diff


def drop_privileges(name):
    """Irreversibly become the owner before accessing any user-controlled paths."""
    account = pwd.getpwnam(name)
    if os.getuid() != account.pw_uid:
        # AnsiballZ runs from a root-private zip. Load the standard module reply codec
        # before the permanent UID drop; do not make that zip readable by the user.
        get_module_encoder("legacy", Direction.MODULE_TO_CONTROLLER)
        os.initgroups(name, account.pw_gid)
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)


def validate(module, item):
    """Check the candidate as its owner before any root or user files are published."""
    account = pwd.getpwnam(module.params["user"])
    env = os.environ.copy()
    # PAM can set these to root's directories. Podman must derive them from user HOME.
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env.pop(key, None)
    env.update(
        HOME=account.pw_dir,
        USER=account.pw_name,
        LOGNAME=account.pw_name,
        XDG_RUNTIME_DIR=f"/run/user/{account.pw_uid}",
        DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{account.pw_uid}/bus",
        CONTAINERS_CONF_OVERRIDE="/dev/stdin",
    )
    # Podman reopens /dev/stdin. A pipe created by root cannot be reopened by the
    # service user; supply only the candidate bytes in a private anonymous file.
    with os.fdopen(os.memfd_create("containers.conf"), "w+b") as candidate:
        candidate.write(item["content"].encode("utf-8"))
        candidate.seek(0)
        os.fchmod(candidate.fileno(), 0o400)
        os.fchown(candidate.fileno(), account.pw_uid, account.pw_gid)
        result = subprocess.run(
            ["/usr/bin/podman", "--help"],
            stdin=candidate,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
            user=account.pw_uid,
            group=account.pw_gid,
            extra_groups=os.getgrouplist(account.pw_name, account.pw_gid),
            cwd=account.pw_dir,
            env=env,
        )
    if result.returncode:
        module.fail_json(
            msg=f"Invalid containers.conf: {item['path']}",
            stderr=result.stderr.decode("utf-8", "replace"),
        )


def by_privilege(items, user):
    """All privileged operations finish before the permanent drop in this module process."""
    yield from (item for item in items if not item["user_scope"])
    scoped = [item for item in items if item["user_scope"]]
    if scoped and user:
        drop_privileges(user)
    yield from scoped


def attributes(module, item, path, diff):
    """Use Ansible's file attribute semantics including check mode."""
    params = {
        key: item[key] for key in ("owner", "group", "mode") if item[key] is not None
    }
    attrs = module.load_file_common_arguments(dict(params, path=path))
    return module.set_fs_attributes_if_different(attrs, False, diff=diff)


def item_spec():
    """Common path fields; keep per-entry options local to the consuming module."""
    return {
        "path": {"type": "path", "required": True},
        "mode": {"type": "str", "required": True},
        "owner": {"type": "str"},
        "group": {"type": "str"},
        "user_scope": {"type": "bool", "default": False},
    }


def ensure(module, item):
    """Never traverse or repair an existing creation-only data directory."""
    path = item["path"]
    if item["create_only"]:
        if os.path.lexists(path):
            return False
        if not module.check_mode:
            module.run_command(
                [
                    "install",
                    "--directory",
                    "--mode",
                    item["mode"],
                    "--owner",
                    item["owner"],
                    "--group",
                    item["group"],
                    "--",
                    path,
                ],
                check_rc=True,
                expand_user_and_vars=False,
            )
        return True
    missing = []
    current = os.path.abspath(path)
    while not os.path.exists(current):
        missing.append(current)
        current = os.path.dirname(current)
    if not os.path.isdir(current):
        raise NotADirectoryError(current)
    if missing and module.check_mode:
        return True
    for directory in reversed(missing):
        os.mkdir(directory, int(item["mode"], 8))
        attributes(module, item, directory, {})
    return bool(missing) or attributes(module, item, path, {})


def previous(path):
    """File absence differs from an empty file. Never read a symlink target for a diff."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return stream.read()


def replace(module, path, data):
    """Publish complete bytes without temporarily exposing a private file."""
    fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        mask = os.umask(0o777)
        try:
            module.atomic_move(temporary, path)
        finally:
            os.umask(mask)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def converge(module, item):
    """Return the item result and independent content and metadata diffs."""
    path = item["path"]
    old = previous(path)
    new = item["content"].encode("utf-8")
    result = {"path": path, "changed": old != new}
    changes = []
    if old is None and module.show_diff and not new:
        changes.append(
            {
                "before": {"path": path, "state": "absent"},
                "after": {"path": path, "state": "file", "mode": item["mode"]},
            }
        )
    if result["changed"]:
        if module.show_diff and (old or new):
            changes.append(
                {
                    "before_header": path,
                    "after_header": path,
                    "before": (old or b"").decode("utf-8", "replace"),
                    "after": item["content"],
                }
            )
        if not module.check_mode:
            if old is not None and item["backup"]:
                result["backup_file"] = module.backup_local(path)
            replace(module, path, new)
    if old is not None or not module.check_mode:
        diff = {"before": {"path": path}, "after": {"path": path}}
        if attributes(module, item, path, diff):
            result["changed"] = True
            if module.show_diff:
                changes.append(diff)
    return result, changes


def main():
    """Only non-sensitive files may be passed to this diff-capable module."""
    options = dict(
        item_spec(),
        content={"type": "str", "required": True},
        backup={"type": "bool", "default": False},
        validate={"type": "bool", "default": False},
        effects={"type": "list", "elements": "str", "default": []},
        pending={"type": "str", "default": ""},
    )
    module = PathModule(
        argument_spec={
            "user": {"type": "str"},
            "directories": {
                "type": "list",
                "elements": "dict",
                "options": dict(
                    item_spec(), create_only={"type": "bool", "default": False}
                ),
            },
            "files": {"type": "list", "elements": "dict", "options": options},
        },
        supports_check_mode=True,
        mutually_exclusive=[("directories", "files")],
        required_one_of=[("directories", "files")],
    )
    results, paths, diffs, events, pending = [], [], [], set(), set()
    try:
        directories = module.params["directories"] is not None
        items = module.params["directories"] if directories else module.params["files"]
        for candidate in items:
            if candidate.get("validate"):
                validate(module, candidate)
        for item in by_privilege(items, module.params["user"]):
            if directories:
                row, changes = (
                    {"path": item["path"], "changed": ensure(module, item)},
                    [],
                )
            else:
                row, changes = converge(module, item)
            results.append(row)
            if row["changed"]:
                paths.append(row["path"])
                events.update(item.get("effects", []))
                if item.get("pending"):
                    pending.add(item["pending"])
                diffs.extend(changes)
    except (OSError, KeyError) as error:
        module.fail_json(
            msg=str(error), paths=paths, results=results, changed=bool(paths)
        )
    module.exit_json(
        changed=bool(paths),
        results=results,
        paths=paths,
        diff=diffs,
        effects=sorted(events),
        pending=sorted(pending),
    )


if __name__ == "__main__":
    main()
