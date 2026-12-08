#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

for argument in "$@"; do
    case "$argument" in
        --demo|--help|-h)
            exec python3 "$project_dir/app.py" "$@"
            ;;
    esac
done

make -s -C "$project_dir/native"
exec python3 "$project_dir/app.py" "$@"
