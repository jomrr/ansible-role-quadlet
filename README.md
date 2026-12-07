# Ansible Role: quadlet

![GitHub](https://img.shields.io/github/license/jomrr/ansible-role-quadlet)
![GitHub last commit](https://img.shields.io/github/last-commit/jomrr/ansible-role-quadlet)
![GitHub issues](https://img.shields.io/github/issues-raw/jomrr/ansible-role-quadlet)
[![dev](https://img.shields.io/github/actions/workflow/status/jomrr/ansible-role-quadlet/dev.yml?branch=dev&label=dev)](https://github.com/jomrr/ansible-role-quadlet/actions/workflows/dev.yml?query=branch%3Adev)
[![main](https://img.shields.io/github/actions/workflow/status/jomrr/ansible-role-quadlet/main.yml?branch=main&label=main)](https://github.com/jomrr/ansible-role-quadlet/actions/workflows/main.yml?query=branch%3Amain)

Ansible role for deploying rootless Podman Quadlet application services.

## Purpose

This role deploys small application services as rootless Podman Quadlets.
Each service runs under a dedicated Unix service user, while the generated
Quadlet files are owned by root below `/etc/containers/systemd/users/<UID>/`.

The role separates non-secret application configuration from secrets:
EnvironmentFiles contain only non-secret values, while sensitive values are
referenced through rootless `podman secret` entries in the service user's
Podman context.

## Scope

### Managed

- Podman and fuse-overlayfs package installation, plus shadow-utils and
  systemd-pam on Fedora
- Dedicated Unix service users and matching primary groups
- Subordinate UID/GID allocation for newly created service users through system
  shadow-utils defaults
- Root-owned user Quadlet directories below
  `/etc/containers/systemd/users/<UID>/`
- Root-owned Quadlet `.pod` files for rootless Podman pods
- Root-owned Quadlet `.container` files for rootless user services
- Root-owned Quadlet `.build` files with configurable user rebuild timers
- Optional inline Containerfile content and its parent directory
- Non-secret EnvironmentFiles at the explicitly configured `environment_file`
  paths
- Default application data directories below `quadlet_base_dir/<container>/data`
- Rootless Podman secrets from a supplied `value` or `value_file`
- Systemd linger for every managed service user
- Generated user service installation and runtime state
- Configured rootless Podman auto-update timer state for every managed service
  user
- Optional daily cleanup of dangling Podman images for every managed service
  user, enabled by default
- Per-container maintenance jobs scheduled by systemd user timers

### Not Managed

- Rootful or system-wide Quadlets below `/etc/containers/systemd/`
- Secrets stored in Quadlet files, EnvironmentFiles, defaults, or templates
- Provisioning additional build-context files or publishing built images
- Firewall policy
- Reverse proxy or TLS certificate lifecycle
- Application-specific database provisioning
- `login.defs`, `/etc/subuid`, or `/etc/subgid` range management
- Retrofitting subordinate UID/GID mappings for pre-existing service users
- Purging unmanaged Quadlet files or Podman secrets

## Requirements

- Target hosts need Podman with Quadlet support and systemd user services.
- Target hosts need a shadow-utils `useradd` implementation supporting
  `--add-subids-for-system`.
- Rootless Podman secret creation requires a working rootless Podman context for
  each service user.
- Image builds with timers require Podman 5.4 or newer, which honors
  `RemainAfterExit=no` in build Quadlets.
- Without `builds[].content`, Containerfiles must already exist on the target
  host and be readable by the service user.
- Additional build-context files referenced by the Containerfile must be
  provisioned separately and be readable by the service user.

## Dependencies

```yaml
collections:
  - name: community.general
```

## Role Variables

### `quadlet_containers_conf`

Type: `dict`. Required: `false`.

Podman containers.conf options grouped by TOML section for managed service
users. An empty mapping leaves the drop-in untouched.

Default:

```yaml
quadlet_containers_conf: {}
```

### `quadlet_backup`

Type: `bool`. Required: `false`.

Back up the containers.conf drop-in and scheduled job units when replacing them.

Default:

```yaml
quadlet_backup: true
```

### `quadlet_base_dir`

Type: `path`. Required: `false`.

Base directory for default container data paths.

Default:

```yaml
quadlet_base_dir: /srv/containers
```

### `quadlet_autoupdate`

Type: `str`. Required: `false`.

Default Podman auto-update policy. `disabled` excludes containers from
auto-update unless overridden.

Default:

```yaml
quadlet_autoupdate: registry
```

### `quadlet_autoupdate_timer`

Type: `bool`. Required: `false`.

Whether the Podman auto-update timer is enabled for service users.

Default:

```yaml
quadlet_autoupdate_timer: true
```

### `quadlet_prune_timer`

Type: `bool`. Required: `false`.

Whether the user timer that removes dangling images is enabled and running.

Default:

```yaml
quadlet_prune_timer: true
```

### `quadlet_users`

Type: `list`. Required: `false`.

Service users and rootless Podman Quadlets managed by this role.

Default:

```yaml
quadlet_users: []
```

## Managed Files

- `<service-user-home>/.config/containers/containers.conf.d/90-quadlet.conf`
  Optional user-owned Podman configuration drop-in (mode `0600`).
- `/etc/containers/systemd/users/<UID>/<container>.container` root-owned
  rootless user Quadlet
- `/etc/containers/systemd/users/<UID>/<pod>.pod` root-owned rootless pod
  Quadlet
- `/etc/containers/systemd/users/<UID>/<build>.build` root-owned rootless image
  build Quadlet
- `<service-user-home>/.config/systemd/user/<build>-build.timer` user-owned
  image rebuild timer, weekly by default
- `<containerfile>` root-owned Containerfile, group service-user and mode
  `0640`, when build `content` is supplied
- `<service-user-home>/.config/systemd/user/podman-image-prune.service`
  user-owned service for removing dangling Podman images
- `<service-user-home>/.config/systemd/user/podman-image-prune.timer` user-owned
  daily image cleanup timer
- `<environment_file>` explicitly configured non-secret EnvironmentFile
- `/srv/containers/<container>/data` default application data directory

## Check Mode

Each host prepares its service accounts in one call. It reports changed
steps by user: group, account creation, account attributes, home creation,
linger and the user manager. Changing the home setting does not move the
previous home's contents or replace an existing home.
Check mode predicts changes without writing files, changing accounts or
secrets, enabling linger or starting units. Use `--diff` to see each
changed non-secret file.

When a service user does not exist, check mode predicts its creation and
previews scheduled job unit files with `--diff`, without starting a user
manager.
Other user-dependent tasks are skipped: only UIDs read from the host are
used, even when `uid` is explicitly configured.
Existing service users continue through
the user-dependent tasks in check mode, including in mixed user lists.
Units whose Quadlets would change cannot be loaded from a preview. Changed
build timers and prune units defer their timer groups; a changed job timer
defers only that timer.

## Service Behavior

Generated container services are user services named `<name>.service` from
`<name>.container`. Generated pod services default to `<name>-pod.service`
from `<name>.pod`, unless the pod sets `service_name`. Build Quadlets generate
`<name>-build.service`. On each host the role prepares all accounts and
directories, then validates every candidate containers.conf before installing
any files. After updating the rootless secret stores it reloads only the
affected managers (at most once each), resets start limits, restarts
services, then applies the requested unit states. Private files are written
under the owning account's UID; root-owned destinations require trusted parents.
On failure, the host stops. Each batch records changes already made by
service user; the secret batch records names, never contents.
It applies pod states before container states. Resources requested as
`created` are written without starting or stopping their services.
Timer enablement does not trigger additional manager reloads. Use
`systemctl --user is-enabled <timer>` for the installed state and
`is-active` for the running state; `show -p UnitFileState` can be cached.
Changed Quadlets, managed Containerfiles, EnvironmentFiles, and managed secrets
restart services
whose requested state is `started` for the affected service user.

Before restarting, the role resets the affected units' failed state and
start-limit counters, including containers started by a restarted pod.
Containers with `start_with_pod: true` (the default) are not restarted
separately when their managed pod is restarted. Standalone containers,
containers with `start_with_pod: false`, and containers whose pod is not
restarted retain their own requested service state.

The `enabled` value controls `WantedBy=` in the generated `[Install]`
section. The role does not call `systemctl enable` for generated units.
Enabled items use `default.target` unless `install_options.WantedBy` supplies
another target. Disabled items cannot set `install_options.WantedBy`.

## Security Notes

- Rootless Podman reduces runtime privileges by running application containers
  in a non-root user namespace owned by the dedicated service user.
- Service users are created with `useradd --system --add-subids-for-system`, so
  subordinate UID/GID mappings are allocated by the target system's shadow-utils
  defaults.
- Quadlet files are written below `/etc/containers/systemd/users/<UID>/` with
  owner `root`, group `root`, and mode `0644`, so the service user cannot modify
  the unit definition.
- The role does not use `/etc/containers/systemd/` for managed containers; that
  path is reserved for rootful or system-wide Quadlets.
- EnvironmentFiles are only for non-secret application configuration and are
  written owner `root`, group service-user, mode `0640`.
- Secret values are never rendered into Quadlet files or EnvironmentFiles by the
  role.
- Podman secrets with `type: mount` expose a secret as a file below
  `/run/secrets/` and are preferred over environment-variable secrets.
- Mounted Podman secrets reduce accidental leak surfaces compared with ENV
  secrets, but they do not protect against a full compromise of the container
  process.
- Podman secrets with `type: env` are supported only as an explicit fallback for
  applications that cannot consume file-based secrets.
- Podman secrets are updated only when their supplied `value` or `value_file`
  content differs.
- The secret-writing task uses `no_log`. Its module result records changed names
  by service user for the handlers. The normal play output shows the task
  status, not its arguments or result; there is no separate report. Keep
  secret-bearing inputs in inventory or play variables, not literal role
  parameters: Ansible can display parameters of the calling play before the role
  runs.
- Docker Compose-specific escaping rules for `$` are not applied to
  EnvironmentFiles or Quadlet templates.

## Operational Notes

- Declare scheduled commands under `quadlet_users[].containers[].jobs` (default:
  `[]`). For EuroOffice, use `command: [/usr/sbin/logrotate,
  /etc/euro-office/documentserver/logrotate/ds.conf]` with `name: logrotate`.
  Pass the executable and each argument separately; no shell expands them. Do
  not put secrets in arguments.
- Each job creates `<container>-<job>.service` and `.timer` under the service
  user's `~/.config/systemd/user/`. Names use the Quadlet name; the command
  targets `container_name` if set. A stopped or missing container is skipped,
  not started. The persistent timer defaults to `on_calendar: daily` with up to
  60 seconds of jitter. Override the schedule with any single systemd calendar
  expression. Set `enabled: false` to stop and disable the timer while retaining
  its units. Omitting jobs does not purge previously installed units.
- Set `quadlet_containers_conf` for all managed users, or
  `quadlet_users[].containers_conf` to replace that mapping for one user. Use
  section names and native YAML option values. Omitted settings default to no
  management; an empty mapping leaves even a previous drop-in untouched. To undo
  an override, set the desired value or remove the role's drop-in. Other
  configuration files are not modified.
- Set `engine.healthcheck_events` to `false` on Podman versions supporting that
  option to suppress healthcheck events without disabling the checks. Podman
  reads the drop-in on subsequent invocations; changing it does not force a
  service restart or recreate existing containers. Use non-secret configuration
  only.
- Declare image builds under `quadlet_users[].builds` with `name` and
  `containerfile`. The name must be a lowercase image name without slashes or
  whitespace. The Containerfile path is absolute on the target host; its
  directory is the build context. Each build tags `localhost/<name>:latest` and
  uses `Pull=newer` to refresh base images when the registry has a newer image.
- Set `builds[].content` to define the complete Containerfile inline. The role
  creates its parent directory with owner/group `root` and mode `0755`, then
  writes the file with owner `root`, group service-user and mode `0640`. Without
  `content`, the role leaves that file and directory untouched. Additional files
  used by `COPY` or `ADD` are not provisioned by the role. Do not embed secrets
  in Containerfiles or image layers.
- Reference a build from a container of the same user with `image: <name>.build`
  and set `auto_update: local`. Quadlet resolves the image tag and builds it
  before starting the container. The role enables `<name>-build.timer` for every
  declared build. `oncalendar` sets its `OnCalendar=` expression and defaults to
  `weekly` (Monday at 00:00 in the host's timezone). `randomizedelaysec` sets
  `RandomizedDelaySec=` in seconds and defaults to `900`; `0` disables the
  randomized delay. Missed runs are caught up through `Persistent=true`.
  `RemainAfterExit=no` allows repeated timer activations.
- A scheduled rebuild updates the local image, not the running container. The
  next run of the user's Podman auto-update timer applies the new image to
  containers with `auto_update: local`. Keep `quadlet_autoupdate_timer` enabled
  for automatic rollout. Removing a build from inventory does not remove its
  unit files or disable its timer; the role does not purge resources.
- Use file-based application settings such as `*_FILE=/run/secrets/<secret>`
  whenever the application supports them.
- Declare shared pod-level port publishing, networks, and volumes under `pods`.
- Set a container `pod` value to a pod unit base name such as `app` or to the
  explicit Quadlet unit name `app.pod`; both render `Pod=app.pod`.
- Containers with `pod` set render `StartWithPod=true` by default, so starting
  the pod service starts the associated containers.
- When a pod owns the lifecycle, set pod `enabled` and `state` on the pod and
  use container `enabled: false` with `state: created` for file-only container
  units.
- Use `host.containers.internal` from a container to reach services on the
  container host.
- Use `127.0.0.1` for a database only when the database runs in the same
  container or in another container joined to the same pod network namespace.
- Omit `uid` unless a fixed service-user UID is required; `useradd --system`
  otherwise allocates a system UID from the target host defaults.
- Use `service_options.ExecStartPre` for dependency checks such as `pg_isready`
  before Podman starts the container service.
- `restart_policy` renders `Restart=`; additional service settings such as
  `RestartSec` belong in `service_options`.
- `ports`, `volumes`, `networks`, and `tmpfs` contain native Quadlet values
  rendered without Compose-style conversion.
- `unit_options`, `service_options`, and `install_options` extend their named
  systemd sections. `container_options` and `pod_options` extend the matching
  Quadlet section. A list value repeats the key once per item.
- Options rendered directly by the role cannot be overridden through an options
  map. Multi-value keys such as `Secret`, `Volume`, `PublishPort`, `Network`,
  and `DropCapability` may be added through a map.
- `exec` renders `Exec=` and supplies arguments after the image entrypoint.
- `quadlet_autoupdate` supplies the default `AutoUpdate=` policy for every
  container. Both it and the per-container `auto_update` override accept
  `registry`, `local`, or `disabled`. The default remains `registry`. Registry
  updates require fully-qualified image references; `local` still updates
  containers when their locally stored image changes.
- Set `quadlet_autoupdate: disabled` to disable auto-update by default, or
  `auto_update: disabled` to exclude one container. Explicit container overrides
  take precedence, including `registry` or `local` when the global policy is
  `disabled`.
- `quadlet_autoupdate_timer: false` stops and disables each managed user's
  auto-update timer without changing container policies. Manual or external
  auto-update invocations can still update containers with an active policy. To
  disable both the default policy and the timer, set `quadlet_autoupdate:
  disabled` and `quadlet_autoupdate_timer: false`.
- `quadlet_prune_timer` defaults to `true`. Each managed user's
  `podman-image-prune.timer` runs `podman image prune --force` daily at 01:00 in
  the host's timezone, with up to 900 seconds of randomized delay.
  `Persistent=true` catches up missed runs when the timer becomes active. Only
  dangling images in that user's Podman storage are removed, not all unused
  images. Set `quadlet_prune_timer: false` to stop and disable the timer; its
  unit files remain installed. This setting is independent of auto-update
  policies and the auto-update timer.
- A changed auto-update policy takes effect on an existing container when its
  service recreates it. The role restarts services with `state: started` after
  configuration changes. `state: created` only renders files; a reload alone
  does not replace the running container's policy label. For pod-owned
  containers, recreation follows the owning pod's service lifecycle.
- `type: mount` renders `Secret=<name>` or `Secret=<name>,target=<target>` and
  lets Podman mount the secret as a file.
- `type: env` renders `Secret=<name>,type=env,target=<ENV_NAME>` and exposes the
  secret through the container environment.
- EnvironmentFile entries use Podman's `KEY=value` format without added quotes
  or escaping. Values must be single-line and contain no NUL characters.
  Passwords, tokens, API keys, and private material belong in Podman secrets.
- Every container must set an explicit `environment_file` path.
- Use `value: "{{ vault_secret_name }}"` with encrypted inventory or Ansible
  Vault when the role should create a Podman secret.
- `value_file` is a path on the managed host. Another trusted process must
  provision the file before this role runs. The service user must be able to
  read the file and traverse every parent directory, because the secret module
  runs as that user. Root readability alone is insufficient. The role does not
  manage permissions on the source file or its parent directories.
- Every secret requires exactly one source: `value` or `value_file`.
- The role does not parse or modify `/etc/login.defs`; subordinate ID count and
  ranges come from the target system's shadow-utils defaults.
- `useradd` allocates subordinate IDs only for newly created users. Existing
  service users must already have suitable rootless Podman mappings.
- Set `state: created` for file-only rendering without runtime service
  management.
- Set `enabled: false` to omit the default `WantedBy=default.target`
  installation target.

## Supported Platforms

| OS Family | Distribution | Version | Container Image |
| --------- | ------------ | ------- | --------------- |
| RedHat | AlmaLinux | latest | [jomrr/molecule-almalinux:latest](https://hub.docker.com/r/jomrr/molecule-almalinux) |
| Debian | Debian | latest | [jomrr/molecule-debian:latest](https://hub.docker.com/r/jomrr/molecule-debian) |
| RedHat | Fedora | latest | [jomrr/molecule-fedora:latest](https://hub.docker.com/r/jomrr/molecule-fedora) |
| Suse | OpenSuse Leap | latest | [jomrr/molecule-opensuse-leap:latest](https://hub.docker.com/r/jomrr/molecule-opensuse-leap) |
| Suse | OpenSuse Tumbleweed | latest | [jomrr/molecule-opensuse-tumbleweed:latest](https://hub.docker.com/r/jomrr/molecule-opensuse-tumbleweed) |
| Debian | Ubuntu | latest | [jomrr/molecule-ubuntu:latest](https://hub.docker.com/r/jomrr/molecule-ubuntu) |

## Example Playbook

### Vikunja with host-local PostgreSQL

PostgreSQL runs on the container host. The container reaches it through
Podman's `host.containers.internal` host gateway name. The EnvironmentFile
contains only `_FILE` references, and the Quadlet contains `Secret=`
references.

```yaml
---
- name: Deploy Vikunja with host-local PostgreSQL
  hosts: quadlet
  gather_facts: true
  roles:
    - role: jomrr.quadlet
      vars:
        quadlet_users:
          - name: vikunja
            containers_conf:
              engine:
                healthcheck_events: false
            containers:
              - name: vikunja
                image: docker.io/vikunja/vikunja:latest
                container_name: vikunja
                environment_file: /srv/containers/vikunja/env/vikunja.env
                environment:
                  VIKUNJA_DATABASE_TYPE: postgres
                  VIKUNJA_DATABASE_HOST: host.containers.internal
                  VIKUNJA_DATABASE_USER: vikunja
                  VIKUNJA_DATABASE_DATABASE: vikunja
                  VIKUNJA_DATABASE_PASSWORD_FILE: /run/secrets/vikunja_db_password
                  VIKUNJA_SERVICE_SECRET_FILE: /run/secrets/vikunja_service_secret
                secrets:
                  - name: vikunja_db_password
                    value: "{{ vault_vikunja_db_password }}"
                  - name: vikunja_service_secret
                    value: "{{ vault_vikunja_service_secret }}"
                volumes:
                  - /srv/containers/vikunja/data:/app/vikunja/files:Z
                ports:
                  - 127.0.0.1:3456:3456
                restart_policy: on-failure
                service_options:
                  ExecStartPre: >-
                    /bin/bash -c 'until pg_isready
                    -h POSTGRES_PUBLIC_IP -p 5432 -U vikunja;
                    do sleep 10; done;'
                  RestartSec: 10s
                  TimeoutStartSec: "300"
```

### Vikunja pod with PostgreSQL container

PostgreSQL runs in a second container in the same Podman pod. Containers
in a pod share one network namespace, so the application reaches the
database through `127.0.0.1`.

```yaml
---
- name: Deploy Vikunja and PostgreSQL in one rootless pod
  hosts: quadlet
  gather_facts: true
  roles:
    - role: jomrr.quadlet
      vars:
        quadlet_users:
          - name: vikunja
            pods:
              - name: vikunja
                ports:
                  - 127.0.0.1:3456:3456
                networks:
                  - pasta
            containers:
              - name: vikunja-db
                image: docker.io/library/postgres:16-alpine
                auto_update: disabled
                container_name: vikunja-db
                pod: vikunja
                environment_file: /srv/containers/vikunja-db/env/vikunja-db.env
                environment:
                  POSTGRES_DB: vikunja
                  POSTGRES_USER: vikunja
                  POSTGRES_PASSWORD_FILE: /run/secrets/vikunja_db_password
                secrets:
                  - name: vikunja_db_password
                    value: "{{ vault_vikunja_db_password }}"
                volumes:
                  - /srv/containers/vikunja-db/data:/var/lib/postgresql/data:Z,U
                enabled: false
                state: created
              - name: vikunja
                image: docker.io/vikunja/vikunja:latest
                container_name: vikunja
                pod: vikunja
                environment_file: /srv/containers/vikunja/env/vikunja.env
                environment:
                  VIKUNJA_DATABASE_TYPE: postgres
                  VIKUNJA_DATABASE_HOST: 127.0.0.1
                  VIKUNJA_DATABASE_USER: vikunja
                  VIKUNJA_DATABASE_DATABASE: vikunja
                  VIKUNJA_DATABASE_PASSWORD_FILE: /run/secrets/vikunja_db_password
                  VIKUNJA_SERVICE_SECRET_FILE: /run/secrets/vikunja_service_secret
                secrets:
                  - name: vikunja_db_password
                    value: "{{ vault_vikunja_db_password }}"
                  - name: vikunja_service_secret
                    value: "{{ vault_vikunja_service_secret }}"
                volumes:
                  - /srv/containers/vikunja/data:/app/vikunja/files:Z
                enabled: false
                state: created
```

### Vaultwarden with explicit environment secret fallback

Vaultwarden consumes `ADMIN_TOKEN` as an environment variable when no
suitable file-based setting is available. The token remains a Podman
secret and is not written to the EnvironmentFile or Quadlet.

```yaml
---
- name: Deploy Vaultwarden
  hosts: quadlet
  gather_facts: true
  roles:
    - role: jomrr.quadlet
      vars:
        quadlet_users:
          - name: vaultwarden
            containers:
              - name: vaultwarden
                image: docker.io/vaultwarden/server:latest
                container_name: vaultwarden
                environment_file: /srv/containers/vaultwarden/env/vaultwarden.env
                environment:
                  DOMAIN: https://vaultwarden.example.invalid
                  SIGNUPS_ALLOWED: "false"
                secrets:
                  - name: vaultwarden_admin_token
                    type: env
                    env_target: ADMIN_TOKEN
                    value: "{{ vault_vaultwarden_admin_token }}"
                volumes:
                  - /srv/containers/vaultwarden/data:/data:Z
                ports:
                  - 127.0.0.1:8080:80
```

### ntfy with entrypoint arguments and auto-update

The container receives `serve` after its image entrypoint. Registry
auto-update uses the global role default, while the application-specific health
command uses `container_options`.

```yaml
---
- name: Deploy ntfy
  hosts: quadlet
  gather_facts: true
  roles:
    - role: jomrr.quadlet
      vars:
        quadlet_users:
          - name: ntfy
            containers:
              - name: ntfy
                image: docker.io/binwiederhier/ntfy:latest
                container_name: ntfy
                environment_file: /srv/containers/ntfy/env/ntfy.env
                secrets: []
                exec: serve
                auto_update: registry
                environment:
                  NTFY_BASE_URL: https://ntfy.example.invalid
                  NTFY_CACHE_FILE: /var/cache/ntfy/cache.db
                volumes:
                  - /srv/containers/ntfy/data:/var/cache/ntfy:Z
                ports:
                  - 127.0.0.1:8081:80
                container_options:
                  HealthCmd: >-
                    wget -q --tries=1
                    http://127.0.0.1:80/v1/health -O -
```

### Inline Containerfile with a custom rebuild schedule

The role writes the Containerfile and builds as the `app` service user.
This example rebuilds daily at 03:00 with up to five minutes of delay.
Omit the timer settings for the defaults `weekly` and `900`.
Local auto-update deploys the resulting image.

```yaml
---
- name: Deploy locally built application
  hosts: quadlet
  gather_facts: true
  roles:
    - role: jomrr.quadlet
      vars:
        quadlet_users:
          - name: app
            builds:
              - name: app
                containerfile: /srv/builds/app/Containerfile
                content: |
                  FROM docker.io/library/alpine:latest
                  CMD ["sleep", "infinity"]
                oncalendar: "*-*-* 03:00:00"
                randomizedelaysec: 300
            containers:
              - name: app
                image: app.build
                auto_update: local
                environment_file: /srv/containers/app/env/app.env
                secrets: []
```

## References

- [Podman Quadlet documentation](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html)
- [Podman secrets documentation](https://docs.podman.io/en/latest/markdown/podman-secret.1.html)

## Author

[Jonas Mauer](https://github.com/jomrr)

## License

This project is licensed under the MIT License.
See [LICENSE](LICENSE) for the full license text.

Copyright (c) 2026 Jonas Mauer.
