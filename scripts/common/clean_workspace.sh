#!/usr/bin/env bash
# clean_workspace.sh -- reset the project checkout to the commit, keeping the
# Unity Library/ folder unless this is a clean build.
#
# Run from the repository root by the build and tests jobs, right after the
# project checkout (which runs with clean: false) and the toolkit checkout
# (reusable-build-platform.yml, reusable-unity-tests.yml).
#
# actions/checkout's default clean is `git clean -ffdx`, which on a self-hosted
# runner deletes <project>/Library/ every run: BUILD_CLEAN=false still paid a
# full reimport, script compile, shader, Burst and IL2CPP build. This does the
# same reset but spares Library/ and the toolkit checkout.
#
# Env:
#   CLEAN_BUILD    true deletes Library/ too (BUILD_CLEAN / clean-build input)
#   PROJECT_PATH   the Unity project, relative to the repository root ('.' ok)
#   TOOLKIT_PATH   the toolkit checkout to keep (default .toolkit)
set -Eeuo pipefail

clean_build="${CLEAN_BUILD:-false}"
project="${PROJECT_PATH:-.}"
toolkit="${TOOLKIT_PATH:-.toolkit}"

project="${project#./}"
project="${project%/}"
if [[ -z "${project}" || "${project}" == "." ]]; then
  library="Library"
else
  library="${project}/Library"
fi
toolkit="${toolkit#./}"
toolkit="${toolkit%/}"

git reset --hard --quiet HEAD

# Line endings (Windows). The job sets core.autocrlf=false and core.eol=lf
# before the checkout (core.eol covers repositories whose .gitattributes say
# `text=auto` without an eol), so every OS has the bytes the repository stores
# and Unity hashes text assets the same way. Files an earlier checkout wrote
# with CRLF stay CRLF until git writes them again: rewrite every tracked file
# once per workspace, in the project and in the submodules already checked out
# (the submodule step updates the rest). The marker lives in each .git folder,
# so a fresh clone never pays; its name changes whenever these settings change,
# so the rewrite runs again. Unity reimports the files that really changed, once.
if [[ "${RUNNER_OS:-}" == "Windows" \
      && "$(git config --get core.autocrlf || echo false)" == "false" \
      && "$(git config --get core.eol || echo native)" == "lf" ]]; then
  rewrite='m="$(git rev-parse --git-dir)/toolkit-eol-lf"; if [ ! -f "$m" ]; then git rm --cached -r -q . && git reset --hard -q HEAD && : > "$m" && echo "Line endings: rewrote the checkout as stored in $(pwd)"; fi'
  sh -c "${rewrite}"
  git submodule foreach --recursive --quiet "${rewrite}"
fi

# Pathspec excludes, anchored at the repository root, so only this project's
# Library/ is spared. (`git clean -e` cannot do this: with -x an -e pattern
# only marks the path ignored, and -x then removes it.)
keep=(":(top,exclude)${toolkit}/")
if [[ "${clean_build}" == "true" ]]; then
  echo "Clean build: removing every untracked and ignored file, Library included."
else
  keep+=(":(top,exclude)${library}/")
  echo "Incremental build: keeping ${library}/ (BUILD_CLEAN=true or clean-build: true rebuilds it)."
fi

git clean -ffdxq -- ":/" "${keep[@]}"

if [[ "${clean_build}" != "true" && -d "${library}" ]]; then
  echo "Library kept: ${library}/"
fi
