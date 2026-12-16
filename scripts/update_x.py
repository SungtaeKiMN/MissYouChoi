import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from patchright.async_api import async_playwright

KST = timezone(timedelta(hours=9))
START_TIME = datetime(2026, 9, 28, 13, 52, 0, tzinfo=KST)
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "posts-data.json"

HANDLE = os.environ.get("X_HANDLE", "VRC_Ch0iKatz").lstrip("@")
AUTH_TOKEN = os.environ.get("X_AUTH_TOKEN", "").strip()
CT0 = os.environ.get("X_CT0", "").strip()


EXTRACT_JS = """
() => {
  const articles = document.querySelectorAll('article[data-testid="tweet"]');
  const results = [];

  for (const article of articles) {
    // 고정 트윗 / 리포스트(재게시) 여부 판별
    const socialEl = article.querySelector('[data-testid="socialContext"]');
    const socialText = socialEl ? socialEl.innerText.trim() : '';
    const isPinned = /고정|Pinned/i.test(socialText);
    const isRepost = /재게시|리트윗|Reposted|Retweeted/i.test(socialText);

    // 트윗 고유 링크와 작성 시각 추출 (첫 번째 status 링크가 본문 트윗)
    const timeLinks = Array.from(article.querySelectorAll('a[href*="/status/"]'))
      .filter((a) => a.querySelector('time[datetime]'));
    if (timeLinks.length === 0) continue;

    const mainLink = timeLinks[0];
    const href = mainLink.getAttribute('href') || '';
    const timeEl = mainLink.querySelector('time[datetime]');
    const dateStr = timeEl ? timeEl.getAttribute('datetime') : '';

    const match = href.match(/^\\/([^/]+)\\/status\\/(\\d+)/);
    if (!match || !dateStr) continue;

    const author = match[1];
    const tweetId = match[2];

    // 본문 텍스트 (인용 트윗 내부 텍스트 제외)
    const textEls = Array.from(article.querySelectorAll('[data-testid="tweetText"]'))
      .filter((el) => !el.closest('div[role="link"]'));
    const text = textEls.length > 0 ? textEls[0].innerText.trim() : '';

    // 첨부 이미지 1장 (인용 트윗 내부 이미지 제외)
    const imgEls = Array.from(article.querySelectorAll('[data-testid="tweetPhoto"] img'))
      .filter((img) => !img.closest('div[role="link"]'));
    const image = imgEls.length > 0 ? imgEls[0].getAttribute('src') : null;

    results.push({
      id: tweetId,
      author,
      url: `https://x.com/${author}/status/${tweetId}`,
      date: dateStr,
      text,
      image,
      isPinned,
      isRepost,
    });
  }

  return results;
}
"""


def parse_iso(date_str: str) -> datetime:
    return datetime.fromisoformat(date_str.replace("Z", "+00:00"))


async def scrape_tweets():
    if not AUTH_TOKEN or not CT0:
        print("오류: X_AUTH_TOKEN 또는 X_CT0 환경 변수가 비어 있습니다.")
        sys.exit(1)

    collected = {}  # tweet_id -> dict

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel="chrome",
            headless=False,
            args=["--no-sandbox"],
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="ko-KR",
        )
        await context.add_cookies(
            [
                {
                    "name": "auth_token",
                    "value": AUTH_TOKEN,
                    "domain": ".x.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "sameSite": "None",
                },
                {
                    "name": "ct0",
                    "value": CT0,
                    "domain": ".x.com",
                    "path": "/",
                    "secure": True,
                    "sameSite": "Lax",
                },
            ]
        )

        page = await context.new_page()
        profile_url = f"https://x.com/{HANDLE}"
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=30000)

        try:
            await page.wait_for_selector('article[data-testid="tweet"]', timeout=20000)
        except Exception:
            print("트윗 요소가 시간 내에 나타나지 않았습니다.")
            await browser.close()
            sys.exit(1)

        await page.wait_for_timeout(1500)

        stagnant_rounds = 0
        reached_before_start = False

        for _ in range(30):
            items = await page.evaluate(EXTRACT_JS)
            prev_len = len(collected)

            older_non_pinned = 0
            for item in items:
                # 다른 사람 글의 리포스트는 제외 (본인 작성 글만 집계)
                if item["isRepost"] or item["author"].lower() != HANDLE.lower():
                    continue

                tid = item["id"]
                if tid not in collected:
                    collected[tid] = item

                dt = parse_iso(item["date"])
                if not item["isPinned"] and dt < START_TIME:
                    older_non_pinned += 1

            # 기준 시각(2026-09-28 13:52) 이전 글이 2건 이상 나오면 스크롤 종료
            if older_non_pinned >= 2:
                reached_before_start = True
                break

            if len(collected) == prev_len:
                stagnant_rounds += 1
                if stagnant_rounds >= 3:
                    break
            else:
                stagnant_rounds = 0

            await page.evaluate("window.scrollBy(0, 1400)")
            await page.wait_for_timeout(1800)

        await browser.close()

    if not collected:
        print("본인 작성 트윗을 찾지 못했습니다.")
        sys.exit(1)

    all_posts = sorted(
        collected.values(),
        key=lambda x: parse_iso(x["date"]),
        reverse=True,
    )

    since_posts = [p for p in all_posts if parse_iso(p["date"]) >= START_TIME]
    latest = all_posts[0]

    payload = {
        "handle": f"@{HANDLE}",
        "updatedAt": datetime.now(KST).isoformat(),
        "totalCount": len(since_posts),
        "latestPost": {
            "id": latest["id"],
            "text": latest["text"],
            "date": latest["date"],
            "url": latest["url"],
            "image": latest["image"],
        },
    }

    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    note = "" if reached_before_start else " (기준 시각 이전까지 완전히 도달하지 못함)"
    print(f"업데이트 완료 - 수집 {len(all_posts)}건 / 누적 카운트 {len(since_posts)}개{note}")


if __name__ == "__main__":
    asyncio.run(scrape_tweets())