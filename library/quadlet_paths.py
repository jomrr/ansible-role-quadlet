#!/usr/bin/python
"""Converge host-wide path batches with one permanently deprivileged worker per user."""

import contextlib
import io
import json
import os
import stat
import tempfile
from pathlib import Path

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.common.json import Direction, get_module_encoder
from ansible.module_utils.quadlet_host import Account, HostBatch, users_spec


class PathModule(AnsibleModule):
    """Expose the diff request received from the Ansible action."""

    @property
    def show_diff(self):
        """Whether to return content and metadata differences."""
        return self._diff


def validate(module, account, item, batch):
    """Preflight every user's candidate before the first destination is opened."""
    with os.fdopen(os.memfd_create("containers.conf"), "w+b") as candidate:
        candidate.write(item["content"].encode("utf-8"))
        candidate.seek(0)
        os.fchmod(candidate.fileno(), 0o400)
        os.fchown(candidate.fileno(), account.entry.pw_uid, account.entry.pw_gid)
        result = account.run(
            ["/usr/bin/podman", "--help"],
            stdin=candidate,
            env={"CONTAINERS_CONF_OVERRIDE": "/dev/stdin"},
        )
    if result.returncode:
        batch.fail(
            module,
            account.entry.pw_name,
            f"Invalid containers.conf: {item['path']}",
            stderr=result.stderr.decode("utf-8", "replace"),
        )


def trusted_parent(path, links=0):
    """Resolve only root-controlled components, in traversal order, including symlinks."""
    if path == path.parent:
        return path, False
    parent, shared = trusted_parent(path.parent, links)
    if path.name == "..":  # A root-owned relative symlink can point to e.g. ../run.
        return trusted_parent(parent.parent, links)
    node = parent / path.name
    try:
        info = node.lstat()
    except FileNotFoundError:
        if shared:
            raise ValueError(f"{node}: unsafe creation in shared {parent}") from None
        return node, False
    if info.st_uid != 0:
        raise ValueError(f"{node}: ancestor is not owned by root")
    if stat.S_ISLNK(info.st_mode):
        if links >= 40:
            raise ValueError(f"{node}: too many symbolic links")
        return trusted_parent(parent / node.readlink(), links + 1)
    writable = bool(info.st_mode & 0o022)
    if not stat.S_ISDIR(info.st_mode) or (writable and not info.st_mode & stat.S_ISVTX):
        raise ValueError(f"{node}: unsafe ancestor of privileged destination")
    # In a sticky directory only an already existing root-owned entry is stable.
    return node, writable


def trusted_destination(item):
    """Never traverse a service-controlled ancestor in a privileged operation."""
    path = Path(item["path"])
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{path}: privileged path must be absolute without '..'")
    parent, shared = trusted_parent(path.parent)
    if item.get("create_only") and not shared:
        return
    try:
        info = (parent / path.name).lstat()
    except FileNotFoundError:
        if shared:
            raise ValueError(f"{path}: unsafe creation in shared {parent}") from None
        return
    if info.st_uid != 0 or stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
        raise ValueError(f"{path}: privileged destination is not root-controlled")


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


def ensure(module, item, row):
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
        row["changed"] = True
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


def converge(module, item, result, changes, *, preview=False):
    """Return the item result and independent content and metadata diffs."""
    path = item["path"]
    old = None if preview else previous(path)
    new = item["content"].encode("utf-8")
    if old is None and module.show_diff and not new:
        changes.append(
            {
                "before": {"path": path, "state": "absent"},
                "after": {"path": path, "state": "file", "mode": item["mode"]},
            }
        )
    if old != new:
        if not module.check_mode:
            if old is not None and item["backup"]:
                result["backup_file"] = module.backup_local(path)
                result["changed"] = True
            replace(module, path, new)
        result["changed"] = True
        if module.show_diff and (old or new):
            changes.append(
                {
                    "before_header": path,
                    "after_header": path,
                    "before": (old or b"").decode("utf-8", "replace"),
                    "after": item["content"],
                }
            )
    if old is not None or not module.check_mode:
        diff = {"before": {"path": path}, "after": {"path": path}}
        if attributes(module, item, path, diff):
            result["changed"] = True
            if module.show_diff:
                changes.append(diff)


def process_items(module, items, operation, progress, preview=False):
    """Collect per-path results before moving on to the next destination."""
    for item in items:
        if not item["user_scope"]:
            trusted_destination(item)
        row = {"path": item["path"], "changed": False}
        progress["rows"].append(row)
        if operation == "directories":
            row["changed"] = ensure(module, item, row)
        else:
            converge(module, item, row, progress["diff"], preview=preview)


def worker(module, user, operation, stream):
    """Only nonsecret manifests enter this process. Drop root permanently before home access."""
    progress = {"rows": [], "diff": [], "error": ""}
    output = io.StringIO()
    try:
        # File helpers may call fail_json. Keep their Ansible protocol out of the parent stream.
        with contextlib.redirect_stdout(output):
            items = user["items"]
            if user["preview"]:
                if (
                    not module.check_mode
                    or operation != "files"
                    or any(not i["user_scope"] for i in items)
                ):
                    raise ValueError(
                        "Missing-account previews accept only private files in check mode"
                    )
                process_items(module, items, operation, progress, preview=True)
            else:
                account = Account.resolve(user["name"])
                process_items(
                    module,
                    (i for i in items if not i["user_scope"]),
                    operation,
                    progress,
                )
                get_module_encoder("legacy", Direction.MODULE_TO_CONTROLLER)
                account.assume()
                process_items(
                    module, (i for i in items if i["user_scope"]), operation, progress
                )
    except (OSError, KeyError, ValueError) as error:
        progress["error"] = str(error)
    except SystemExit:
        progress["error"] = json.loads(output.getvalue())["msg"]
    json.dump(progress, stream, ensure_ascii=True)


def run_worker(module, user, operation):
    """A private pipe carries JSON only; never unpickle data from a service UID as root."""
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(reader)
        try:
            with os.fdopen(writer, "w", encoding="utf-8") as stream:
                worker(module, user, operation, stream)
        finally:
            os._exit(0)
    os.close(writer)
    try:
        with os.fdopen(reader, encoding="utf-8") as stream:
            return json.load(stream)
    finally:
        os.waitpid(pid, 0)


def record(batch, user, progress):
    """Derive handler effects only from this user's manifest and reported changed paths."""
    rows = progress["rows"]
    changed = {row["path"] for row in rows if row["changed"]}
    items = (
        [] if user["preview"] else [i for i in user["items"] if i["path"] in changed]
    )
    batch.record(
        user["name"],
        rows,
        "path",
        effects=sorted({e for i in items for e in i["effects"]}),
        pending=sorted({i["pending"] for i in items if i["pending"]}),
    )
    batch.diffs.extend(progress["diff"])


def main():
    """Only non-sensitive files may be passed to this diff-capable module."""
    options = dict(
        item_spec(),
        content={"type": "str"},
        create_only={"type": "bool", "default": False},
        backup={"type": "bool", "default": False},
        validate={"type": "bool", "default": False},
        effects={"type": "list", "elements": "str", "default": []},
        pending={"type": "str", "default": ""},
    )
    module = PathModule(
        argument_spec={
            "operation": {"choices": ["directories", "files"], "required": True},
            "users": users_spec(
                {
                    "preview": {"type": "bool", "default": False},
                    "items": {
                        "type": "list",
                        "elements": "dict",
                        "required": True,
                        "options": options,
                    },
                }
            ),
        },
        supports_check_mode=True,
    )
    batch = HostBatch()
    users = module.params["users"]
    name = ""
    try:
        for user in users:
            name = user["name"]
            for item in user["items"]:
                if module.params["operation"] == "files" and item["content"] is None:
                    raise ValueError(f"{item['path']}: missing file content")
                if item["validate"]:
                    validate(module, Account.resolve(name), item, batch)
        for user in users:
            name = user["name"]
            progress = run_worker(module, user, module.params["operation"])
            record(batch, user, progress)
            if progress["error"]:
                batch.fail(module, name, progress["error"])
    except (OSError, KeyError, ValueError) as error:
        batch.fail(module, name, str(error))
    module.exit_json(**batch.result())


if __name__ == "__main__":
    main()
