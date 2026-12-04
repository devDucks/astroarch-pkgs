#!/usr/bin/env bash
# Shared by the hooks of the INDI drivers: pigpio comes from the AUR and is only needed on
# aarch64. Runs as root inside the build container, from the repository root.
set -euo pipefail
[[ "$(uname -m)" == "aarch64" ]] || exit 0
# Already installed (the older indi.yml and weekly-git.yml install it before the build)
pacman -Q pigpio >/dev/null 2>&1 && exit 0

pacman -S --noconfirm --noprogressbar --needed git base-devel sudo
id aur-user >/dev/null 2>&1 || useradd -m aur-user
echo "aur-user ALL=(ALL) NOPASSWD: /usr/bin/pacman" > /etc/sudoers.d/aur-user
chmod 0440 /etc/sudoers.d/aur-user
rm -rf /tmp/pigpio
git clone https://aur.archlinux.org/pigpio.git /tmp/pigpio
chown -R aur-user:aur-user /tmp/pigpio
su - aur-user -c "cd /tmp/pigpio && makepkg -si --noconfirm --noprogressbar"
