#!/bin/sh
# Build the site stylesheet with the Tailwind standalone CLI (no Node needed).
#   tools/build_css.sh          one-off minified build
#   tools/build_css.sh --watch  rebuild on template changes while developing
# Get the binary: curl -sSfL -o tools/bin/tailwindcss https://github.com/tailwindlabs/tailwindcss/releases/latest/download/tailwindcss-macos-arm64 && chmod +x tools/bin/tailwindcss
cd "$(dirname "$0")/.." || exit 1
exec tools/bin/tailwindcss -i app/styles/app.css -o app/static/css/site.css --minify "$@"
