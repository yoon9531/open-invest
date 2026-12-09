#!/usr/bin/env bash
# 가상 계좌 하루 처리(예약 실행용). 실제 주문은 나가지 않는다.
# 계좌 상태는 paper-state 브랜치의 paper.sql 에 보관한다. 매번 새 환경에서 돌아도 이어진다.
#   1) paper-state 브랜치에서 상태를 되살린다  2) 시세를 받고 새로 확정된 날을 처리한다
#   3) 상태, 요약, 대시보드(dashboard.html), 주간 리포트(reports/)를 paper-state 브랜치에 커밋하고 올린다
# 시세 파일(data/)은 올리지 않는다.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
BRANCH=paper-state
WT=$(mktemp -d)
trap 'git worktree remove --force "$WT" 2>/dev/null || true' EXIT

rm -rf state
if git fetch -q origin "$BRANCH" 2>/dev/null; then
  git worktree add -q --detach "$WT" FETCH_HEAD
  "$PY" -m open_invest.runner import --file "$WT/paper.sql"
else
  echo "paper-state 브랜치가 없다. 새 계좌로 시작한다."
  git worktree add -q --detach "$WT"
  git -C "$WT" checkout -q --orphan "$BRANCH"
  git -C "$WT" rm -rqf .
fi

"$PY" -m open_invest.runner run --update "$@"
"$PY" -m open_invest.runner export --file "$WT/paper.sql"
"$PY" -m open_invest.runner status | tee "$WT/status.txt"
"$PY" -m open_invest.runner dashboard --file "$WT/dashboard.html"
"$PY" -m open_invest.runner report --file "$WT/reports"  # 이번 주 주간 리포트. 금요일 마감분까지 같은 파일을 덮어쓴다

git -C "$WT" add paper.sql status.txt dashboard.html reports
if git -C "$WT" diff --cached --quiet; then
  echo "바뀐 것이 없어 올리지 않는다."
else
  git -C "$WT" commit -q -m "가상 계좌 $("$PY" -c "import sqlite3;print(sqlite3.connect('state/paper.db').execute(\"select max(date) from equity\").fetchone()[0])")"
  git -C "$WT" push -q origin "HEAD:refs/heads/$BRANCH"
  echo "paper-state 브랜치에 올렸다."
fi
