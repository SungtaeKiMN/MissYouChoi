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
FORCE_FULL = "--full" in sys.argv


EXTRACT_JS = r"""
() => {
  const articles = document.querySelectorAll('article[data-testid="tweet"], article');
  const results = [];

  for (const article of articles) {
    const socialEl = article.querySelector('[data-testid="socialContext"]');
    const socialText = socialEl ? socialEl.innerText.trim() : '';
    const isPinned = /고정|Pinned/i.test(socialText);
    const isRepost = /재게시|리트윗|Reposted|Retweeted/i.test(socialText);

    const allStatusLinks = Array.from(article.querySelectorAll('a[href*="/status/"]'))
      .filter((a) => !a.closest('div[role="link"]'));
    if (allStatusLinks.length === 0) continue;

    const mainLink =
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

    const textEls = Array.from(article.querySelectorAll('[data-testid="tweetText"]'))
      .filter((el) => !el.closest('div[role="link"]'));
    let text = textEls.length > 0 ? textEls[0].innerText.trim() : '';
    if (!text) {
      const langEls = Array.from(article.querySelectorAll('div[lang]'))
        .filter((el) => !el.closest('div[role="link"]'));
      if (langEls.length > 0) text = langEls[0].innerText.trim();
    }

    // 1) 일반 첨부 이미지
    let image = null;
    const imgEls = Array.from(
      article.querySelectorAll('[data-testid="tweetPhoto"] img, img[src*="pbs.twimg.com/media/"]')
    ).filter((img) => !img.closest('div[role="link"]'));
    if (imgEls.length > 0) {
      image = imgEls[0].getAttribute('src');
    }

    // 2) background-image 스타일로 들어간 사진 백업 추출
    if (!image) {
      const bgEls = Array.from(
        article.querySelectorAll('[data-testid="tweetPhoto"] div[style*="pbs.twimg.com"], div[style*="pbs.twimg.com/media/"]')
      ).filter((el) => !el.closest('div[role="link"]'));
      if (bgEls.length > 0) {
        const bgMatch = (bgEls[0].getAttribute('style') || '').match(/url\(["']?(https:\/\/pbs\.twimg\.com\/[^"')]+)["']?\)/);
        if (bgMatch) image = bgMatch[1];
      }
    }

    // 3) 영상/GIF 게시물인 경우 썸네일 추출
    if (!image) {
      const videoEl = Array.from(article.querySelectorAll('video[poster]'))
        .find((el) => !el.closest('div[role="link"]'));
      if (videoEl) {
        image = videoEl.getAttribute('poster');
      }
    }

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


def load_cached_ids() -> set[str]:
    if FORCE_FULL or not OUTPUT_PATH.exists():
        return set()
    try:
        data = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        if str(data.get("handle", "")).lstrip("@").lower() != HANDLE.lower():
            return set()
        raw_ids = data.get("postIds", [])
        return {str(tid) for tid in raw_ids if str(tid).isdigit()}
    except Exception:
        return set()


async def wait_for_tweets(page, max_wait_sec: int = 18) -> bool:
    for step in range(int(max_wait_sec / 0.3)):
        if await page.locator('article a[href*="/status/"]').count() > 0:
            return True

        if step % 7 == 6:
            for label in ("다시 시도", "Retry"):
                btn = page.locator(f'button:has-text("{label}")')
                if await btn.count() > 0:
                    try:
                        await btn.first.click(timeout=1000)
                    except Exception:
                        pass
            await page.evaluate("window.scrollBy(0, 450)")

        await page.wait_for_timeout(300)

    return False


async def scrape_tweets():
    if not AUTH_TOKEN or not CT0:
        print("오류: X_AUTH_TOKEN 또는 X_CT0 환경 변수가 비어 있습니다.")
        sys.exit(1)

    known_ids = load_cached_ids()
    use_incremental = len(known_ids) > 0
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

        # 영상·폰트만 차단 (이미지는 정상 렌더링되도록 허용)
        async def block_heavy_resources(route):
            if route.request.resource_type in ("media", "font"):
                await route.abort()
            else:
                await route.continue_()

        await context.route("**/*", block_heavy_resources)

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
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=25000)

        if not await wait_for_tweets(page, max_wait_sec=18):
            print("트윗 링크를 찾지 못했습니다.")
            await browser.close()
            sys.exit(1)

        # 트윗 이미지가 DOM에 붙을 수 있게 짧게 대기
        await page.wait_for_timeout(1000)

        stagnant_rounds = 0
        reached_stop_point = False

        for _ in range(30):
            items = await page.evaluate(EXTRACT_JS)
            prev_len = len(collected)

            older_non_pinned = 0
            known_non_pinned_hits = 0

            for item in items:
                if item["isRepost"] or item["author"].lower() != HANDLE.lower():
                    continue

                dt = resolve_datetime(item)
                item["date"] = dt.isoformat()

                tid = item["id"]
                if tid not in collected:
                    collected[tid] = item
                elif not collected[tid].get("image") and item.get("image"):
                    collected[tid]["image"] = item["image"]

                if not item["isPinned"]:
                    if dt < START_TIME:
                        older_non_pinned += 1
                    if use_incremental and tid in known_ids:
                        known_non_pinned_hits += 1

            if use_incremental and known_non_pinned_hits >= 2:
                reached_stop_point = True
                break

            if older_non_pinned >= 2:
                reached_stop_point = True
                break

            if len(collected) == prev_len:
                stagnant_rounds += 1
                if stagnant_rounds >= 2:
                    break
            else:
                stagnant_rounds = 0

            await page.evaluate("window.scrollBy(0, 2200)")
            await page.wait_for_timeout(750)

        await browser.close()

    if not collected:
        print("본인 작성 트윗을 찾지 못했습니다.")
        sys.exit(1)

    all_posts = sorted(
        collected.values(),
        key=lambda x: resolve_datetime(x),
        reverse=True,
    )

    new_since_ids = {
        p["id"] for p in all_posts if resolve_datetime(p) >= START_TIME
    }
    merged_ids = sorted(
        (known_ids | new_since_ids) if use_incremental else new_since_ids,
        key=int,
        reverse=True,
    )
    latest = all_posts[0]

    payload = {
        "handle": f"@{HANDLE}",
        "updatedAt": datetime.now(KST).isoformat(),
        "totalCount": len(merged_ids),
        "postIds": merged_ids,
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

    mode_label = "빠른 증분" if use_incremental else "전체 캐시 생성"
    img_label = "이미지 있음" if latest["image"] else "이미지 없음"
    note = "" if reached_stop_point else " (기준점 미도달)"
    print(f"업데이트 완료 [{mode_label} / {img_label}] - 확인 {len(all_posts)}건 / 누적 카운트 {len(merged_ids)}개{note}")


if __name__ == "__main__":
    asyncio.run(scrape_tweets())