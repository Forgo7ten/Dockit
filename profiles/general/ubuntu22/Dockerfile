FROM ubuntu:22.04

RUN set -eu; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        sudo \
        vim \
        wget; \
    rm -rf /var/lib/apt/lists/*

ARG DOCKIT_UID=1000
ARG DOCKIT_GID=1000
ARG DOCKIT_USER=orz

# Reuse existing host GID (such as macOS GID 20) and adapt built-in non-root UID
# (such as UID 1000 in Ubuntu 24.04+ / node images). Always use numeric UID:GID
# for ownership since the user's primary group name may not exist when reusing a system GID.
RUN set -eu; \
    if [ "$DOCKIT_UID" = 0 ]; then \
        echo 'Non-root UID required; set DOCKIT_UID to a non-zero UID.' >&2; exit 1; \
    fi; \
    if [ -z "$DOCKIT_USER" ] || [ "$DOCKIT_USER" = "root" ]; then \
        echo 'Non-root username required; set DOCKIT_USER to a valid non-root name.' >&2; exit 1; \
    fi; \
    user_home="/home/${DOCKIT_USER}"; \
    if ! getent group "$DOCKIT_GID" >/dev/null; then \
        groupadd --gid "$DOCKIT_GID" "$DOCKIT_USER"; \
    fi; \
    existing_user="$(getent passwd "$DOCKIT_UID" | cut -d: -f1 || true)"; \
    existing_home="$(getent passwd "$DOCKIT_UID" | cut -d: -f6 || true)"; \
    if [ -n "$existing_user" ]; then \
        move_flag=""; \
        if [ -n "$existing_home" ] && [ -d "$existing_home" ] \
            && [ "$existing_home" != "$user_home" ] && [ ! -e "$user_home" ]; then \
            move_flag="--move-home"; \
        fi; \
        if [ "$existing_user" != "$DOCKIT_USER" ]; then \
            usermod --login "$DOCKIT_USER" --home "$user_home" $move_flag \
                --gid "$DOCKIT_GID" --shell /bin/bash "$existing_user"; \
        else \
            usermod --home "$user_home" $move_flag \
                --gid "$DOCKIT_GID" --shell /bin/bash "$DOCKIT_USER"; \
        fi; \
    else \
        useradd --no-log-init --uid "$DOCKIT_UID" --gid "$DOCKIT_GID" \
            --create-home --home-dir "$user_home" --shell /bin/bash "$DOCKIT_USER"; \
    fi; \
    install -d -o "$DOCKIT_UID" -g "$DOCKIT_GID" "$user_home" /data /data/workspace; \
    ln -sfn /data/workspace "$user_home/workspace"; \
    chown -h "$DOCKIT_UID:$DOCKIT_GID" "$user_home/workspace"; \
    printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$DOCKIT_USER" > /etc/sudoers.d/90-dockit-user; \
    chmod 0440 /etc/sudoers.d/90-dockit-user; \
    if [ ! -f "$user_home/.bashrc" ] && [ -d /etc/skel ]; then \
        cp -rn /etc/skel/. "$user_home/"; \
        chown -R "$DOCKIT_UID:$DOCKIT_GID" "$user_home"; \
    fi

ENV HOME="/home/${DOCKIT_USER}" \
    LANG=C.UTF-8
USER "${DOCKIT_USER}"
WORKDIR /data/workspace
CMD ["sleep", "infinity"]
