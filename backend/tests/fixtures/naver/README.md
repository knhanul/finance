# 네이버 테마 고정본(테스트용)

- `theme_list_page1.html`, `theme_detail_536.html`: 기존 finance.naver.com 페이지(EUC-KR) 구조를 본뜬 가상 값.
- `api_theme_list_page1.json`, `api_theme_536.json`: 새 출처 `m.stock.naver.com/api/stocks/theme`,
  `.../theme/{no}` 응답 구조를 본뜬 가상 값. 필드(groups[].no/name/totalCount, stocks[].itemCode/stockName,
  themeItemInfoMap, totalCount)는 같은 API 를 쓰는 공개 코드의 실측 고정본에서 확인했다.
  개발 세션에서는 네이버 접근이 막혀 실제 응답을 받지 못했다. 서버에서 받은 실제 응답으로 바꿔 넣어도 테스트가
  통과해야 한다(값이 다르면 기대값만 고친다).
- 종목·사유·숫자는 시험용이며 실제 시세가 아니다.
