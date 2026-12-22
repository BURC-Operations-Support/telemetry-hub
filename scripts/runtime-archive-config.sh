#!/usr/bin/env bash
set -euo pipefail

archive=${1:?}
reference=${2:?}
entry=$(tar -xOf "$archive" manifest.json |
    jq -ers --arg ref "$reference" '
        select(length == 1) | .[0] |
        select(length == 1 and .[0].RepoTags == [$ref]) | .[0].Config |
        strings | select(test("^(blobs/sha256/[0-9a-f]{64}|[0-9a-f]{64}[.]json)$"))
    ')
# Docker stores its config under the digest in both supported archive layouts.
hash=$(tar -xOf "$archive" "$entry" | sha256sum)
hash=${hash%% *}
if [[ "$entry" != "blobs/sha256/$hash" && "$entry" != "$hash.json" ]]; then
    printf 'Runtime archive configuration digest does not match its member name.\n' >&2
    exit 1
fi
printf 'sha256:%s\n' "$hash"
