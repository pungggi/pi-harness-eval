#!/bin/bash
set -euo pipefail
# eval-agent.sh overlays the extension sources after this hook.
ext=/pi-agent/extensions/bash-harness
mkdir -p "$ext"
cp /pi-setup/extensions/bash-harness/package{,-lock}.json "$ext/"
npm ci --prefix "$ext" --ignore-scripts --no-audit --no-fund

# Extract Debian bookworm binaries without root or package maintainer scripts.
deb=$(mktemp)
trap 'rm -f "$deb"' EXIT
unpack() {
    curl -fsSL "https://deb.debian.org/$1" -o "$deb"
    echo "$2  $deb" | sha256sum -c -
    dpkg-deb -x "$deb" "$ext/runtime"
}
unpack debian-security/pool/updates/main/r/ruby3.1/ruby3.1_3.1.7+really3.1.2-0+deb12u1_amd64.deb \
    812ca8ec552917e2eceb85e505c6829fbe88f9a4ee9e6200cd52f978071ed75b
unpack debian-security/pool/updates/main/r/ruby3.1/libruby3.1_3.1.7+really3.1.2-0+deb12u1_amd64.deb \
    16f896fdaba2eeb238171f2914f9a81a7e947e13f8ce77fcb107da4ba24c9533
unpack debian/pool/main/r/rust-ripgrep/ripgrep_13.0.0-4+b2_amd64.deb \
    feba1aea6022d84c67293686fe82132f7283d3c485a2cbd5af5c0e210615ecc2
mkdir -p "$ext/bin"
ln -s ../runtime/usr/bin/rg "$ext/bin/rg"
