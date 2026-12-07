"""Controller-side selection of a user's Quadlet resources."""

import re
from collections import Counter
from itertools import chain
from os.path import basename, dirname, join

from ansible.module_utils.parsing.convert_bool import boolean


def quadlet_jobs(user):
    """Project jobs without their parent's secrets or environment."""
    return [
        dict(
            job,
            unit=f"{c['name']}-{job['name']}",
            target=c.get("container_name", c["name"]),
        )
        for c in user.get("containers", [])
        for job in c.get("jobs", [])
    ]


def job_errors(user):
    """Check uniqueness against all unit names in the same user manager."""
    jobs = quadlet_jobs(user)
    counts = Counter(job["unit"] for job in jobs)
    other = {"podman-auto-update", "podman-image-prune"}
    other.update(c["name"] for c in user.get("containers", []))
    other.update(b["name"] + "-build" for b in user.get("builds", []))
    other.update(
        p.get("service_name", p["name"] + "-pod") for p in user.get("pods", [])
    )
    for job in jobs:
        unit = job["unit"]
        if (
            not re.fullmatch(r"[A-Za-z0-9:_.-]+", job["name"])
            or not re.fullmatch(r"[A-Za-z0-9:_.-]{1,247}", unit)
            or counts[unit] != 1
            or unit in other
        ):
            yield f"jobs[{unit}].name is invalid or collides with another unit"
        args = job["command"]
        if (
            not isinstance(args, list)
            or not args
            or not args[0]
            or any(not isinstance(arg, str) or "\0" in arg for arg in args)
        ):
            yield f"jobs[{unit}].command must be a non-empty argument list without NUL"
        if re.search(r"[\r\n\x00]", job.get("on_calendar", "daily")):
            yield f"jobs[{unit}].on_calendar must be a single line"


def resource_errors(kind, items, reserved, service_keys):
    """Pod and container names become filenames; options must not shadow generated keys."""
    for item in items:
        name = item["name"]
        who = f"{kind}s[{name}]"
        if name in ("", ".", "..") or basename(name) != name:
            yield f"{who}.name must be a filename"
        if not boolean(item.get("enabled", True)) and "WantedBy" in item.get(
            "install_options", {}
        ):
            yield f"{who}.install_options.WantedBy requires enabled"
        for field, keys in (
            (kind + "_options", reserved),
            ("service_options", service_keys),
        ):
            for key in item.get(field, {}):
                if key in keys:
                    yield f"{who}.{field}.{key} is managed directly by the role"


def container_errors(containers, policy):
    """Image, pod and environment constraints specific to containers."""
    for item in containers:
        who = f"containers[{item['name']}]"
        if "start_with_pod" in item and "pod" not in item:
            yield f"{who}.start_with_pod requires pod"
        if item.get("auto_update", policy) == "registry" and not re.match(
            r"^(localhost|[^/]+[.:][^/]+)/", item["image"]
        ):
            yield f"{who}.image must be fully qualified for registry auto-update"
        for key, value in item.get("environment", {}).items():
            if re.search(r"[\r\n\x00]", str(value)):
                yield f"{who}.environment.{key} contains a newline or NUL"


def build_errors(builds):
    """Build names double as image tags, and Containerfile paths must be absolute."""
    for build in builds:
        if not re.fullmatch(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*", build["name"]):
            yield f"builds[{build['name']}].name is not a lowercase image name"
        if not re.fullmatch(r"/[^\r\n\x00]+", build["containerfile"]):
            yield f"builds[{build['name']}].containerfile must be an absolute single-line path"


def quadlet_secret_inputs(user):
    """Pass only Podman inputs, not Quadlet mount targets or other container data."""
    return [
        {key: secret[key] for key in ("name", "value", "value_file") if key in secret}
        for container in user.get("containers", [])
        for secret in container["secrets"]
    ]


def secret_errors(user):
    """Do not put secret contents into validation errors."""
    for container in user.get("containers", []):
        env = container.get("environment", {})
        values = {str(value) for value in env.values()}
        for secret in container["secrets"]:
            if (secret.get("type") == "env" and secret.get("env_target") in env) or (
                "value" in secret and secret["value"] in values
            ):
                field = f"containers[{container['name']}].secrets[{secret['name']}]"
                yield f"{field} overlaps environment"


def quadlet_directories(user, uid, home, base, conf):
    """Creation-only data directories must retain externally managed metadata."""
    name = user["name"]
    quadlets = "/etc/containers/systemd/users"
    result = []

    def directory(path, owner, group, mode, **flags):
        result.append(
            {"path": path, "owner": owner, "group": group, "mode": mode, **flags}
        )

    directory(quadlets, "root", "root", "0755")
    directory(join(quadlets, str(uid)), "root", "root", "0755")
    for build in user.get("builds", []):
        if "content" in build:
            directory(dirname(build["containerfile"]), "root", "root", "0755")
    for container in user.get("containers", []):
        root = join(base, container["name"])
        directory(join(root, "data"), name, name, "0750", create_only=True)
        directory(root, "root", name, "0750")
        directory(dirname(container["environment_file"]), "root", name, "0750")
    if conf:
        directory(
            join(home, ".config/containers/containers.conf.d"),
            None,
            None,
            "0700",
            user_scope=True,
        )
    directory(join(home, ".config/systemd/user"), None, None, "0755", user_scope=True)
    return result


def quadlet_units(user, auto_timer, prune_timer, pending):
    """Pods precede containers; pending previews cannot be queried in the manager."""
    result = []
    for kind in ("pods", "containers"):
        for item in user.get(kind, []):
            state = item.get("state", "started")
            name = item["name"]
            unit = (
                item.get("service_name", name + "-pod") if kind == "pods" else name
            ) + ".service"
            if state != "created" and unit not in pending:
                result.append({"name": unit, "state": state})
    timers = [
        (b["name"] + "-build.timer", True)
        for b in user.get("builds", [])
        if "@build" not in pending
    ]
    timers.append(("podman-auto-update.timer", boolean(auto_timer)))
    if "@prune" not in pending:
        timers.append(("podman-image-prune.timer", boolean(prune_timer)))
    timers.extend(
        (job["unit"] + ".timer", boolean(job.get("enabled", True)))
        for job in quadlet_jobs(user)
    )
    for unit, enabled in timers:
        if unit not in pending:
            result.append(
                {
                    "name": unit,
                    "enabled": enabled,
                    "state": "started" if enabled else "stopped",
                }
            )
    return result


def quadlet_restart_units(user):
    """Snapshot only names for handlers, not the container inputs and their secrets."""
    pods = [p for p in user.get("pods", []) if p.get("state", "started") == "started"]
    pod_names = {p["name"] for p in pods}
    services = [p.get("service_name", p["name"] + "-pod") + ".service" for p in pods]
    reset, restart = list(services), list(services)
    for container in user.get("containers", []):
        with_pod = (
            boolean(container.get("start_with_pod", True))
            and re.sub(r"\.pod$", "", container.get("pod", "")) in pod_names
        )
        started = container.get("state", "started") == "started"
        unit = container["name"] + ".service"
        if started or with_pod:
            reset.append(unit)
        if started and not with_pod:
            restart.append(unit)
    return {"reset": reset, "restart": restart}


def quadlet_account_specs(users):
    """Only account metadata may enter a visible bootstrap loop result."""
    return [
        {k: u[k] for k in ("name", "uid", "home", "shell") if k in u} for u in users
    ]


def quadlet_existing_accounts(results):
    """A simulated new account has no real UID, even if its requested UID is explicit."""
    return {
        r["__quadlet_account"]["name"]: {"uid": r["uid"], "home": r["home"]}
        for r in results
        if "uid" in r
    }


def quadlet_calendars(users):
    """One native parser call, with owner and job names available for diagnostics."""
    return [
        {"label": f"{u['name']}/{j['unit']}", "on_calendar": j["on_calendar"]}
        for u in users
        for j in quadlet_jobs(u)
        if "on_calendar" in j
    ]


def quadlet_directory_batches(users, accounts, base, conf):
    """Only real accounts have directories to manage."""
    return [
        {
            "name": u["name"],
            "items": quadlet_directories(
                u,
                accounts[u["name"]]["uid"],
                accounts[u["name"]]["home"],
                base,
                u.get("containers_conf", conf),
            ),
        }
        for u in users
        if u["name"] in accounts
    ]


def quadlet_secret_batches(users, accounts):
    """A missing check-mode account has no Podman store."""
    return [
        {"name": u["name"], "secrets": quadlet_secret_inputs(u)}
        for u in users
        if u["name"] in accounts
    ]


def quadlet_unit_batches(users, accounts, auto_timer, prune_timer, files):
    """Pending units and timer groups belong only to the manager that owns them."""
    return [
        {
            "name": u["name"],
            "units": quadlet_units(
                u, auto_timer, prune_timer, files.get(u["name"], {}).get("pending", [])
            ),
        }
        for u in users
        if u["name"] in accounts
    ]


def quadlet_handler_batches(users, operation, files, secrets, check):
    """Never select another user's manager on the strength of a host-level change."""
    result = []
    for user in users:
        name = user["name"]
        data = files.get(name, {})
        effects = data.get("effects", [])
        if operation == "reload":
            if "reload user manager" in effects:
                result.append({"name": name})
        elif "restart user services" in effects or name in secrets:
            names = quadlet_restart_units(user)[operation]
            if check:
                names = [unit for unit in names if unit not in data["pending"]]
            if names:
                result.append({"name": name, "names": names})
    return result


class FilterModule:
    """Ansible controller filters."""

    @staticmethod
    def validate_user(user, policy, container_keys, pod_keys, service_keys):
        """Return the first actionable relationship error, without iterating on the target."""
        containers = user.get("containers", [])
        return next(
            chain(
                job_errors(user),
                build_errors(user.get("builds", [])),
                resource_errors("pod", user.get("pods", []), pod_keys, service_keys),
                resource_errors("container", containers, container_keys, service_keys),
                container_errors(containers, policy),
                secret_errors(user),
            ),
            "",
        )

    @classmethod
    def validate(cls, users, policy, container_keys, pod_keys, service_keys):
        """Report which user owns the first invalid resource."""
        for user in users:
            if error := cls.validate_user(
                user, policy, container_keys, pod_keys, service_keys
            ):
                return f"{user['name']}: {error}"
        return ""

    def filters(self):
        """Register the role-local Ansible filters."""
        return {
            "quadlet_error": self.validate,
            **{
                f.__name__: f
                for f in (
                    quadlet_jobs,
                    quadlet_calendars,
                    quadlet_account_specs,
                    quadlet_existing_accounts,
                    quadlet_directory_batches,
                    quadlet_secret_batches,
                    quadlet_unit_batches,
                    quadlet_handler_batches,
                )
            },
        }
