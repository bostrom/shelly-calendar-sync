#!/usr/bin/env bash
# Build the Lambda zip and create or update the function with the AWS CLI.
#
#   ICS_URL='https://calendar.google.com/calendar/ical/.../basic.ics' bin/deploy.sh
#
# Creates the IAM role, function and public function URL if the function doesn't exist.
# Otherwise updates code, timeout and memory, and keeps env vars that aren't overridden.
#
# Settings can also live in a git-ignored .env file in the repo root, which wins over the shell.
# The finished URL for the plug, token included, is written to plug-url.txt (git-ignored).
#
# Optional: FUNCTION_NAME (default ShellyCalendarSync), AWS_REGION (default eu-north-1),
#           TOKEN (generated if the function has none), KEYWORD, TZ_NAME, LOOKAHEAD_HOURS, ALL_DAY_EVENTS,
#           LATITUDE, LONGITUDE, LEAVE_BEFORE_MIN, HEAT_TABLE (see lambda_function.py),
#           NTFY_TOPIC, CHECK_TIME (default 19:00), NTFY_SCHEDULE, NTFY_URL, NTFY_LANGUAGE,
#           HOLIDAYS_COUNTRY (evening reminders)
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then set -a; . ./.env; set +a; fi

FUNCTION_NAME="${FUNCTION_NAME:-ShellyCalendarSync}"
export AWS_REGION="${AWS_REGION:-eu-north-1}"
ROLE_NAME="${FUNCTION_NAME}-role"
RUNTIME="python3.13"
TIMEOUT=25
MEMORY=256

build() {
  rm -rf build function.zip
  # Pure-Python deps, so installing on macOS is fine for the Linux runtime.
  python3 -m pip install --quiet --disable-pip-version-check -r src/lambda/requirements.txt -t build
  cp src/lambda/lambda_function.py build/
  (cd build && zip -qr ../function.zip . -x '*/__pycache__/*')
  echo "built function.zip ($(du -h function.zip | cut -f1))"
}

# Merge settings from the environment into the function's current ones ($1, JSON).
env_json() {
  python3 - "$@" <<'PY'
import json, os, secrets, sys
current = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
for k in ("ICS_URL", "TOKEN", "KEYWORD", "TZ_NAME", "LOOKAHEAD_HOURS", "ALL_DAY_EVENTS",
          "LATITUDE", "LONGITUDE", "LEAVE_BEFORE_MIN", "HEAT_TABLE",
          "NTFY_TOPIC", "CHECK_TIME", "NTFY_SCHEDULE", "NTFY_TEST", "NTFY_URL", "NTFY_LANGUAGE",
          "HOLIDAYS_COUNTRY"):
    if os.environ.get(k):
        current[k] = os.environ[k]
if not current.get("TOKEN"):
    current["TOKEN"] = secrets.token_urlsafe(32)
print(json.dumps({"Variables": current}))
PY
}

save_plug_url() {
  local url token
  url="$(aws lambda get-function-url-config --function-name "$FUNCTION_NAME" \
    --query FunctionUrl --output text)"
  token="$(aws lambda get-function-configuration --function-name "$FUNCTION_NAME" \
    --query Environment.Variables.TOKEN --output text)"
  (umask 077; echo "${url}?token=${token}" > plug-url.txt)
  echo "URL for the plug saved to plug-url.txt (keep it private); bin/deploy-plug.py uploads it with the script"
}

build

if aws lambda get-function --function-name "$FUNCTION_NAME" >/dev/null 2>&1; then
  current="$(aws lambda get-function-configuration --function-name "$FUNCTION_NAME" \
    --query 'Environment.Variables' --output json)"
  if [ "$current" = "null" ]; then current="{}"; fi
  # Settings first, so new code never runs without them.
  aws lambda update-function-configuration --function-name "$FUNCTION_NAME" \
    --timeout "$TIMEOUT" --memory-size "$MEMORY" \
    --environment "$(env_json "$current")" >/dev/null
  aws lambda wait function-updated --function-name "$FUNCTION_NAME"
  aws lambda update-function-code --function-name "$FUNCTION_NAME" \
    --zip-file fileb://function.zip >/dev/null
  aws lambda wait function-updated --function-name "$FUNCTION_NAME"
  echo "updated $FUNCTION_NAME"
  save_plug_url
  exit 0
fi

: "${ICS_URL:?set ICS_URL for the first deploy}"

if ! role_arn="$(aws iam get-role --role-name "$ROLE_NAME" --query Role.Arn --output text 2>/dev/null)"; then
  role_arn="$(aws iam create-role --role-name "$ROLE_NAME" --query Role.Arn --output text \
    --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}')"
  aws iam attach-role-policy --role-name "$ROLE_NAME" \
    --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  echo "created role $ROLE_NAME, waiting for it to propagate..."
  sleep 10
fi

aws lambda create-function --function-name "$FUNCTION_NAME" \
  --runtime "$RUNTIME" --handler lambda_function.lambda_handler \
  --role "$role_arn" --zip-file fileb://function.zip \
  --timeout "$TIMEOUT" --memory-size "$MEMORY" \
  --environment "$(env_json)" >/dev/null
aws lambda wait function-active --function-name "$FUNCTION_NAME"

aws lambda create-function-url-config --function-name "$FUNCTION_NAME" --auth-type NONE >/dev/null
# A public function URL needs both permissions; the second only allows calls made through the URL.
aws lambda add-permission --function-name "$FUNCTION_NAME" \
  --statement-id public-url --action lambda:InvokeFunctionUrl \
  --principal '*' --function-url-auth-type NONE >/dev/null
aws lambda add-permission --function-name "$FUNCTION_NAME" \
  --statement-id public-url-invoke --action lambda:InvokeFunction \
  --principal '*' --invoked-via-function-url >/dev/null

echo "created $FUNCTION_NAME"
save_plug_url
