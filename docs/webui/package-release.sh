#!/usr/bin/env bash
# Package one committed revision as a release archive:
#   dssa-webui-<VERSION>-<first 12 characters of the revision>.tar.gz
# A release ships no draft variant (owner decision 2026-12-01): they are
# removed from the packaged definitions, a definition left without variants
# is removed, and every remaining definition must pass both the Python and
# the Bash validator, or nothing is written.
set -euo pipefail

if (( $# != 2 )); then
    echo "Usage: bash docs/webui/package-release.sh REVISION OUTPUT_DIRECTORY" >&2
    exit 2
fi

repo=$(git -C "$(dirname -- "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)
revision=$(git -C "$repo" rev-parse --verify --end-of-options "${1}^{commit}")
output=$(cd -- "$2" && pwd -P)
version=$(git -C "$repo" show "$revision:VERSION" 2>/dev/null | tr -d '[:space:]') || version=""
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "ERROR: Revision ${revision:0:12} has no valid VERSION file (x.y.z)." >&2
    exit 1
fi
name="dssa-webui-${version}-${revision:0:12}"
archive="$output/$name.tar.gz"
[[ ! -e "$archive" ]] || { echo "ERROR: $archive already exists." >&2; exit 1; }

work=$(mktemp -d)
staging=$(mktemp -- "$output/.$name.XXXXXX")
trap 'rm -rf -- "$work"; rm -f -- "$staging"' EXIT

git -C "$repo" archive --format=tar --prefix="$name/" "$revision" | tar -x -C "$work"
tree="$work/$name"

# Python: remove the drafts, then validate what is left (the revision's own code).
(cd -- "$tree" && PYTHONDONTWRITEBYTECODE=1 python3 -m bridge.components.release_definitions definitions/components)

# Bash: the backend's own validator on every packaged definition.
(
    # shellcheck source=/dev/null
    source "$tree/backend/linux/engine/definitions.sh"
    for definition in "$tree"/definitions/components/*.json; do
        validate_component_definition "$(cat -- "$definition")" ||
            { echo "ERROR: ${definition##*/} failed the Bash validator." >&2; exit 1; }
        if jq -e '[.variants[].support] | any(. != "supported")' "$definition" >/dev/null; then
            echo "ERROR: ${definition##*/} still has a draft variant." >&2
            exit 1
        fi
    done
)

tar -C "$work" -czf "$staging" -- "$name"
ln -T -- "$staging" "$archive"
printf 'Version %s\nRevision %s\n' "$version" "$revision"
sha256sum -- "$archive"
