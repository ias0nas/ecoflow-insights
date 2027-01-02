#!/bin/sh
# Whether a tag can become a release: one with notes, on main, and with the number that is in both files
set -eu

NAME=$1
TAG="refs/tags/$NAME"
NUMBER=${NAME#v}

fail() {
    echo "::error::$1"
    exit 1
}

echo "$NAME" | grep -Eqx 'v[0-9]+\.[0-9]+\.[0-9]+' || fail "$NAME is not a version such as v0.2.0"
# A checkout on GitHub has only the commit under this name, without the notes
git fetch --quiet --force origin "$TAG:$TAG"
[ "$(git cat-file -t "$TAG")" = tag ] || fail "$NAME has no notes. Make it with git tag -a"
git show "$TAG^{commit}:pyproject.toml" | grep -Fqx "version = \"$NUMBER\"" || fail "pyproject.toml has another version than $NAME"
git show "$TAG^{commit}:uv.lock" | grep -A 1 -Fx 'name = "ecoflow-insights"' | grep -Fqx "version = \"$NUMBER\"" ||
    fail "uv.lock has another version than $NAME"
git fetch --quiet origin refs/heads/main
git merge-base --is-ancestor "$TAG^{commit}" FETCH_HEAD || fail "$NAME is not on main"
echo "$NAME can be released."
