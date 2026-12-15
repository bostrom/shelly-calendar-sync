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
#           NTFY_TOPIC, CHECK_TIME (default 19:00), NTFY_URL, NTFY_LANGUAGE, HOLIDAYS_COUNTRY (missing event reminder)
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
          "NTFY_TOPIC", "NTFY_URL", "NTFY_LANGUAGE", "HOLIDAYS_COUNTRY"):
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
  echo "URL for src/shelly/shelly-plug.js saved to plug-url.txt (keep it private)"
}

# Run the missing event check every evening, if NTFY_TOPIC is set.
setup_check() {
  [ -n "${NTFY_TOPIC:-}" ] || return 0
  local name="${FUNCTION_NAME}-check" time="${CHECK_TIME:-19:00}" fn_arn account check_role action
  fn_arn="$(aws lambda get-function-configuration --function-name "$FUNCTION_NAME" --query FunctionArn --output text)"
  account="$(aws sts get-caller-identity --query Account --output text)"
  if ! check_role="$(aws iam get-role --role-name "$name" --query Role.Arn --output text 2>/dev/null)"; then
    check_role="$(aws iam create-role --role-name "$name" --query Role.Arn --output text \
      --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"scheduler.amazonaws.com"},"Action":"sts:AssumeRole","Condition":{"StringEquals":{"aws:SourceAccount":"'"$account"'"}}}]}')"
    echo "created role $name, waiting for it to propagate..."
    sleep 10
  fi
  aws iam put-role-policy --role-name "$name" --policy-name invoke \
    --policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"lambda:InvokeFunction","Resource":"'"$fn_arn"'"}]}'
  action=create-schedule
  if aws scheduler get-schedule --name "$name" >/dev/null 2>&1; then action=update-schedule; fi
  aws scheduler "$action" --name "$name" \
    --schedule-expression "cron($((10#${time#*:})) $((10#${time%:*})) * * ? *)" \
    --schedule-expression-timezone "${TZ_NAME:-Europe/Helsinki}" \
    --flexible-time-window Mode=OFF \
    --target '{"Arn":"'"$fn_arn"'","RoleArn":"'"$check_role"'","Input":"{\"check\":\"tomorrow\"}"}' >/dev/null
  echo "missing event check runs daily at $time"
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
  setup_check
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
setup_check
