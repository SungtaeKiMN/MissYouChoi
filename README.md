# Since 2026.09.28 13:52 KST

2026-09-28(월) 오후 1:52 이후 경과 시간, 감성 배경 슬라이드쇼, 특정 X(트위터) 계정의 누적 글 수 및 최신 글 1개를 표시하는 정적 웹사이트입니다.

## 폴더 구조

```
since-20260928-site/
├── .github/
│   └── workflows/
│       └── update-x.yml   # 1시간마다 X 글 자동 수집 및 누적 저장
├── images/                # 배경으로 쓸 사진 넣는 폴더 (1.jpg, 2.jpg ...)
├── scripts/
│   └── update-x.mjs       # X 데이터 파싱 및 글 개수 누적 스크립트
├── index.html             # 메인 웹사이트
└── posts-data.json        # 누적 글 수 및 최신 글 1개 저장 파일
```

## 바로 쓰는 법 (4단계)

1. **배경 사진 넣기**
   - `images/` 폴더에 원하는 사진들을 넣습니다.
   - `index.html`의 `PHOTOS` 배열에 실제 파일명(`'./images/1.jpg'` 등)을 맞춰 적습니다.

2. **X 계정 아이디 입력**
   - `.github/workflows/update-x.yml`에서 `X_HANDLE: '여기에_계정아이디_입력'` 부분을 `@` 없이 실제 계정 아이디로 바꿉니다.
   - (선택) `2026-09-28 13:52` 이후부터 지금까지 올라온 글 중 자동 수집 범위를 벗어난 과거 글이 있다면, `posts-data.json`의 `baseCount` 숫자를 그만큼 올려두면 이후부터 자동으로 +1씩 누적됩니다.

3. **GitHub에 올리기**
   - 새 **Public** 저장소를 만들고 폴더 안의 파일들을 모두 푸시합니다.

4. **자동 수집 실행 & 무료 상시 링크 오픈**
   - 저장소 상단 **Actions → Update X Feed → Run workflow**를 눌러 `posts-data.json`이 갱신되는지 확인합니다.
   - **Settings → Pages → Branch(`main`) → Save**를 누르면 1~2분 뒤 24시간 상시 열리는 무료 주소(`https://아이디.github.io/저장소명/`)가 생성됩니다.
