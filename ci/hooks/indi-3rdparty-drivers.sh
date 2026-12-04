#!/usr/bin/env bash
# pigpio (AUR) is a build dependency of the drivers on aarch64.
exec bash "$(dirname "${BASH_SOURCE[0]}")/_pigpio-aur.sh"
