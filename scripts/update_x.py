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


EXTRACT_JS = r"""
() => {
  const articles = document.querySelectorAll('article[data-testid="tweet"], article');
  const results = [];

  for (const article of articles) {
    const socialEl = article.querySelector('[data-testid="socialContext"]');
    const socialText = socialEl ? socialEl.innerText.trim() : '';
    const isPinned = /고정|Pinned/i.test(socialText);
    const isRepost = /재게시|리트윗|Reposted|Retweeted/i.test(socialText);

    const timeLinks = Array.from(article.querySelectorAll('a[href*="/status/"]'))
      .filter((a) => a.querySelector('time[datetime]'));
    if (timeLinks.length === 0) continue;

    const mainLink = timeLinks[0];
    const href = mainLink.getAttribute('href') || '';
    const timeEl = mainLink.querySelector('time[datetime]');
    const dateStr = timeEl ? timeEl.getAttribute('datetime') : '';

    const match = href.match(/^\/([^/]+)\/status\/(\d+)/);
    if (!match || !dateStr) continue;

    const author = match[1];
    const tweetId = match[2];

    const textEls = Array.from(article.querySelectorAll('[data-testid="tweetText"]'))
      .filter((el) => !el.closest('div[role="link"]'));
    const text = textEls.length > 0 ? textEls[0].innerText.trim() : '';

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


async def wait_for_tweets(page, max_wait_sec: int = 30) -> bool:
    for step in range(max_wait_sec // 2):
        count = await page.locator("article time[datetime]").count()
        if count > 0:
            return True

        # '다시 시도' / 'Retry' 버튼이 떴으면 자동 클릭
        for label in ("다시 시도", "Retry"):
            btn = page.locator(f'button:has-text("{label}")')
            if await btn.count() > 0:
                try:
                    await btn.first.click(timeout=2000)
                except Exception:
                    pass

        # 프로필 상단이 길어 아래 트윗 로딩이 지연되는 경우 살짝 스크롤
        if step in (2, 5, 8):
            await page.evaluate("window.scrollBy(0, 400)")

        await page.wait_for_timeout(2000)

    return False


async def scrape_tweets():
    if not AUTH_TOKEN or not CT0:
        print("오류: X_AUTH_TOKEN 또는 X_CT0 환경 변수가 비어 있습니다.")
        sys.exit(1)

    collected = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel="chrome",
            headless=False,
            args=["--no-sandbox", "--start-maximized"],
        )
        context = await browser.new_context(
            no_viewport=True,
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
                {
                    "name": "auth_token",
                    "value": AUTH_TOKEN,
                    "domain": ".twitter.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "sameSite": "None",
                },
                {
                    "name": "ct0",
                    "value": CT0,
                    "domain": ".twitter.com",
                    "path": "/",
                    "secure": True,
                    "sameSite": "Lax",
                },
            ]
        )

        page = await context.new_page()
        profile_url = f"https://x.com/{HANDLE}"
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=30000)

        found = await wait_for_tweets(page, max_wait_sec=30)
        if not found:
            title = await page.title()
            body_text = await page.evaluate("() => (document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 400)")
            article_cnt = await page.locator("article").count()
            print("트윗 요소가 시간 내에 나타나지 않았습니다.")
            print(f"- 현재 URL: {page.url}")
            print(f"- 페이지 제목: {title}")
            print(f"- article 개수: {article_cnt}")
            print(f"- 화면 텍스트: {body_text}")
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
                if item["isRepost"] or item["author"].lower() != HANDLE.lower():
                    continue

                tid = item["id"]
                if tid not in collected:
                    collected[tid] = item

                dt = parse_iso(item["date"])
                if not item["isPinned"] and dt < START_TIME:
                    older_non_pinned += 1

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