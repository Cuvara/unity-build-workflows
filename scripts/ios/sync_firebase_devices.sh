#!/usr/bin/env bash
# Register the devices of the Firebase App Distribution testers on the Apple Developer account and
# sign with a profile that lists them, through the App Store Connect API, so every tester device
# Firebase knows installs this build. docs/IOS_SIGNING.md "Firebase tester devices".
#   ad-hoc / development secret profile: regenerated (same name) when it lacks a tester device.
#   app-store secret profile (it installs on no device): an ad-hoc profile "<name> AdHoc" with the
#   same app id and certificate is created on first use and kept up to date; the build exports
#   ad-hoc. Nobody makes or uploads a profile by hand.
#
# Env (secrets come through env only):
#   IOS_PROVISIONING_PROFILE_BASE64   the template profile (and the fallback when this fails)
#   FIREBASE_APP_ID                   the iOS Firebase app (1:...:ios:...)
#   FIREBASE_SERVICE_ACCOUNT_JSON     role: Firebase App Distribution Admin (reads tester UDIDs)
#   APP_STORE_CONNECT_KEY_ID / _ISSUER_ID / _PRIVATE_KEY   role: Admin (devices, profiles)
#   TOOLKIT_DIR                       the toolkit checkout (Gemfile, fastlane/), default .toolkit
#
# Writes IOS_SYNCED_PROFILE_BASE64 and IOS_SYNCED_EXPORT_METHOD to GITHUB_ENV when the build must
# sign with another profile than the secret, and outputs firebase-devices, missing-devices,
# regenerated, created. Exit 0 = done or nothing to do; non-zero = failed
# (the step is continue-on-error: the build then signs with the secret profile).
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLKIT_DIR="${TOOLKIT_DIR:-.toolkit}"
PY="${PYTHON:-python3}"

fail() {
  echo "::warning title=iOS devices not synced::$1 The build signs with IOS_PROVISIONING_PROFILE_BASE64 as before: devices it does not list cannot install this build." >&2
  exit 1
}

[[ -n "${IOS_PROVISIONING_PROFILE_BASE64:-}" ]] || fail "IOS_PROVISIONING_PROFILE_BASE64 is empty."
[[ -n "${FIREBASE_APP_ID:-}" ]] || fail "FIREBASE_APP_ID_IOS is not set."
[[ -n "${FIREBASE_SERVICE_ACCOUNT_JSON:-}" ]] || fail "FIREBASE_SERVICE_ACCOUNT_JSON is empty."
[[ -n "${APP_STORE_CONNECT_KEY_ID:-}" && -n "${APP_STORE_CONNECT_PRIVATE_KEY:-}" ]] \
  || fail "APP_STORE_CONNECT_KEY_ID / APP_STORE_CONNECT_PRIVATE_KEY are empty."

WORK="$(mktemp -d "${RUNNER_TEMP:-/tmp}/ios-devices.XXXXXX")"
cleanup() { rm -rf "${WORK}"; }
trap cleanup EXIT

printf '%s' "${IOS_PROVISIONING_PROFILE_BASE64}" | base64 --decode > "${WORK}/template.mobileprovision" 2>/dev/null \
  || fail "IOS_PROVISIONING_PROFILE_BASE64 is not base64."
security cms -D -i "${WORK}/template.mobileprovision" > "${WORK}/template.plist" 2>/dev/null \
  || fail "IOS_PROVISIONING_PROFILE_BASE64 is not a provisioning profile."
"${PY}" "${HERE}/profile_info.py" --plist "${WORK}/template.plist" > "${WORK}/info.json" \
  || fail "Could not read the provisioning profile."

field() { "${PY}" -c 'import json,sys; v=json.load(open(sys.argv[1]))[sys.argv[2]]; print(len(v) if isinstance(v, list) else v)' "${WORK}/info.json" "$1"; }
TYPE="$(field type)"
NAME="$(field name)"
echo "[sync_firebase_devices] Template profile: '${NAME}' (${TYPE}, $(field bundle_id), $(field devices) device(s))"

TARGET_TYPE="${TYPE}"
TARGET_NAME="${NAME}"
case "${TYPE}" in
  ad-hoc|development) ;;
  app-store)
    # An App Store profile installs on no device: Firebase testers need an ad-hoc build.
    TARGET_TYPE="ad-hoc"
    TARGET_NAME="${NAME} AdHoc"
    echo "[sync_firebase_devices] The secret profile is app-store: the build signs ad-hoc with '${TARGET_NAME}'."
    ;;
  *)
    echo "::notice title=iOS devices not synced::The profile is ${TYPE}: it installs on any device, there is nothing to register."
    echo "regenerated=false" >> "${GITHUB_OUTPUT:-/dev/null}"
    exit 0
    ;;
esac
[[ "$(field bundle_id)" != *"*"* ]] || fail "The profile is for a wildcard app id; a synced profile needs an explicit one."

printf '%s' "${FIREBASE_SERVICE_ACCOUNT_JSON}" > "${WORK}/firebase.json"
chmod 600 "${WORK}/firebase.json"

command -v bundle >/dev/null 2>&1 || fail "Ruby with Bundler is not installed on this runner."
(
  cd "${TOOLKIT_DIR}"
  bundle config set --local path "${RUNNER_TOOL_CACHE:-${HOME}/.cache}/toolkit-gems" >/dev/null || true
  bundle install --quiet
  bundle exec fastlane ios sync_firebase_devices \
    profile_info:"${WORK}/info.json" \
    app_id:"${FIREBASE_APP_ID}" \
    service_account_path:"${WORK}/firebase.json" \
    target_type:"${TARGET_TYPE}" \
    target_name:"${TARGET_NAME}" \
    output_dir:"${WORK}" \
    result:"${WORK}/result.json"
) || fail "fastlane sync_firebase_devices failed (see its output above). Check the ASC key role (Admin), the Firebase service account role (Firebase App Distribution Admin) and FIREBASE_APP_ID_IOS."

[[ -f "${WORK}/result.json" ]] || fail "fastlane sync_firebase_devices wrote no result."
res() { "${PY}" -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' "${WORK}/result.json" "$1"; }
FIREBASE_DEVICES="$(res firebase_devices)"
MISSING="$(res missing_devices)"
REGENERATED="$(res regenerated)"
CREATED="$(res created)"
PROFILE_PATH="$(res profile_path)"

{
  echo "firebase-devices=${FIREBASE_DEVICES}"
  echo "missing-devices=${MISSING}"
  echo "regenerated=${REGENERATED}"
  echo "created=${CREATED}"
} >> "${GITHUB_OUTPUT:-/dev/null}"

if [[ "${REGENERATED}" == "True" || "${REGENERATED}" == "true" ]]; then
  [[ -f "${PROFILE_PATH}" ]] || fail "fastlane reported a profile at '${PROFILE_PATH}', which does not exist."
  B64="$(base64 < "${PROFILE_PATH}" | tr -d '\n')"
  echo "::add-mask::${B64}"
  if [[ -n "${GITHUB_ENV:-}" ]]; then
    {
      echo "IOS_SYNCED_PROFILE_BASE64<<__IOS_SYNCED_PROFILE__"
      echo "${B64}"
      echo "__IOS_SYNCED_PROFILE__"
      echo "IOS_SYNCED_EXPORT_METHOD=${TARGET_TYPE}"
    } >> "${GITHUB_ENV}"
  fi
  if [[ "${CREATED}" == "True" || "${CREATED}" == "true" ]]; then
    LINE="created the ${TARGET_TYPE} profile '${TARGET_NAME}' with the ${FIREBASE_DEVICES} Firebase tester device(s); this build installs on them."
  elif [[ "${TARGET_NAME}" != "${NAME}" ]]; then
    LINE="signing with the ${TARGET_TYPE} profile '${TARGET_NAME}' (${MISSING} device(s) added); every Firebase tester device installs this build."
  else
    LINE="registered ${MISSING} new device(s) from Firebase and regenerated '${NAME}'; this build installs on them."
  fi
else
  LINE="all ${FIREBASE_DEVICES} Firebase tester device(s) are already in '${NAME}'."
fi
echo "[sync_firebase_devices] ${LINE}"
[[ -z "${GITHUB_STEP_SUMMARY:-}" ]] || echo "📱 iOS devices: ${LINE}" >> "${GITHUB_STEP_SUMMARY}"
