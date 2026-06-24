#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-https://videoapi.3737.cc.cd}"
API_KEY="${API_KEY:-}"
MODE="${1:-smoke}"

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

http_status() {
  local url="$1"
  curl -sS -o /dev/null -w "%{http_code}" "$url"
}

curl_json() {
  local method="$1"
  local url="$2"
  local body="${3:-}"
  local args=(-sS -X "$method" "$url")

  if [[ -n "$API_KEY" ]]; then
    args+=(-H "x-api-key: $API_KEY")
  fi

  if [[ -n "$body" ]]; then
    args+=(-H "Content-Type: application/json" -d "$body")
  fi

  curl "${args[@]}"
}

assert_json_status_200() {
  local json="$1"
  local name="$2"
  local status

  status="$(jq -r '.status // empty' <<<"$json")"
  if [[ "$status" != "200" ]]; then
    echo "FAIL: $name expected JSON status=200, got: ${status:-empty}" >&2
    echo "$json" | jq . >&2
    exit 1
  fi

  echo "PASS: $name"
}

smoke_test() {
  echo "Base URL: $BASE_URL"

  local docs_code
  docs_code="$(http_status "$BASE_URL/docs")"
  if [[ "$docs_code" != "200" ]]; then
    echo "FAIL: /docs expected HTTP 200, got $docs_code" >&2
    exit 1
  fi
  echo "PASS: /docs HTTP 200"

  local openapi
  openapi="$(curl_json GET "$BASE_URL/openapi.json")"
  local title
  title="$(jq -r '.info.title // empty' <<<"$openapi")"
  if [[ "$title" != "MoneyPrinterTurbo" ]]; then
    echo "FAIL: /openapi.json unexpected title: ${title:-empty}" >&2
    exit 1
  fi
  echo "PASS: /openapi.json title=$title"

  local tasks
  tasks="$(curl_json GET "$BASE_URL/api/v1/tasks?page=1&page_size=1")"
  assert_json_status_200 "$tasks" "GET /api/v1/tasks"

  local materials
  materials="$(curl_json GET "$BASE_URL/api/v1/video_materials")"
  assert_json_status_200 "$materials" "GET /api/v1/video_materials"

  echo "Smoke test completed."
}

video_test() {
  smoke_test

  local request_id
  request_id="public-api-video-$(date +%Y%m%d%H%M%S)"

  local payload
  payload='{
    "video_subject": "收小麦",
    "video_script": "金色麦田里，联合收割机正在收割成熟的小麦，麦浪在阳光下起伏。",
    "video_terms": "收割小麦，联合收割机，金色麦田",
    "video_negative_terms": "苹果，摘花，玉米，果园，宝马，奔驰",
    "video_source": "pexels",
    "video_aspect": "9:16",
    "video_concat_mode": "random",
    "video_clip_duration": 4,
    "video_count": 1,
    "voice_name": "zh-CN-XiaoxiaoNeural-Female",
    "subtitle_enabled": true,
    "bgm_type": "none"
  }'

  local create_response
  local create_args=(
    -sS
    -X POST
    "$BASE_URL/api/v1/videos"
    -H "Content-Type: application/json"
    -H "x-task-id: $request_id"
    -d "$payload"
  )

  if [[ -n "$API_KEY" ]]; then
    create_args+=(-H "x-api-key: $API_KEY")
  fi

  create_response="$(curl "${create_args[@]}")"

  assert_json_status_200 "$create_response" "POST /api/v1/videos"

  local task_id
  task_id="$(jq -r '.data.task_id // empty' <<<"$create_response")"
  if [[ -z "$task_id" || "$task_id" == "null" ]]; then
    echo "FAIL: create response did not include data.task_id" >&2
    echo "$create_response" | jq . >&2
    exit 1
  fi

  echo "Task ID: $task_id"
  echo "Request ID: $request_id"

  local attempt response state progress video_url
  for attempt in $(seq 1 80); do
    sleep 15
    response="$(curl_json GET "$BASE_URL/api/v1/tasks/$task_id")"
    assert_json_status_200 "$response" "GET /api/v1/tasks/$task_id"

    state="$(jq -r '.data.state // empty' <<<"$response")"
    progress="$(jq -r '.data.progress // 0' <<<"$response")"
    echo "Poll $attempt: state=${state:-empty}, progress=$progress"

    if [[ "$state" == "1" ]]; then
      video_url="$(jq -r '.data.videos[0] // .data.combined_videos[0] // empty' <<<"$response")"
      if [[ -z "$video_url" ]]; then
        echo "FAIL: task completed but no video URL returned" >&2
        echo "$response" | jq . >&2
        exit 1
      fi

      if [[ "$video_url" != "$BASE_URL"/tasks/* ]]; then
        echo "FAIL: video URL does not use public endpoint: $video_url" >&2
        exit 1
      fi

      echo "PASS: video task completed"
      echo "Video URL: $video_url"
      return 0
    fi

    if [[ "$state" == "-1" ]]; then
      echo "FAIL: video task failed" >&2
      echo "$response" | jq . >&2
      exit 1
    fi
  done

  echo "FAIL: video task did not complete before timeout" >&2
  exit 1
}

require_command curl
require_command jq

case "$MODE" in
  smoke)
    smoke_test
    ;;
  video)
    video_test
    ;;
  *)
    echo "Usage: $0 [smoke|video]" >&2
    echo "Optional env: BASE_URL=$BASE_URL API_KEY=<api-key-if-enabled>" >&2
    exit 1
    ;;
esac
