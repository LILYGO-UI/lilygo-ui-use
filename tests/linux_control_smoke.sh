#!/bin/sh
# Run only in a disposable Debian container. Inputs are mounted read-only.
set -eu
test -f /.dockerenv
test "$(id -u)" = 0
test ! -e /run/lilygo-use-management.sock
test ! -e /usr/bin/lilygo-use-service
test ! -e /usr/bin/foreground-fixture
dpkg-deb -x /candidate.deb /
adduser --system --group --home /var/lib/lilygo-use --no-create-home lilygo-use
install -m 755 /fixture /usr/bin/foreground-fixture
g++ -std=c++17 -Wall -Wextra -Wpedantic -I/launcher /control_session_fixture.cpp \
    /launcher/control_state.cpp /launcher/process.cpp /launcher/logging.cpp \
    /launcher/picture_inbox.cpp /launcher/file_share.cpp -o /tmp/control-session
python3 /tests/linux_package_smoke.py --extracted /candidate.deb \
    --launcher-fixture /tmp/control-session --foreground-fixture /usr/bin/foreground-fixture --picture /input.png
if test -f /gallery/pages/gallery/gallery_model.cpp; then
    g++ -std=c++17 -I/gallery /gallery/pages/gallery/gallery_model.cpp /tests/linux_gallery_scan.cpp -o /tmp/check-gallery
    HOME=/tmp/picture-test-home setpriv --reuid=nobody --regid=nogroup --clear-groups /tmp/check-gallery
fi
