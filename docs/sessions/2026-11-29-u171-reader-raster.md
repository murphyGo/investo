# u171 독자 표면 준비와 한글 OG 운영 수리

2026-11-26 시작, 2026-11-29 전달. 사용자의 u171–u173/u184–u186 계속 진행 지시와 기존 개발·전달 범위를 이어 수행했다. `dev-investo`를 적용하고, 공유 dirty 작업은 보존한 채 격리 checkout에서 구현·독립 검수했다.

## 결과

실제 비게시45143245424의6개 입력 hash를 검증하고 기존 finalizer로 봉인 Markdown을 동일하게 재생했다. 이 자료는 source_limited/단신1/상세0이며 DART 기사 양성이나 새 실제 표본이 아니다. 실제 수집 실패 사유는 캡처에서 생략되어 그 귀속까지 복원했다고 주장하지 않는다.

기존 owner로 본문·DTO·홈·시장 index·주간·월간·관심자산·시각 자료를 준비했다. normal/quiet/source_limited3종은 명시적 합성 fixture다. normal과quiet는 주말이므로 기존 평일 주간 요약의 양성으로 세지 않는다. 누락 sidecar·변조·Markdown hash mismatch의 닫힌 실패 처리와 stale asset 행 제거를 확인했다. 실제 MkDocs strict build6.46초, 최종 HTML10선택의 hash와 로컬 자산을 결속했다. 누락 로컬 이미지0/H1각1은 구조 확인이며 viewport 수용이 아니다.

브라우저 연결 host가 없어 실제390×844/1440×900 light/dark 측정·스크린샷은0이다. 네 iframe 검수 화면과 로컬 서버는 준비됐지만 측정 JS는 실행하지 않았다. Step7/AC-171.6을 열어두며 빌드·HTTP200·OG PNG 확인으로 대체하지 않는다.

## 확인된 결함과 변경

이미 공개된 OG PNG와 기존 렌더 환경에서 한글 missing-glyph를 확인했다. Cairo 설치에 fontconfig/fonts-noto-cjk를 추가하고 RUNNER_TEMP에 Noto Sans KR→Noto Sans CJK KR alias를 둔다. 모델 접근 전에 선택된 font family/file/index,11172개 한글 음절, 서로 다른 두 단어의 비어 있지 않은 RGBA를 검사한다. frozen 환경과 인증 복원 순서는 유지한다. 로컬 Darwin Cairo의 Fontconfig alias만으로는 해결되지 않아 Linux CI를 환경 수리의 근거로 사용했다.

한글이 읽히자 기존 세번째 요약과 면책의 겹침이 드러났다. OG의 본문24px·행간32px·시장간120px·면책 baseline578로 조정했다.1200×630/44자2행/텍스트·스타일·출처·메타데이터 계약을 유지하며 새2개 긴 한글 회귀는 구 코드에서2건 실패, 수정 후11건 통과했다. 독립35검사와 AST/텍스트 불변 확인도 통과했다.

공개 source e4883eca와 운영 baseline378bccee 위의 독립 수정본4fd7d4ac를 분리했다. 운영 application diff는 og_card.py1개뿐이고 test/CI를 합쳐3파일이며 나머지 tree는 baseline과 동일하다. 최신 preview/preparation 코드를 운영에 함께 올리지 않았다.

## 검증과 운영 반영

| 대상 | 정확한 코드 / 실행 | 결과 |
| --- | --- | --- |
| 공개 전달본 | e4883eca / [46243640753](https://github.com/murphyGo/investo/actions/runs/46243640753) |8230PASS/1skip/812.80초, Node39, Ruff/format881, mypy372, 정책·strictdocs9.27초 PASS |
| 운영 전용 수정본 |4fd7d4ac / [46243642537](https://github.com/murphyGo/investo/actions/runs/46243642537) |7592PASS/1skip/630.73초, Node39, 정적·정책·strictdocs5.79초 PASS |
| Linux 폰트·그림 | 두 실행의1일 artifact |11172음절·서로 다른 픽셀·한글 표시 정상. 새 합성 layout SVG/PNG가 양쪽 byte 동일, 면책 겹침·프레임 잘림0 |
| 독립 QA | 코드·워크플로·실물 PNG·CI 확인 |잔여 C/H/M/L0; 기존 reader/notifier185검사는 native 전체 수용을 대신하지 않음 |

비공개 최신 e168acd8의 DART complete-trust 변경을 보존한84c55ed2를 적용했다. 실제 활성 daily-briefing/event-preview2파일에서 폰트 설치·검증만 바뀌며 새 단계를 제거하면 최신 원본 bytes2/2와 동일하다. REVIEWED_CODE_SHA만378bccee→4fd7d4ac로 변경하고 repo변수 나머지9개·빈 environment변수를 readback했다. 다른 작업이 갱신한 DART preview/preparation46b943db와 qualification6ac349fe를 보존했다.

수동 생성·게시·알림·sourceHTTP·모델·ledger/cursor 쓰기는0이다. 기존 예약 실행이 다음에 이미지를 만들 때 이 수리가 적용된다. 현재 저장된 공개 PNG가 이미 교체됐다고 주장하지 않는다. 코드 핀 복원은378bccee이며 private 폰트 변경을 되돌릴 때 이후 타 작업 변경을 보존한다.

## 미완료와 인계

u171은7/8, Step7/AC-171.6 미완료다. 실제 viewport 외에2사건 중1제거·quiet/allremoved 전체 표면·related/uncertain/price-only·unknown history·partial native Telegram 등 새 표본 행렬의 빈칸은 남는다. human0/12·진짜 v3 예약수용0·전환 미실시를 유지한다. 상위 u172/u173/u184의 남은 source/상세 기사·성능·운영·cleanup 수용은 별도다.

[증거](../../aidlc-docs/construction/event-v3-acceptance-20261028/reader-viewport-20261126/evidence.json) · [인계](../../aidlc-docs/construction/event-v3-acceptance-20261028/reader-viewport-20261126/handoff.json) · [교차 검수](../cross-checks/2026-11-29-u171-reader-raster.md)
