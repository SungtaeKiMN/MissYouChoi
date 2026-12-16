import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from patchright.async_api import async_playwright

KST = timezone(timedelta(hours=9))
TWITTER_EPOCH_MS = 1288834974657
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

    // 인용 트윗 내부 링크 제외하고 상태 링크 탐색
    const allStatusLinks = Array.from(article.querySelectorAll('a[href*="/status/"]'))
      .filter((a) => !a.closest('div[role="link"]'));
    if (allStatusLinks.length === 0) continue;

    // 1순위: time 태그 포함 링크, 2순위: 순수 /status/ID 링크, 3순위: 첫 status 링크
    let mainLink =
      allStatusLinks.find((a) => a.querySelector('time')) ||
      allStatusLinks.find((a) => /(?:https?:\/\/(?:x|twitter)\.com)?\/[^/]+\/status\/\d+$/.test(a.getAttribute('href') || '')) ||
      allStatusLinks[0];

    const href = mainLink.getAttribute('href') || '';
    const match = href.match(/(?:https?:\/\/(?:x|twitter)\.com)?\/([^/]+)\/status\/(\d+)/);
    if (!match) continue;

    const author = match[1];
    const tweetId = match[2];

    const timeEl = mainLink.querySelector('time[datetime]') || article.querySelector('time[datetime]');
    const dateStr = timeEl ? (timeEl.getAttribute('datetime') || '') : '';

    // 본문 텍스트 (tweetText 우선, 없으면 lang 속성 블록)
    const textEls = Array.from(article.querySelectorAll('[data-testid="tweetText"]'))
      .filter((el) => !el.closest('div[role="link"]'));
    let text = textEls.length > 0 ? textEls[0].innerText.trim() : '';
    if (!text) {
      const langEls = Array.from(article.querySelectorAll('div[lang]'))
        .filter((el) => !el.closest('div[role="link"]'));
      if (langEls.length > 0) text = langEls[0].innerText.trim();
    }

    // 첨부 이미지 1장
    const imgEls = Array.from(
      article.querySelectorAll('[data-testid="tweetPhoto"] img, img[src*="pbs.twimg.com/media/"]')
    ).filter((img) => !img.closest('div[role="link"]'));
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


def snowflake_to_datetime(tweet_id: str) -> datetime:
    ts_ms = (int(tweet_id) >> 22) + TWITTER_EPOCH_MS
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)


def resolve_datetime(item: dict) -> datetime:
    date_str = item.get("date") or ""
    if date_str:
        try:
            return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        except ValueError:
            pass
    return snowflake_to_datetime(item["id"])


async def wait_for_tweets(page, max_wait_sec: int = 24) -> bool:
    for step in range(max_wait_sec // 2):
        count = await page.locator('article a[href*="/status/"]').count()
        if count > 0:
            return True

        for label in ("다시 시도", "Retry"):
            btn = page.locator(f'button:has-text("{label}")')
            if await btn.count() > 0:
                try:
                    await btn.first.click(timeout=2000)
                except Exception:
                    pass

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

        found = await wait_for_tweets(page, max_wait_sec=24)
        if not found:
            article_cnt = await page.locator("article").count()
            sample_html = ""
            if article_cnt > 0:
                sample_html = await page.locator("article").first.evaluate(
                    "el => el.outerHTML.slice(0, 600)"
                )
            print("트윗 링크를 찾지 못했습니다.")
            print(f"- article 개수: {article_cnt}")
            print(f"- 첫 article 구조: {sample_html}")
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

                dt = resolve_datetime(item)
                item["date"] = dt.isoformat()

                tid = item["id"]
                if tid not in collected:
                    collected[tid] = item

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
        key=lambda x: resolve_datetime(x),
        reverse=True,
    )

    since_posts = [p for p in all_posts if resolve_datetime(p) >= START_TIME]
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