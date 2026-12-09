#!/bin/sh
set -eu
umask 022

export LC_ALL=C
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1796342400}"

version=0.11.0
architecture=amd64
package_name="tascam-rackmixer_${version}_${architecture}.deb"
packaging_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project_dir=$(dirname -- "$packaging_dir")

if [ "$#" -gt 1 ]; then
    printf 'Aufruf: %s [Ausgabeordner]\n' "$0" >&2
    exit 2
fi
if [ "$(dpkg --print-architecture)" != "$architecture" ]; then
    printf 'Für dieses Paket wird ein amd64-Buildsystem benötigt.\n' >&2
    exit 1
fi

output_dir=${1:-"$project_dir/dist"}
mkdir -p -- "$output_dir"
build_dir=$(mktemp -d)
package_file=
trap 'rm -rf -- "$build_dir"; if [ -n "$package_file" ]; then rm -f -- "$package_file"; fi' EXIT
trap 'exit 1' HUP INT TERM

native_dir="$build_dir/native"
package_root="$build_dir/package"
app_dir="$package_root/usr/lib/klangpult"
doc_dir="$package_root/usr/share/doc/klangpult"
patchichi_source="$project_dir/vendor/patchichi-0.5.0.tar.gz"
patchichi_build="$build_dir/patchichi"
patchichi_app="$app_dir/patchichi"

install -d "$native_dir/travesty" "$package_root/DEBIAN" "$app_dir/native" "$app_dir/web" "$doc_dir"
for source in Makefile mixer.c equalizer.c equalizer.h fx_shared.h fx_worker.c vst3_bundle.c; do
    install -m 0644 "$project_dir/native/$source" "$native_dir"
done
install -m 0644 "$project_dir/native/travesty/base.h" "$project_dir/native/travesty/factory.h" "$native_dir/travesty"
make --no-print-directory -C "$native_dir"

library="$native_dir/libklangpult.so"
worker="$native_dir/fx-worker"
adapter="$native_dir/vst3-bundle.so"
libc_version=$(readelf --version-info --wide "$library" "$worker" "$adapter" |
    awk '/Name: GLIBC_[0-9]/ { sub(/^GLIBC_/, "", $3); print $3 }' | sort -V | tail -n 1)
if [ -z "$libc_version" ] || ! dpkg --compare-versions "$libc_version" le 2.39; then
    printf 'Die nativen Komponenten müssen mit glibc 2.39 (Ubuntu 24.04) kompatibel sein.\n' >&2
    exit 1
fi
if ! readelf --file-header "$library" | awk '/Machine:.*X86-64/ { amd64 = 1 } END { exit !amd64 }'; then
    printf 'Die native Bibliothek wurde nicht für amd64 gebaut.\n' >&2
    exit 1
fi

install -m 0644 "$project_dir/app.py" "$project_dir/desktop.py" "$app_dir"
install -m 0644 "$project_dir/native/audio.py" "$project_dir/native/effects.py" "$project_dir/native/sample_rate.py" \
    "$library" "$adapter" "$app_dir/native"
install -m 0755 "$worker" "$app_dir/native"
for asset in app.js index.html mixer.js patchbay.js styles.css windows.js; do
    install -m 0644 "$project_dir/web/$asset" "$app_dir/web/$asset"
done

install -d "$patchichi_build" "$patchichi_app/HoustonPatchbay/locale" "$patchichi_app/locale"
tar -xzf "$patchichi_source" -C "$patchichi_build"
lrelease=lrelease
if [ -x /usr/lib/qt6/bin/lrelease ]; then
    lrelease=/usr/lib/qt6/bin/lrelease
elif command -v lrelease-qt6 >/dev/null 2>&1; then
    lrelease=lrelease-qt6
fi
make --no-print-directory -j1 -C "$patchichi_build" QT_VERSION=6 LRELEASE="${LRELEASE:-$lrelease}" PYUIC="${PYUIC:-pyuic6}"
for path in src manual resources scenes; do cp -R "$patchichi_build/$path" "$patchichi_app/"; done
for path in source resources themes manual; do
    cp -R "$patchichi_build/HoustonPatchbay/$path" "$patchichi_app/HoustonPatchbay/"
done
install -m 0644 "$patchichi_build"/locale/*.qm "$patchichi_app/locale/"
install -m 0644 "$patchichi_build"/HoustonPatchbay/locale/*.qm "$patchichi_app/HoustonPatchbay/locale/"
install -m 0644 "$patchichi_source" "$project_dir/vendor/Patchichi.md" "$doc_dir/"
install -m 0644 "$patchichi_build/COPYING" "$doc_dir/patchichi-COPYING"
install -m 0644 "$patchichi_build/HoustonPatchbay/LICENSE" "$doc_dir/houstonpatchbay-LICENSE"

install -D -m 0755 "$packaging_dir/launcher.sh" "$package_root/usr/bin/klangpult"
install -D -m 0644 "$packaging_dir/de.klangpult.Klangpult.desktop" \
    "$package_root/usr/share/applications/de.klangpult.Klangpult.desktop"
install -D -m 0644 "$packaging_dir/klangpult.png" \
    "$package_root/usr/share/icons/hicolor/128x128/apps/klangpult.png"
install -m 0644 "$project_dir/README.md" "$project_dir/LICENSE" "$project_dir/THIRD_PARTY_NOTICES.md" "$doc_dir/"
sed -n '2,14p' "$project_dir/native/travesty/factory.h" | sed 's/^ \* \{0,1\}//' > "$doc_dir/vst3-abi-copyright"

installed_size=$(find "$package_root/usr" -type f -printf '%s\n' |
    awk '{ size += int(($1 + 1023) / 1024) } END { print size }')
cat > "$package_root/DEBIAN/control" <<EOF
Package: klangpult
Version: $version
Architecture: $architecture
Section: sound
Priority: optional
Maintainer: Klangpult <klangpult@local.invalid>
Installed-Size: $installed_size
Depends: libc6 (>= $libc_version), python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, libjack-jackd2-0 | libjack-0.125, carla (>= 2.5.8), python3-pyqt6, python3-pyqt6.qtsvg, python3-qtpy
Recommends: qt6-svg-plugins, qt6-wayland, fonts-roboto
Suggests: pipewire-jack, pipewire-bin
Description: virtual studio mixer with an integrated JACK patchbay
 TASCAM RackMixer mixes mono and stereo channels through JACK or PipeWire JACK.
 The desktop interface includes live meters, flexible output buses, session
 settings, input equalizers, VST insert chains, auxiliary sends and an
 integrated patchbay. The included Patchichi application opens offline
 copies of the routing graph.
EOF

find "$package_root" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
package_file=$(mktemp "$output_dir/.klangpult.XXXXXX")
dpkg-deb --root-owner-group -Zxz --build "$package_root" "$package_file"
chmod 0644 "$package_file"
mv -f -- "$package_file" "$output_dir/$package_name"
printf '%s\n' "$output_dir/$package_name"
