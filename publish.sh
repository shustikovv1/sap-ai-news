#!/bin/sh
# Обновить ленту с t.me/s и, если настроен git remote, запушить изменения.
# Вызывать из рутины канала после каждого поста.
set -eu
cd "$(dirname "$0")"
exec python3 ./publish.py "$@"
