#!/usr/bin/python
"""Converge ordered systemd user unit states or reset their start limits."""

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.quadlet_host import Account, HostBatch, users_spec


def systemctl(account: Account, *args):
    """Keep unit names literal even if they contain dollar signs or option prefixes."""
    process = account.run(["systemctl", "--user", *args])
    return (
        process.returncode,
        process.stdout.decode(errors="replace"),
        process.stderr.decode(errors="replace"),
    )


def enabled_on_disk(account, name):
    """is-enabled observes the links that show caches until the next reload."""
    rc, output, err = systemctl(account, "is-enabled", "--", name)
    if rc not in (0, 1):
        raise ValueError(f"{name}: is-enabled: {err.strip()}")
    return rc == 0 and output.strip() not in ("enabled-runtime", "indirect", "alias")


def apply(account, unit, check, rows):
    """Observe each unit after its predecessors: starting a pod may start its containers."""
    name = unit["name"]
    rc, output, err = systemctl(
        account, "show", "--property=LoadState,ActiveState", "--", name
    )
    status = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if rc or status.get("LoadState") in (None, "not-found"):
        raise ValueError(f"{name}: {err.strip() or 'unit not loaded'}")
    actions = []
    if (
        unit["enabled"] is not None
        and enabled_on_disk(account, name) != unit["enabled"]
    ):
        actions.append("enable" if unit["enabled"] else "disable")
    active = status["ActiveState"]
    running = active in ("active", "activating")
    state = unit["state"]
    if state == "started" and not running:
        actions.append("start")
    elif state == "stopped" and (running or active == "deactivating"):
        actions.append("stop")
    elif state in ("restarted", "reloaded"):
        actions.append(
            ("restart" if state == "restarted" else "reload") if running else "start"
        )
    row = {"name": name, "changed": False, "actions": []}
    rows.append(row)
    for action in actions:
        if not check:
            rc, _, err = systemctl(
                account,
                *(["--no-reload"] if action in ("enable", "disable") else []),
                action, "--", name,
            )
            if rc:
                raise ValueError(f"{name}: {action}: {err.strip()}")
        row["actions"].append(action)
        row["changed"] = True


def operate(account, operation, user, rows, check):
    """Each handler invocation performs one phase for all selected managers."""
    names = user["names"]
    if operation == "reload":
        if not check:
            rc, _, err = systemctl(account, "daemon-reload")
            if rc:
                raise ValueError(f"daemon-reload: {err.strip()}")
        rows.append({"name": "daemon-reload", "changed": True})
    elif operation == "reset":
        if names and not check:
            rc, _, err = systemctl(account, "reset-failed", "--", *names)
            errors = err.splitlines()
            rejected = {name for name in names if any(f" {name}:" in line for line in errors)}
            if rc and (
                not rejected
                or any(not any(f" {name}:" in line for name in rejected) for line in errors)
            ):
                raise ValueError(f"reset-failed: {err.strip()}")
            rows.extend({"name": name, "changed": True} for name in names if name not in rejected)
            if rc and any("not loaded" not in line for line in errors):
                raise ValueError(f"reset-failed: {err.strip()}")
    else:
        units = (
            user["units"]
            if operation == "manage"
            else [
                {"name": name, "state": "restarted", "enabled": None} for name in names
            ]
        )
        for unit in units:
            apply(account, unit, check, rows)


def main():
    """One module invocation, including all reset targets before any restart."""
    units = {
        "type": "list",
        "elements": "dict",
        "default": [],
        "options": {
            "name": {"type": "str", "required": True},
            "enabled": {"type": "bool"},
            "state": {
                "type": "str",
                "required": True,
                "choices": ["started", "stopped", "reloaded", "restarted"],
            },
        },
    }
    module = AnsibleModule(
        argument_spec={
            "operation": {
                "choices": ["manage", "reload", "reset", "restart"],
                "default": "manage",
            },
            "users": users_spec(
                {
                    "names": {"type": "list", "elements": "str", "default": []},
                    "units": units,
                }
            ),
        },
        supports_check_mode=True,
    )
    HostBatch().run_users(
        module,
        lambda account, user, rows: operate(
            account, module.params["operation"], user, rows, module.check_mode
        ),
    )


if __name__ == "__main__":
    main()
