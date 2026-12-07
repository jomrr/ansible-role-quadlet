#!/usr/bin/python
"""Converge only explicitly managed rootless Podman secrets, using stdin for values."""

from typing import NoReturn

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.quadlet_host import Account, HostBatch, users_spec


class SecretModule(AnsibleModule):
    """Do not echo arguments even when Ansible rejects them before processing starts."""

    def fail_json(self, msg, **kwargs) -> NoReturn:
        """Only batch failures carry a safe, user-specific message and progress."""
        if "users" not in kwargs:
            msg = "Each named secret requires exactly one of value or value_file"
        super().fail_json(msg, **(kwargs | {"invocation": {}, "exception": None}))


def inventory(account: Account, names):
    """Fetch only managed secrets; never include command output in errors."""
    if not names:
        return {}
    listing = account.run(["podman", "secret", "ls", "--format", "{{.Name}}"])
    if listing.returncode:
        raise ValueError("Cannot list rootless Podman secrets")
    existing = sorted(names.intersection(listing.stdout.decode().splitlines()))
    if not existing:
        return {}
    inspection = account.run(
        [
            "podman",
            "secret",
            "inspect",
            "--showsecret",
            "--format",
            '{{printf "%x %x" .Spec.Name .SecretData}}',
            "--",
            *existing,
        ]
    )
    if inspection.returncode:
        raise ValueError("Cannot inspect managed Podman secrets")
    current = {}
    try:
        for line in inspection.stdout.decode("ascii").splitlines():
            name, value = line.split(" ", 1)
            current[bytes.fromhex(name).decode()] = bytes.fromhex(value)
    except ValueError:
        raise ValueError("Unexpected Podman secret inspection result") from None
    if set(current) != set(existing):
        raise ValueError("Incomplete Podman secret inspection result")
    return current


def apply(account, secrets, rows, check):
    """Only the account's child processes may open value_file or access its Podman store."""
    current = inventory(account, {item["name"] for item in secrets})
    for item in secrets:
        name = item["name"]
        if item["value_file"] is not None:
            source = account.run(["/usr/bin/cat", "--", item["value_file"]])
            if source.returncode:
                raise ValueError(f"Cannot read value_file for secret {name}")
            data = source.stdout
        else:
            try:
                data = item["value"].encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError(f"Invalid UTF-8 value for secret {name}") from None
        different = current.get(name) != data
        if different and not check:
            process = account.run(
                ["podman", "secret", "create", "--replace", "--", name, "-"], data=data
            )
            if process.returncode:
                raise ValueError(f"Cannot set Podman secret {name}")
        current[name] = data
        rows.append({"name": name, "changed": different})


def main():
    """Publish only secret identifiers, including when a later user fails."""
    secrets = {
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
    module = SecretModule(
        argument_spec={"users": users_spec({"secrets": secrets})},
        supports_check_mode=True,
        no_log=True,
    )
    HostBatch().run_users(
        module,
        lambda account, user, rows: apply(
            account, user["secrets"], rows, module.check_mode
        ),
    )


if __name__ == "__main__":
    main()
