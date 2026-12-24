#!/bin/sh
# Run by `herdr plugin install`. Checks what dibs needs; changes nothing outside this folder.
set -eu
case "$(uname -s)" in
  Linux) ;;
  Darwin) echo "herdr-dibs has not been tested on macOS yet; it may not work." >&2 ;;
  *) echo "herdr-dibs supports Linux; $(uname -s) is not supported yet." >&2; exit 1 ;;
esac
chmod +x bin/dibs
python3 bin/dibs --version > /dev/null
for tool in ssh git rsync; do
  command -v "$tool" > /dev/null || echo "herdr-dibs: $tool was not found; it is needed for work on other computers." >&2
done
echo "herdr-dibs is ready. Next, from the action menu or a terminal: install-skill, setup-keys."
