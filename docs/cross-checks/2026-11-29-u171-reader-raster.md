# u171 Step7 부분 검수와 OG 유지보수 교차 확인

2026-11-29. 최종 판단은 **OG 폰트·기하 수리 통과, 독자 viewport 수용 보류**다. `dev-investo`의 별도 QA가 코드 전체·오래된 코드 실패 재현·워크플로 보존·Linux 실물 PNG·정확한 CI를 확인했다. 잔여 C/H/M/L0은 이 수리 범위에 해당하며 u171 전체 완료 판정이 아니다.

| 계약 | 근거 | 판정 |
| --- | --- | --- |
| AC-171.1 같은 terminal 상태 | 실제6파일 hash/봉인 Markdown 동일 재생, native owner 표면 준비 |부분 확인; 전체 상태 행렬 남음 |
| AC-171.2 자산 근거 | 합성 직접 영향·E1 양성과 stale 행 제거, 기존 회귀 |부분 확인; related/uncertain/price-only 전체 행렬 남음 |
| AC-171.3 알림 | terminal DTO 동일성·기존 notifier 회귀 |부분 확인; partial/whole-event 추가 native 증거 남음 |
| AC-171.4 archive 무결성 | missing/tampered/Markdown mismatch 닫힌 실패 처리 |부분 확인; unknown/removed 전체 표면 남음 |
| AC-171.5·7·8 자산/legacy/경계 | 기존 reader/notifier185검사, Linux full CI |회귀 통과; 새 native 수용을 대체하지 않음 |
| AC-171.6 실제 첫 화면 | HTML10종과 최종 CSS hash·빌드만 확보, 브라우저 unavailable |미검증: screenshot0/viewport0 |
| 한글 OG 수리 |11172음절/선택 index/서로 다른 RGBA, 두 CI PNG byte 동일·직접 관찰 |통과: 한글 깨짐·면책 겹침0 |
| 운영 scope |378bccee 기반3파일/애플리케이션1개, private 최신2fontdelta |통과: 다른 코드·DART 설정·repo9변수·빈env 보존 |

공개 CI8230PASS/1skip와 운영 CI7592PASS/1skip, Node각39·정적·정책·strictdocs PASS. 새2geometry회귀는 구 코드2실패를 재현한다. 로컬 Darwin Fontconfig 한계와 주말 fixture의 주간 제외를 명시했다. sourceHTTP/model/수동 생성·게시·알림0, repo변수 쓰기는 검수된 OG 코드 핀1개다. human0/12·v3예약0·전환 미실시다.

[검증과 변경 상세](../sessions/2026-11-29-u171-reader-raster.md) · [증거](../../aidlc-docs/construction/event-v3-acceptance-20261028/reader-viewport-20261126/evidence.json)
