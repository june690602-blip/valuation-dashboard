#!/usr/bin/env bash
# 자동 수리 연습용 — 주소 하나를 일부러 망가뜨린다(sources.yml의 rehearse).
# 세 job이 각자 새로 내려받은 곳에서 돌아서, 같은 상태를 만들려면 같은 것을 불러야 한다.
set -euo pipefail
sed -i 's#/company/c1010001.aspx#/company/gone.aspx#' src/data/naver.py
git -c user.name=rehearsal -c user.email=rehearsal@localhost commit -qam "연습용으로 망가뜨림"
