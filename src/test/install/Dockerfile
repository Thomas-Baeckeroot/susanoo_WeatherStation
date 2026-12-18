# A fresh Debian 13 (as Raspberry Pi OS Lite Trixie, without its hardware) for src/test/install/test_install.sh: systemd,
# a user other than 'pi' with sudo without password (as Raspberry Pi Imager creates it), git (the README's first step).
# No lists of packages (install.sh must update them) and no policy-rc.d (services start as on a real system).
ARG BASE_IMAGE=debian:trixie
FROM ${BASE_IMAGE}
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends systemd systemd-sysv dbus sudo git cron procps ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/* /usr/sbin/policy-rc.d \
    && useradd --create-home --shell /bin/bash alice \
    && echo 'alice ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/010_alice-nopasswd \
    && chmod 440 /etc/sudoers.d/010_alice-nopasswd
STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
