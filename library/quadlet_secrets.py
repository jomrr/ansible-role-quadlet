#!/usr/bin/python
"""Converge only explicitly managed rootless Podman secrets, using stdin for values."""

from ansible.module_utils.basic import AnsibleModule


def inventory(module, names):
    """List metadata once; fetch contents only for the existing managed names, in one query."""
    rc, listing, _ = module.run_command(
        ["podman", "secret", "ls", "--format", "{{.Name}}"]
    )
    if rc:
        module.fail_json(msg="Cannot list rootless Podman secrets")
    existing = sorted(names.intersection(listing.splitlines()))
    if not existing:
        return {}
    rc, output, _ = module.run_command(
        [
            "podman",
            "secret",
            "inspect",
            "--showsecret",
            "--format",
            '{{printf "%x %x" .Spec.Name .SecretData}}',
            "--",
            *existing,
        ],
        expand_user_and_vars=False,
    )
    if rc:
        module.fail_json(msg="Cannot inspect managed Podman secrets")
    try:
        # Formatting before JSON encoding preserves binary value_file bytes as well as text.
        current = {}
        for line in output.splitlines():
            name, value = line.split(" ", 1)
            current[bytes.fromhex(name).decode("utf-8")] = bytes.fromhex(value)
    except ValueError:
        module.fail_json(msg="Unexpected Podman secret inspection result")
    if set(current) != set(existing):
        module.fail_json(msg="Incomplete Podman secret inspection result")
    return current


def main():
    """Never include Podman's raw inspection output, stdin or a source file in results."""
    module = AnsibleModule(
        argument_spec={
            "secrets": {
                "type": "list",
                "elements": "dict",
                "required": True,
                "options": {
                    "name": {"type": "str", "required": True},
                    "value": {"type": "str", "no_log": True},
                    "value_file": {"type": "path"},
                },
                "mutually_exclusive": [("value", "value_file")],
                "required_one_of": [("value", "value_file")],
            }
        },
        supports_check_mode=True,
        no_log=True,
    )
    desired = module.params["secrets"]
    current = inventory(module, {item["name"] for item in desired}) if desired else {}
    results, changed = [], []
    for item in desired:
        name = item["name"]
        if item["value_file"] is not None:
            try:
                with open(item["value_file"], "rb") as stream:
                    data = stream.read()
            except OSError:
                module.fail_json(
                    msg=f"Cannot read value_file for secret {name}",
                    changed=bool(changed),
                    names=changed,
                )
        else:
            data = item["value"].encode("utf-8")
        different = current.get(name) != data
        if different:
            if not module.check_mode:
                rc, _, _ = module.run_command(
                    ["podman", "secret", "create", "--replace", "--", name, "-"],
                    data=data,
                    binary_data=True,
                    expand_user_and_vars=False,
                )
                if rc:
                    module.fail_json(
                        msg=f"Cannot set Podman secret {name}",
                        changed=bool(changed),
                        names=changed,
                    )
            current[name] = data
            changed.append(name)
        results.append({"name": name, "changed": different})
    module.exit_json(changed=bool(changed), names=changed, results=results)


if __name__ == "__main__":
    main()
