# 게임 버그 제보 라우팅 에이전트 (`game-bug-report-router`)

PC 싱글 플레이 액션 RPG **"잿빛 항로"**(가상 프로젝트)의 플레이어 버그 제보를 자동으로 분류하고, 범주별 QA 가이드에 맞춰 **증상 하나에 이슈 하나**를 생성하는 라우팅 에이전트입니다.

애매하거나 버그가 아닌 제보는 억지로 처리하지 않고 후보 범주와 함께 담당자에게 넘기며, QA 담당자가 웹 이슈 트래커 화면에서 검토한 뒤 버튼 한 번으로 GitHub Issues에 등록할 수 있습니다.

> 전체 설계 근거, 평가셋 구성, 실패 사례 분석, 회고는 **[REPORT.md](REPORT.md)** 에 정리되어 있습니다.

## 데모 화면

![증상이 둘인 제보를 이슈 두 개로 나눈 화면](docs/demo_two_issues.png)

## 아키텍처

```mermaid
flowchart LR
    A[버그 제보] --> B[classify<br/>규칙 / LLM / Decisions]
    B --> C{gate<br/>넘길지 판정}
    C -- OTHER / 정할 수 없음 / 낮은 확신도 --> D[handoff<br/>담당자 확인]
    C -- 처리 --> E[handle<br/>범주별 가이드만 주입<br/>증상 2개 시 병렬 분할]
    D --> F[QA 웹 화면 + SQLite]
    E --> F
    F -- 사람 검토 후 클릭 --> G[register<br/>GitHub Issues 멱등 등록]
```

## 핵심 성과 (Holdout 검증)

라우터를 고칠 때 보지 않은 holdout(25건)과 복수 증상 보충셋(4건)을, 설정을 확정한 뒤 한 번만 평가했습니다. 다만 규칙의 빈틈을 메울 때 holdout까지 쓴 에이전트의 의견을 받아, 규칙에 영향이 조금 들어갔을 수 있습니다([REPORT.md](REPORT.md)의 한계 참고).

확정한 파일의 해시는 [runs/frozen_before_holdout.txt](runs/frozen_before_holdout.txt)에 있고 커밋 `c6e50f2`와 일치합니다. 그 뒤에는 이슈 본문의 표 형식과 평가 코드의 예외 처리와 평가셋 선택지만 바꿨고, 라우터와 프롬프트는 그대로입니다.

| 라우터 | holdout 정확도 | holdout macro F1 | holdout 처리/넘김 | 복수 증상 (4건) | 건당 시간 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 키워드 규칙 | 0.400 | 0.309 | 0.560 | 0/4 | ~0초 |
| Decisions API (`gpt-6-luna`) | 0.880 | 0.886 | 0.880 | 3/4 | 0.3~0.4초 |
| **LLM (`gpt-6-luna`, 채택)** | **1.000** | **1.000** | **0.960** | **4/4** | 약 2초 |

- **범주별 처리 결과 채점:** holdout 16건 중 15건 전체 통과(95/96 조건 충족), 복수 증상 4건 전원 통과(28/28 조건 충족).
- **채점기 타당성 검증 (`--check`):** 모범 답안 83/83 통과, 의도적 오답 83/83 탈락 확인.

## 주요 엔지니어링 포인트

- **게임 QA 도메인 기반 범주·가이드 설계:** 크래시(`Logs` 파일·무결성 검사), 성능(30fps 기준·첫 실행 10분 셰이더 스터터링), 표현(UI 크기 100%·스크린샷/오디오 분기), 게임플레이(`AshenRoute/Saves`·자동 저장 5개)별로 필요한 가이드 장과 출력 스키마만 주입합니다.
- **LLM 확신도 과신 문제 해결:** 애매한 제보에도 LLM이 0.97 확신도를 적는 문제를 조정용 평가셋으로 확인하고, `undecided` + `alt` 후보 필드를 구조화해 정확도를 `0.840 → 1.000`으로 끌어올렸습니다. 최종 버전은 실행에 따라 0.960~1.000입니다.
- **코드와 LLM의 역할 분리:** 증상 탐지는 LLM이, 주/부 증상 우선순위 정렬(`CRASH > GAMEPLAY > PERFORMANCE > PRESENTATION`)과 이슈 개수 검증은 코드가 담당합니다.
- **안전한 외부 연동 및 영구 저장:**
  - `SQLite`로 접수 이력과 등록 진행 상태를 영구 저장합니다.
  - 스크린샷과 동영상을 첨부해 화면에서 바로 봅니다. 파일은 내용으로 형식을 검사해 이 PC에만 저장하고, AI나 GitHub에는 보내지 않습니다([test_uploads.py](test_uploads.py)).
  - AI의 분류가 틀렸으면 담당자가 고칠 수 있고, 고친 범주에 맞춰 이슈를 다시 만듭니다. 처음 분류는 남겨 비교하고 되돌릴 수 있습니다([test_route.py](test_route.py)).
  - QA가 확인하거나 고친 분류를 모아 실제 정확도를 보여 주고, 평가셋 형식의 CSV로 내보냅니다([test_review.py](test_review.py)).
  - 담당자가 QA 코멘트를 남기면 등록할 때 이슈 본문에 함께 들어갑니다([test_comments.py](test_comments.py)).
  - GitHub 등록은 **사람 승인 후** 실행되며, 중간 실패 시 이미 만든 이슈를 중복 생성하지 않고 남은 단계만 이어서 완료합니다. 이슈를 만들 때마다 기록을 저장하고, 다른 저장소로는 이어서 등록하지 못하게 막습니다([test_register.py](test_register.py)로 전 단계 실패 주입 검증).
  - 제보 원문의 `@멘션`·`#번호`를 무력화하고, 로컬호스트·커스텀 헤더 검증으로 외부 사이트의 무단 요청을 차단합니다.

## 빠른 실행

```bash
pip install -r requirements.txt
# 환경 변수 OPENAI_API_KEY 설정 후
python app.py                                # QA 웹 화면 (http://127.0.0.1:8531)
python evaluate.py rule llm decision         # 라우터 평가 (조정용)
python evaluate.py llm --set evalset_real    # 분류 현황에서 받은 CSV를 data/에 두고 평가
python evaluate_results.py                   # 범주별 처리 결과 채점 (조정용)
python evaluate_results.py --check           # 채점기 타당성 점검
python test_register.py                      # GitHub 등록 멱등성·실패 복구 테스트
python test_uploads.py                       # 첨부 파일 테스트
python test_route.py                         # 분류 고치기 테스트
python test_review.py                        # 분류 현황·내보내기 테스트
python test_comments.py                      # QA 코멘트 테스트
```

GitHub 이슈 등록은 선택 기능입니다. `gh auth login` 후 환경 변수 `GITHUB_REPO=소유자/저장소`를 설정하면 활성화됩니다.

## 프로젝트 구조

```text
.
├── agent.py              # 라우터(규칙/LLM/Decisions), 게이트, 범주별 이슈 생성 그래프
├── app.py                # FastAPI 서버 + SQLite 영구 저장
├── web/index.html        # QA 이슈 트래커 웹 화면 (필터·상세·가이드 확인·등록)
├── register.py           # GitHub Issues 멱등 등록 및 멘션 무력화
├── test_register.py      # 등록 모듈 전 단계 실패 주입 테스트
├── uploads.py            # 첨부 파일 형식·크기 규칙
├── test_uploads.py       # 첨부 저장·보기·삭제 테스트
├── test_route.py         # 분류 고치기·되돌리기 테스트
├── review.py             # QA가 확인한 분류 집계와 평가셋 내보내기
├── test_review.py        # 분류 현황 테스트
├── test_comments.py      # QA 코멘트 저장·삭제·등록 본문 테스트
├── evaluate.py           # 라우터 분류 및 처리/넘김 평가
├── evaluate_results.py   # 범주별 처리 결과 채점 및 채점기 검증
├── DESIGN.md             # 범주 설계 및 분류·우선순위 규칙 (프롬프트 단일 원본)
├── data/
│   ├── guide.md          # 범주별 처리 가이드 (0~4장)
│   ├── evalset.csv       # 메인 평가셋 50건 (dev 25 / holdout 25)
│   └── evalset_sub.csv   # 복수 증상 보충 평가셋 8건 (dev 4 / holdout 4)
├── docs/                 # 데모 화면 캡처
├── runs/                 # 평가 실행 로그 및 holdout 동결 해시 기록
├── REVIEW.md             # 평가셋 정답 검토표
├── REVIEW_SUB.md         # 복수 증상 평가셋 정답 검토표
├── requirements.txt      # 패키지 목록
└── REPORT.md             # 상세 프로젝트 보고서
```
