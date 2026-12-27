# 길길이 데일리 증시 브리핑 (v3.0 자동화 스타터)

월~토 아침 06:13·06:43·07:23(KST)에 GitHub Actions가 한국 관심 4종목·글로벌 지수·환율·미 국채금리·원자재·크립토 유동성·RSS 헤드라인을 자동 수집하고, **단일 파일 `index.html`**과 `data/latest.json`을 자동으로 갱신하는 개인 증시 대시보드입니다.

---

## 1. 폴더 구조

```text
daily-market-brief/
├── index.html                        # 매일 자동 빌드되는 완성본 (웹 배포 & 단일 파일 열람 겸용)
├── template.html                     # 화면 레이아웃 원본 (__DATA_START__ 마커 포함)
├── data/
│   ├── latest.json                   # 최신 시세 스냅샷
│   └── archive/YYYY-MM-DD.json       # 일자별 히스토리 자동 백업
├── scripts/
│   └── fetch_market.py               # 0토큰 시세·기술지표·거시 판정 엔진 + 선택형 AI 요약
├── .github/workflows/
│   └── daily-update.yml              # 월~토 06:13·06:43·07:23 KST 자동 실행 스케줄
├── requirements.txt
├── CHANGELOG.md
└── README.md
```

---

## 2. 5분 초기 세팅 방법 (GitHub 업로드)

1. GitHub에서 새 저장소를 만듭니다 (예: `daily-market-brief`).
   * **공개 주소로 편하게 쓰려면**: `Public` 선택
   * **나만 보는 비공개로 쓰려면**: `Private` 선택 (아래 4번 Cloudflare 연결 사용)
2. 이 압축 파일 안의 모든 파일(`.github` 폴더 포함!)을 저장소에 업로드(push)합니다.
   * 웹에서 드래그 앤 드롭 업로드 시 숨김 폴더(`.github`)가 빠질 수 있으니, 가급적 Git 또는 GitHub Desktop으로 올리거나 `.github/workflows/daily-update.yml` 파일만 웹에서 직접 추가하세요.
3. 저장소 상단 **`Settings` → `Actions` → `General` → `Workflow permissions`**에서 **`Read and write permissions`** 선택 후 `Save`를 누릅니다.
4. 상단 **`Actions`** 탭 → **`Daily Market Brief Auto Update`** → **`Run workflow`** 버튼을 눌러 첫 실행이 초록색 체크로 끝나는지 확인합니다.

---

## 3. 웹 주소로 열어보기 (공개 vs 비공개)

### A. 공개 주소 (가장 간단 · 1분 컷 · `Public` 저장소)
* 저장소 **`Settings` → `Pages`** → Source: `Deploy from a branch`, Branch: `main` / `/ (root)` 선택 후 `Save`.
* 1~2분 뒤 `https://<본인아이디>.github.io/daily-market-brief/` 주소로 PC·모바일에서 바로 접속됩니다.
* ※ 시드, 원금 안전선, 종목별 목표가/손절가, 투자 메모는 **내 기기 브라우저(`localStorage`)에만 저장**되므로 공개 페이지라도 남에게 절대 보이지 않습니다.

### B. 완전 비공개 주소 (무료 · `Private` 저장소 + Cloudflare Pages)
1. [Cloudflare Dashboard](https://dash.cloudflare.com) 로그인 → **Workers & Pages** → **Create** → **Pages** → **Connect to Git**으로 `Private` 저장소 연결 (Build command 비움, Output directory `/`).
2. Cloudflare **Zero Trust → Access → Applications**에서 생성된 Pages 도메인에 본인 이메일 인증(One-Time PIN) 정책을 걸면, URL을 알아도 본인 이메일 외에는 열리지 않습니다.

---

## 4. [선택] AI 모닝 요약 켜기 & 과금 0원 안전장치

* **키를 안 넣어도 100% 정상 동작합니다.** (`0토큰 룰 엔진`이 자동으로 거시 단계·종목 4조건·모닝 노트를 작성)
* AI 3~5줄 모닝 요약까지 켜고 싶다면:
  1. [Google AI Studio](https://aistudio.google.com/apikey)에서 **결제 카드 등록 없이** 무료 API 키 발급.
  2. GitHub 저장소 **`Settings` → `Secrets and variables` → `Actions` → `New repository secret`** 클릭.
  3. Name: `GEMINI_API_KEY`, Value: 발급받은 키 입력 후 저장.
* **과금 안전 체크**:
  * Google Cloud 결제 계정을 연결해 유료(Tier 1)로 전환하지 않은 무료 키는 **절대 자동 결제되지 않습니다.** 한도 초과 시 `429` 에러만 발생하며, 본 스크립트는 에러가 나면 즉시 0토큰 룰 요약으로 폴백합니다.
  * 하루 두 번 정도만 호출하므로 무료 한도 대비 사용량이 극히 적습니다.

---

## 5. 로컬 PC에서 직접 실행해 보기

```bash
pip install -r requirements.txt
python scripts/fetch_market.py
```
실행 후 `index.html`을 더블클릭하면 최신 시세가 박힌 단일 파일로 바로 열립니다.
