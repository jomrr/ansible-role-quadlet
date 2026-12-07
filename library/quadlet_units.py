#!/usr/bin/python
"""Converge ordered systemd user unit states or reset their start limits."""

from ansible.module_utils.basic import AnsibleModule


def systemctl(module, *args):
    """Keep unit names literal even if they contain dollar signs or option prefixes."""
    return module.run_command(
        ["systemctl", "--user", *args],
        environ_update={"LC_ALL": "C"},
        expand_user_and_vars=False,
    )


def apply(module, unit):
    """Observe each unit after its predecessors: starting a pod may start its containers."""
    name = unit["name"]
    rc, output, err = systemctl(
        module, "show", "--property=LoadState,ActiveState", "--", name
    )
    status = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if rc or status.get("LoadState") in (None, "not-found"):
        raise ValueError(f"{name}: {err.strip() or 'unit not loaded'}")
    actions = []
    if unit["enabled"] is not None:
        # show caches UnitFileState until a reload; is-enabled reads the current links.
        rc, output, err = systemctl(module, "is-enabled", "--", name)
        if rc not in (0, 1):
            raise ValueError(f"{name}: is-enabled: {err.strip()}")
        enabled = rc == 0 and output.strip() not in ("enabled-runtime", "indirect", "alias")
        if enabled != unit["enabled"]:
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
    if not module.check_mode:
        for action in actions:
            # Unit files were already reloaded by the per-user handler.
            options = ["--no-reload"] if action in ("enable", "disable") else []
            rc, _, err = systemctl(module, *options, action, "--", name)
            if rc:
                raise ValueError(f"{name}: {action}: {err.strip()}")
    return {"name": name, "changed": bool(actions), "actions": actions}


def main():
    """One module invocation, including all reset targets before any restart."""
    module = AnsibleModule(
        argument_spec={
            "operation": {
                "type": "str",
                "choices": ["manage", "reset", "restart"],
                "default": "manage",
            },
            "names": {"type": "list", "elements": "str", "default": []},
            "units": {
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
            },
        },
        supports_check_mode=True,
    )
    operation, names = module.params["operation"], module.params["names"]
    results = []
    if operation == "reset":
        if names and not module.check_mode:
            rc, _, err = systemctl(module, "reset-failed", "--", *names)
            errors = [line for line in err.splitlines() if line.strip()]
            if rc and (not errors or any("not loaded" not in line for line in errors)):
                module.fail_json(msg=f"reset-failed: {err.strip()}")
            results = [
                {"name": name, "changed": not any(name in line for line in errors)}
                for name in names
            ]
        else:
            results = [{"name": name, "changed": False} for name in names]
    else:
        units = module.params["units"]
        if operation == "restart":
            units = [
                {"name": name, "state": "restarted", "enabled": None} for name in names
            ]
        try:
            for unit in units:
                results.append(apply(module, unit))
        except ValueError as error:
            module.fail_json(
                msg=str(error),
                results=results,
                changed=any(row["changed"] for row in results),
            )
    module.exit_json(changed=any(row["changed"] for row in results), results=results)


if __name__ == "__main__":
    main()
