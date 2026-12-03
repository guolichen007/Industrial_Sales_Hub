#!/usr/bin/env bash
# R02 P5：ish-cloud-ctl restore 退出清理 trap 实测（隔离沙箱：桩 docker/curl，不触碰真实容器）
# 场景：success(DONE) / precheck 失败(FAILED_PRECHECK) / 已回退(ROLLED_BACK) / 回退失败(ROLLBACK_FAILED) /
#       切换中被 SIGTERM（RUNNING+SWITCH）/ 切换前被 SIGTERM（RUNNING+STAGE_DB）/ SIGINT
# 断言：可安全时一定尝试 `start api`；不安全时一定不启动；ctl 退出码符合约定。
set -uo pipefail
CTL_SRC="${1:?ish-cloud-ctl 路径}"
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
PASS=0; FAIL=0
ok() { echo "PASS $*"; PASS=$((PASS+1)); }
bad() { echo "FAIL $*"; FAIL=$((FAIL+1)); }

setup_sandbox() {
  local S="$WORK/$1"; rm -rf "$S"; mkdir -p "$S/bin" "$S/etc/ish/t1" "$S/srv/ish/t1/current/infra/cloud" "$S/vdata/ops"
  echo 'DJANGO_ALLOWED_HOSTS=example.test' > "$S/etc/ish/t1/app.env"
  touch "$S/srv/ish/t1/current/infra/cloud/compose.cloud.yml"
  # 桩 docker：记录调用；`compose ... run ... ish_restore` 按场景写恢复日志并按需阻塞/退出
  cat > "$S/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$SANDBOX/calls.log"
if [[ "$*" == *" run "*"ish_restore"* ]]; then
  J="$SANDBOX/vdata/ops/restore-1.json"
  case "$SCENARIO" in
    done)      echo '{"state":"DONE","phase":"DONE"}' > "$J"; exit 0 ;;
    precheck)  echo '{"state":"FAILED_PRECHECK","phase":"VERIFY"}' > "$J"; exit 1 ;;
    rolled)    echo '{"state":"ROLLED_BACK","phase":"ROLLBACK"}' > "$J"; exit 1 ;;
    rbfail)    echo '{"state":"ROLLBACK_FAILED","phase":"ROLLBACK"}' > "$J"; exit 1 ;;
    term_switch) echo '{"state":"RUNNING","phase":"SWITCH"}' > "$J"; touch "$SANDBOX/ready"; sleep 30; exit 0 ;;
    term_stage)  echo '{"state":"RUNNING","phase":"STAGE_DB"}' > "$J"; touch "$SANDBOX/ready"; sleep 30; exit 0 ;;
  esac
fi
if [[ "$*" == *" exec "*"urllib"* ]]; then echo '{"status":"ok"}'; exit 0; fi   # api_healthz
exit 0
EOF
  chmod +x "$S/bin/docker"
  printf '#!/usr/bin/env bash\nexit 0\n' > "$S/bin/curl"; chmod +x "$S/bin/curl"
  # ctl 沙箱副本：路径改写到沙箱、跳过 root 检查
  sed -e "s#/srv/ish/#$S/srv/ish/#g" -e "s#/etc/ish/#$S/etc/ish/#g" \
      -e "s#VDATA=\"/var/lib/docker/volumes/ish-\${INST}_appdata/_data\"#VDATA=\"$S/vdata\"#" \
      -e '/^\[\[ \$EUID -eq 0 \]\]/d' \
      -e 's#for _ in $(seq 1 60); do api_healthz#for _ in 1; do api_healthz#' \
      "$CTL_SRC" > "$S/ctl"; chmod +x "$S/ctl"
  echo "$S"
}

run_case() {  # name scenario expect_start(yes/no) expect_rc
  local name=$1 sc=$2 want_start=$3 want_rc=$4 S rc started
  S=$(setup_sandbox "${name%% *}")
  SANDBOX="$S" SCENARIO="$sc" PATH="$S/bin:$PATH" "$S/ctl" t1 restore /backups/x >"$S/out.log" 2>&1; rc=$?
  grep -q " start api" "$S/calls.log" 2>/dev/null && started=yes || started=no
  [[ "$started" == "$want_start" && "$rc" == "$want_rc" ]] && ok "$name（state→start=$started rc=$rc）" || { bad "$name（期望 start=$want_start rc=$want_rc，实际 start=$started rc=$rc）"; sed 's/^/    /' "$S/out.log" | tail -5; }
}

run_signal_case() {  # name scenario signal expect_start expect_rc
  local name=$1 sc=$2 sig=$3 want_start=$4 want_rc=$5 S pid rc started
  S=$(setup_sandbox "${name%% *}")
  # 非交互 shell 的后台作业会忽略 SIGINT（bash 规则），而真实 Ctrl-C 时 ctl 是前台进程；
  # 用 python 包装把 SIGINT 处理恢复为默认后 exec，使 kill -INT 与终端 Ctrl-C 行为一致
  SANDBOX="$S" SCENARIO="$sc" PATH="$S/bin:$PATH" setsid python3 -c 'import os,signal,sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.argv[1], sys.argv[1:])' "$S/ctl" t1 restore /backups/x >"$S/out.log" 2>&1 &
  pid=$!
  for _ in $(seq 1 50); do [[ -f "$S/ready" ]] && break; sleep 0.1; done
  kill -s "$sig" "$pid"; wait "$pid"; rc=$?
  pkill -f "sleep 30" 2>/dev/null || true
  grep -q " start api" "$S/calls.log" 2>/dev/null && started=yes || started=no
  [[ "$started" == "$want_start" && "$rc" == "$want_rc" ]] && ok "$name（$sig → start=$started rc=$rc）" || { bad "$name（期望 start=$want_start rc=$want_rc，实际 start=$started rc=$rc）"; sed 's/^/    /' "$S/out.log" | tail -5; }
}

run_case "R1 成功 DONE → 启动 api" done yes 0
run_case "R2 预检失败 FAILED_PRECHECK → 启动 api" precheck yes 1
run_case "R3 失败已回退 ROLLED_BACK → 启动 api" rolled yes 1
run_case "R4 回退失败 ROLLBACK_FAILED → 保持停止" rbfail no 1
run_signal_case "R5 切换前 SIGTERM（STAGE_DB）→ 启动 api" term_stage TERM yes 143
run_signal_case "R6 切换中 SIGTERM（SWITCH）→ 保持停止" term_switch TERM no 143
run_signal_case "R7 切换前 SIGINT → 启动 api" term_stage INT yes 130
echo "RESULT $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
