---
name: dockit-profile-authoring
description: Generate, migrate, inspect, review, validate, and repair Dockit Profiles or entire Profile collections, including Dockerfiles, Compose configuration, profile.toml, container entry scripts, and READMEs. Use for creating an environment from requirements or existing Docker scripts, checking protocol compliance, suggesting concrete minimal corrections, or applying authorized fixes and verifying the result. Read docs/profile-spec.md on the main branch of the Dockit repository before work and validate all Profile files against it.
---

# Dockit Profile Authoring

## 1. Read the specification and choose the mode

Read the target Repo README and the Dockit protocol at `docs/profile-spec.md` on the `main` branch of the **Dockit CLI repository**, not the Profile repository. Prefer an available local Dockit `main` checkout; otherwise use `https://github.com/Forgo7ten/Dockit/blob/main/docs/profile-spec.md` (or the link in the Profile Repo README). Use `docs/profile-spec.md` from `main` as the single source of truth for protocol requirements. If the protocol cannot be read, ask for its location when needed or report the compliance assessment as incomplete; do not claim full conformance.

Determine the requested scope: one Profile, a selected set, or the full collection. Discover Profile directories using the protocol. Inspect existing conventions and the actual use case; do not assume every Profile builds Android or needs ccache, SSH, persistent Home or credentials.

- **Generate / migrate:** produce the requested Profile files, preserve necessary tool versions and behavior, and validate them.
- **Review / validate:** inspect only, report concrete findings and suggested modifications; do not change repository files.
- **Fix / repair:** implement requested or authorized corrections, retain valid behavior, and re-run affected checks. Do not expand a review into editing without confirmation.

Work in the author's source Repo rather than the installed checkout under `repos/`. If only the installed checkout is available, explain the risk of losing changes or blocking fast-forward updates; obtain the source or explicit authorization before modifying it. Do not commit, push, or execute host-side repository scripts without authorization.

## 2. Generate or migrate the environment

1. Identify the actual target environment, expected toolchain and versions, supported hosts and architectures, necessary mounts, intended user and startup behavior.
2. Follow the directory layout, IDs, `profile.toml` fields, `DOCKIT_*` variables, and workspace/persistence rules in `docs/profile-spec.md`. By default, map `${DOCKIT_PROJECT_DIR}` to `/data/workspace` inside the container via a host bind mount: write `workdir` in `profile.toml` and `working_dir` / bind mount `target` in Compose as `/data/workspace` (always a resolved POSIX absolute path, never a literal `~`), unless the user or target toolchain explicitly requires another container path. This single workspace mount convention supports all four runtime modes (`workspace`/`global` with `default`/`<name>`) without extra `profile.toml` fields. Include only files and dependencies needed by the environment.
3. Keep Dockerfile, Compose and container entry scripts coherent. Let Profile-defined services and entry commands provide the startup experience. When organizing an existing script such as `init.sh`, place container configuration into Compose/Dockerfile and document any external host preparation in the Profile's README. Remember that `dockit exec` executes the target command directly without invoking `profile.toml`'s `shell` (and Ubuntu's default `~/.bashrc` returns early in non-interactive shells): declare shared toolchain `PATH` and fixed environment variables via Dockerfile `ENV` or Compose `environment` (or `/etc/profile.d/*.sh`), and avoid `USER root` + runtime privilege drop in `entrypoint` because `dockit` runs `exec` immediately after `up -d`.
4. Use the protocol's common host variables and UID/GID. Put optional caches, SSH, SDKs, Git configuration, Agent settings and other mounts inside the specific Profile; configure only the mounts required by that environment. When passing host Git identity variables, use bare list syntax (`- GIT_AUTHOR_NAME`) rather than `${GIT_AUTHOR_NAME:-}` so unset variables do not inject empty strings that break `git commit`; when mounting host `~/.gitconfig` read-only, mount it at an auxiliary path such as `/run/host-gitconfig` and reference it via `git config include.path` so container tools can still write `~/.gitconfig`. Document required variables and how to set them via host environment variables, `dockit --env-file`, or `dockit shell/exec -e`.
5. Keep Dockerfile user creation and Home consistent with the selected image and platform: define the default non-root username in a single place (`ARG DOCKIT_USER=orz` in `Dockerfile`) and pass bare `- DOCKIT_USER` in `compose.yaml` `build.args` so host overrides work without duplicating the default; set `ENV LANG=C.UTF-8`, reuse existing host GIDs (such as macOS `GID=20`), adapt existing built-in non-root accounts at `DOCKIT_UID` (such as `ubuntu` at UID 1000 on `ubuntu:24.04+` or `node` on `node:*` images) instead of asking non-root Linux users to change `DOCKIT_UID`, pass `--no-log-init` to `useradd` (avoiding oversized `lastlog`/`faillog` layers on large enterprise UIDs), always use numeric `"${DOCKIT_UID}:${DOCKIT_GID}"` rather than a group name in `chown`/`install`/`COPY --chown`, pre-create parent directories of mounts under `$HOME` (such as `~/.cache`, `~/.config`) with `install -d -o "$DOCKIT_UID" -g "$DOCKIT_GID"`, and do not assign fixed mutable `image:` tags to UID-parameterized builds or hardcoded static `container_name` values. Use least privilege and explain any privileged, networking, device or credential requirement in the Profile's README rather than enabling it by default.
6. Choose appropriate persistence for non-workspace data according to the Profile's needs: use host bind mounts (such as `${DOCKIT_HOST_HOME}/...` or per-instance `${DOCKIT_PROFILE_DATA_DIR}`, which Dockit pre-creates as the current host user before container launch when referenced in `compose.yaml`) when direct host access or backup is desired, or Docker Named Volumes (declared under top-level `volumes:`) when container-managed storage or high-frequency cross-OS I/O is preferred (isolated per `DOCKIT_PROJECT_NAME` and preserved across `--rebuild` and `dockit down`). Do not use unnamed Compose anonymous volumes or `VOLUME` instructions in the Profile's own `Dockerfile`. Keep important user state outside the installed Git checkout. Verify mount sources, targets and read/write access.
7. Add LF-compatible scripts and appropriate executable permissions, following the protocol and template `.gitattributes`. Provide a README covering usage, prerequisites, variables, mounts, permissions, startup, architecture and validation limitations.

## 3. Review the actual files

Use `docs/profile-spec.md` to distinguish required constraints from recommendations. Examine the complete relevant Profile: `profile.toml`, Compose file, Dockerfile, referenced scripts and resources, and README. For a collection review, check discovery layout, IDs and shared assets as well as individual environments.

Check at least:

- **Protocol and structure:** valid `profile.toml`, `schema_version`, ID/path relationship, required fields, referenced files, actual service, entry command and workdir.
- **Startup:** service remains running for the declared entry command; startup and entry scripts run at the right phase; normal `dockit` can reuse an environment; no hardcoded static `container_name`.
- **Mounts and data:** workspace path agrees with `profile.toml` (defaulting to `/data/workspace` written as an explicit POSIX absolute path) and bind-mounts `${DOCKIT_PROJECT_DIR}`; non-workspace persistent data uses explicit host bind mounts or declared Compose Named Volumes (`volumes:`), with no Compose anonymous volumes, no `VOLUME` instructions in custom Dockerfiles, and no user data stored inside installed Git checkouts; host and container paths not confused.
- **User and platform:** intended non-root account, UID/GID handling (`--no-log-init`, existing-group/UID adaptation, numeric `UID:GID`), Home and write permissions, Windows versus WSL path behavior, target image architecture and LF scripts.
- **Configuration and security:** variables provided through the host or Compose, no embedded credentials, no unjustified privilege or Docker socket exposure, no unnecessary host access.
- **Maintainability:** actual dependency needs, small understandable scripts, no speculative abstractions or repetitive configuration.

Report each real finding with severity, `file:line` when available, evidence, practical impact, and the smallest appropriate correction:

- **Must fix:** violates a protocol requirement or prevents expected operation.
- **Risk:** realistic security, data-loss, permissions or compatibility problem; explain triggering conditions.
- **Suggestion:** optional improvement, not a protocol violation.

If a Profile is valid, state that rather than inventing defects. In Review mode, present suggested edits or patches without applying them.

## 4. Repair and verify

In Fix mode, address confirmed issues with minimal changes. Preserve working project-specific functionality, toolchain versions and intentional constraints. Inspect the final diff and update only affected documentation or shared resources.

Perform static validation in all modes. Run `dockit profile validate <path>` when `dockit` is available, or parse TOML/YAML using available tooling, verify reference paths and fields against `docs/profile-spec.md`, and inspect Dockerfile/Compose/script consistency. Prefer native `docker compose config` for actual resolved configuration. Use representative non-secret variables and valid temporary paths; do not expose actual credentials in output.

When a trusted environment, Docker and user authorization are available, validate with an isolated test workspace (for example via `dockit --profile-dir <path>`) and a distinct Compose project name. Build the image, start the service and test both `dockit shell` entry and `dockit exec -- <cmd>`, check non-root identity, UTF-8 locale and workspace/data permissions, verify ordinary entry reuses the container, and verify persistent data survives explicit rebuild. Do not stop unrelated environments or mount real SSH secrets for routine testing. Test supported host/architecture combinations when available; otherwise state their unverified status.

## 5. Report results

Return the review scope, concrete findings, changed files if requested, checks actually passed, failed checks, checks not run and why, remaining risks, and the next action. Do not mark skipped validation as success. In a source Repo, remind the author to commit and update the installed Repo when appropriate.
