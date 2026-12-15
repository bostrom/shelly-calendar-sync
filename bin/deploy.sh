#!/usr/bin/env bash
# Build the Lambda zip and create or update the function with the AWS CLI.
#
# First deploy (creates IAM role, function and public function URL):
#   ICS_URL='https://calendar.google.com/calendar/ical/.../basic.ics' bin/deploy.sh
# Later deploys (code only; env vars are kept unless ICS_URL/KEYWORD/... are set):
#   bin/deploy.sh
#
# Optional: FUNCTION_NAME (default shelly-calendar-sync), AWS_REGION (default eu-north-1),
#           TOKEN (generated on first deploy if unset), KEYWORD, TZ_NAME, LOOKAHEAD_HOURS, ALL_DAY_EVENTS
set -euo pipefail

FUNCTION_NAME="${FUNCTION_NAME:-shelly-calendar-sync}"
export AWS_REGION="${AWS_REGION:-eu-north-1}"
ROLE_NAME="${FUNCTION_NAME}-role"
RUNTIME="python3.13"
cd "$(dirname "$0")/.."

build() {
  rm -rf build function.zip
  # Pure-Python deps, so installing on macOS is fine for the Linux runtime.
  python3 -m pip install --quiet -r src/lambda/requirements.txt -t build
  cp src/lambda/lambda_function.py build/
  (cd build && zip -qr ../function.zip . -x '*/__pycache__/*')
  echo "built function.zip ($(du -h function.zip | cut -f1))"
}

env_json() {
  python3 - "$@" <<'PY'
import json, os, sys
current = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
for k in ("ICS_URL", "TOKEN", "KEYWORD", "TZ_NAME", "LOOKAHEAD_HOURS", "ALL_DAY_EVENTS"):
    if os.environ.get(k):
        current[k] = os.environ[k]
print(json.dumps({"Variables": current}))
PY
}

build

if aws lambda get-function --function-name "$FUNCTION_NAME" >/dev/null 2>&1; then
  aws lambda update-function-code --function-name "$FUNCTION_NAME" \
    --zip-file fileb://function.zip >/dev/null
  aws lambda wait function-updated --function-name "$FUNCTION_NAME"
  current="$(aws lambda get-function-configuration --function-name "$FUNCTION_NAME" \
    --query 'Environment.Variables' --output json)"
  [ "$current" = "null" ] && current="{}"
  aws lambda update-function-configuration --function-name "$FUNCTION_NAME" \
    --environment "$(env_json "$current")" >/dev/null
  aws lambda wait function-updated --function-name "$FUNCTION_NAME"
  echo "updated $FUNCTION_NAME"
  exit 0
fi

: "${ICS_URL:?set ICS_URL for the first deploy}"
export TOKEN="${TOKEN:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')}"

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
  --timeout 25 --memory-size 256 \
  --environment "$(env_json)" >/dev/null
aws lambda wait function-active --function-name "$FUNCTION_NAME"

url="$(aws lambda create-function-url-config --function-name "$FUNCTION_NAME" \
  --auth-type NONE --query FunctionUrl --output text)"
aws lambda add-permission --function-name "$FUNCTION_NAME" \
  --statement-id public-url --action lambda:InvokeFunctionUrl \
  --principal '*' --function-url-auth-type NONE >/dev/null
# Newer function URLs also need InvokeFunction, limited to calls that come through the URL.
aws lambda add-permission --function-name "$FUNCTION_NAME" \
  --statement-id public-url-invoke --action lambda:InvokeFunction \
  --principal '*' --invoked-via-function-url >/dev/null 2>&1 \
  || echo "note: could not add InvokeFunction permission (older AWS CLI?); if the URL returns 403 Forbidden, update the CLI and rerun this step"

echo
echo "created $FUNCTION_NAME"
echo "Put this in src/shelly/shelly-plug.js as URL (keep it private):"
echo "  ${url}?token=${TOKEN}"
