#!/usr/bin/env bash
# * Runs once after container create. Installs tools pinned by the project's
# * stack.md: sqlc, golang-migrate, dlv. Adds air for dev hot-reload and the
# * postgresql-client so `psql` is available for quick DB pokes inside the container.

set -euo pipefail

# * Drop the Yarn apt source shipped by the devcontainers/go base image.
# * Upstream image layer has a stale GPG key, so `apt-get update` fails with
# * NO_PUBKEY 62D54FD4003F6525. We don't use Yarn on this project, so removal
# * is safe. `rm -f` is harmless if Microsoft eventually fixes the image.
sudo rm -f /etc/apt/sources.list.d/yarn.list

echo "==> Installing postgresql-client (for psql inside container)"
sudo apt-get update -qq
sudo apt-get install -y -qq postgresql-client

# * Named Docker volumes mount as root-owned on first use, and Go needs to
# * write to several paths under /go: /go/pkg/mod for downloads, /go/pkg/sumdb
# * for the checksum verification cache, /go/bin for `go install` outputs.
# * Chown the whole GOPATH once so the vscode user can mkdir/write freely;
# * ownership persists in the volume across container rebuilds. The Go
# * toolchain itself lives under /usr/local/go and is unaffected.
echo "==> Fixing permissions on GOPATH so Go can write caches and binaries"
sudo chown -R vscode:vscode /go

echo "==> Installing Go tools"
# * Versions pinned to the last release of each tool that still targets Go 1.22.
# * Newer versions bump their go directive to 1.23/1.24/1.25 and fail to build
# * under the stack.md-pinned Go 1.22 toolchain (GOTOOLCHAIN=local on this
# * image, so no auto-upgrade). Revisit these pins when the project moves to a
# * newer Go baseline.
# ? sqlc: v1.29+ requires Go 1.23.
# ? air: v1.60+ requires Go 1.23, v1.62+ requires Go 1.24, v1.63+ requires Go 1.25.
# ? dlv: v1.26+ requires Go 1.24.
# ? migrate: v4.18.3+ requires Go 1.23.
go install github.com/sqlc-dev/sqlc/cmd/sqlc@v1.28.0
go install github.com/air-verse/air@v1.52.3
go install github.com/go-delve/delve/cmd/dlv@v1.25.2
go install -tags 'postgres' github.com/golang-migrate/migrate/v4/cmd/migrate@v4.18.2

echo "==> Tool versions"
go version
sqlc version
migrate -version
dlv version
air -v 2>/dev/null || air -version 2>/dev/null || true
psql --version

echo "==> post-create complete"
