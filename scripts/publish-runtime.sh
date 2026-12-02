#!/usr/bin/env bash
set -euo pipefail

artifacts=${1:?Expected the download directory for the two runtime artifacts}
revision=${GITHUB_SHA:?}
source_url="${GITHUB_SERVER_URL:?}/${GITHUB_REPOSITORY:?}"
image="ghcr.io/$(printf '%s' "$GITHUB_REPOSITORY" | tr '[:upper:]' '[:lower:]')"
sha_tag="$image:sha-$revision"
oci_index=application/vnd.oci.image.index.v1+json
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

preflight() {
    local arch=$1 directory="$artifacts/runtime-$1" reference="telemetryhub:validated-$1"
    local archive="$directory/runtime.tar" metadata="$directory/image.json" config identity

    config=$(bash "$(dirname "${BASH_SOURCE[0]}")/runtime-archive-config.sh" "$archive" "$reference") || return 1
    identity=$(jq -ers --arg arch "$arch" --arg ref "$reference" --arg rev "$revision" --arg config "$config" '
        select(length == 1) | .[0] |
        select(.reference == $ref and .os == "linux" and .architecture == $arch and .revision == $rev
            and .config_digest == $config) |
        .image_id | strings | select(test("^sha256:[0-9a-f]{64}$"))
    ' "$metadata") || return 1

    docker load --input "$archive" || return 1
    docker image inspect "$reference" |
        jq -e --arg id "$identity" --arg arch "$arch" --arg rev "$revision" --arg source "$source_url" '
            length == 1 and (.[0] | .Id == $id and .Os == "linux" and .Architecture == $arch and
                .Config.Labels["org.opencontainers.image.revision"] == $rev and
                .Config.Labels["org.opencontainers.image.source"] == $source)
        ' >/dev/null || return 1
    printf '%s\n' "$config" > "$work/$arch.config"
    printf '%s\n' "$identity" > "$work/$arch.id"
}

for arch in amd64 arm64; do
    if ! preflight "$arch"; then
        echo "::error::Runtime artifact for linux/$arch failed preflight." >&2
        exit 1
    fi
done

for arch in amd64 arm64; do
    platform_tag="$sha_tag-$arch"
    config=$(cat "$work/$arch.config")
    docker tag "$(cat "$work/$arch.id")" "$platform_tag"
    docker push --platform "linux/$arch" "$platform_tag"
    digest=$(regctl image digest "$platform_tag")
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
    regctl manifest get --format raw-body "$image@$digest" |
        jq -e --arg config "$config" '.config.digest == $config' >/dev/null
    printf '%s\n' "$digest" > "$work/$arch.digest"
done

amd64=$(cat "$work/amd64.digest")
arm64=$(cat "$work/arm64.digest")
# Explicitly set the index media type. The referenced platform manifests
# may be Docker Schema 2 and keep their original bytes and media types.
regctl index create "$sha_tag" --media-type "$oci_index" \
    --annotation "org.opencontainers.image.source=$source_url" \
    --annotation "org.opencontainers.image.revision=$revision" \
    --ref "$image@$amd64" --ref "$image@$arm64"

# Read and verify the registry's actual bytes before reusing them for promotion.
regctl manifest get --format raw-body "$sha_tag" > "$work/index.json"
jq -e --arg index "$oci_index" --arg revision "$revision" \
    --arg source "$source_url" --arg amd64 "$amd64" --arg arm64 "$arm64" '
    .mediaType == $index and
    .annotations["org.opencontainers.image.revision"] == $revision and
    .annotations["org.opencontainers.image.source"] == $source and
    (.manifests | length == 2 and all(.[]; .platform.os == "linux")
        and (map([.platform.architecture, .digest]) | sort) == [["amd64", $amd64], ["arm64", $arm64]])
' "$work/index.json" >/dev/null

# The workflow holds the publication lock while checking and updating latest.
if current=$(docker buildx imagetools inspect --raw "$image:latest" 2>&1); then
    previous=$(jq -er --arg media "$oci_index" '
        select(.mediaType == $media) | .annotations["org.opencontainers.image.revision"] |
        strings | select(test("^[0-9a-f]{40}$"))
    ' <<< "$current") || {
        echo "::error::The existing latest index has no valid OCI revision. Review it before promotion." >&2
        exit 1
    }
    if [[ "$previous" != "$revision" ]]; then
        if git merge-base --is-ancestor "$revision" "$previous"; then
            echo "latest already points to a newer main commit ($previous)."
            exit 0
        fi
        git merge-base --is-ancestor "$previous" "$revision" || {
            echo "::error::Cannot establish that this commit advances latest from $previous." >&2
            exit 1
        }
    fi
elif ! grep -Fxq "ERROR: $image:latest: not found" <<< "$current"; then
    printf '%s\n' "$current" >&2
    exit 1
fi

regctl manifest put --content-type "$oci_index" "$image:latest" < "$work/index.json"
