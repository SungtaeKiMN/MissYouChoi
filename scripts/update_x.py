import asyncio
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from playwright.async_api import async_playwright

DATA_FILE = Path("posts-data.json")
KST = timezone(timedelta(hours=9))
START_TIME = datetime(2026, 9, 28, 13, 52, 0, tzinfo=KST)

X_HANDLE = os.environ.get("X_HANDLE", "").lstrip("@").strip()
X_AUTH_TOKEN = os.environ.get("X_AUTH_TOKEN", "").strip()
X_CT0 = os.environ.get("X_CT0", "").strip()
INCLUDE_RETWEETS = False  # 리트윗(재게시)도 글 수에 포함하려면 True로 변경
MAX_SCROLLS = 15          # 과거 글 탐색을 위한 최대 스크롤 횟수


def parse_tweet_result(tweet_result, is_pinned=False):
    if not isinstance(tweet_result, dict):
        return None
    if tweet_result.get("__typename") == "TweetWithVisibilityResults":
        tweet_result = tweet_result.get("tweet") or {}

    legacy = tweet_result.get("legacy")
    if not isinstance(legacy, dict):
        return None

    tid = str(tweet_result.get("rest_id") or legacy.get("id_str") or "").strip()
    created_raw = legacy.get("created_at")
    if not tid or not created_raw:
        return None

    dt = parsedate_to_datetime(created_raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    user_res = (
        tweet_result.get("core", {})
        .get("user_results", {})
        .get("result", {})
    )
    author = (
        user_res.get("core", {}).get("screen_name")
        or user_res.get("legacy", {}).get("screen_name")
        or ""
    )

    note_text = (
        tweet_result.get("note_tweet", {})
        .get("note_tweet_results", {})
        .get("result", {})
        .get("text")
    )
    raw_text = (note_text or legacy.get("full_text") or "").strip()

    is_rt = (
        bool(legacy.get("retweeted_status_result"))
        or raw_text.startswith("RT @")
        or (author and author.lower() != X_HANDLE.lower())
    )
    if is_rt and not INCLUDE_RETWEETS:
        return None

    media_list = (
        legacy.get("extended_entities", {}).get("media")
        or legacy.get("entities", {}).get("media")
        or []
    )
    image_url = ""
    short_urls = []
    for m in media_list:
        if not image_url and m.get("media_url_https"):
            image_url = m["media_url_https"]
        if m.get("url"):
            short_urls.append(m["url"])

    text = html.unescape(raw_text)
    for su in short_urls:
        text = text.replace(su, "").strip()

    return {
        "id": tid,
        "text": text,
        "url": f"https://x.com/{X_HANDLE}/status/{tid}",
        "date": dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "dt": dt,
        "image": image_url,
        "is_pinned": is_pinned,
    }


def extract_tweets_from_graphql(payload):
    user_result = payload.get("data", {}).get("user", {}).get("result", {})
    timeline = (
        user_result.get("timeline_v2", {}).get("timeline")
        or user_result.get("timeline", {}).get("timeline")
        or {}
    )
    instructions = timeline.get("instructions") or []

    results = []
    for inst in instructions:
        inst_type = inst.get("type")
        entries = []
        if inst_type == "TimelinePinEntry" and inst.get("entry"):
            entries.append((inst["entry"], True))
        elif inst_type == "TimelineAddEntries":
            for entry in inst.get("entries") or []:
                entries.append((entry, False))

        for entry, is_pinned in entries:
            content = entry.get("content") or {}
            item_content = content.get("itemContent")
            if isinstance(item_content, dict):
                tw_res = item_content.get("tweet_results", {}).get("result")
                parsed = parse_tweet_result(tw_res, is_pinned=is_pinned)
                if parsed:
                    results.append(parsed)
            for item in content.get("items") or []:
                tw_res = (
                    item.get("item", {})
                    .get("itemContent", {})
                    .get("tweet_results", {})
                    .get("result")
                )
                parsed = parse_tweet_result(tw_res, is_pinned=is_pinned)
                if parsed:
                    results.append(parsed)

    return results


async def extract_tweets_from_dom(page):
    raw_items = await page.evaluate("""
        () => {
            const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
            return articles.map(article => {
                const socialCtx = article.querySelector('[data-testid="socialContext"]')?.innerText || '';
                const timeEl = article.querySelector('a[href*="/status/"] time');
                const linkEl = timeEl ? timeEl.closest('a[href*="/status/"]') : null;
                const href = linkEl ? linkEl.getAttribute('href') : '';
                const dtStr = timeEl ? timeEl.getAttribute('datetime') : '';
                const textEl = article.querySelector('[data-testid="tweetText"]');
                const text = textEl ? textEl.innerText.trim() : '';
                const imgEl = article.querySelector('[data-testid="tweetPhoto"] img');
                const image = imgEl ? imgEl.getAttribute('src') : '';
                return { socialCtx, href, dtStr, text, image };
            });
        }
    """)

    results = []
    for item in raw_items:
        href = item.get("href") or ""
        dt_str = item.get("dtStr") or ""
        m = re.match(r"^/([^/]+)/status/(\d+)", href)
        if not m or not dt_str:
            continue

        author, tid = m.group(1), m.group(2)
        social_ctx = item.get("socialCtx") or ""
        is_rt = (
            author.lower() != X_HANDLE.lower()
            or "재게시" in social_ctx
            or "reposted" in social_ctx.lower()
            or "retweeted" in social_ctx.lower()
        )
        if is_rt and not INCLUDE_RETWEETS:
            continue

        is_pinned = ("고정" in social_ctx) or ("pinned" in social_ctx.lower())
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        results.append({
            "id": tid,
            "text": item.get("text") or "",
            "url": f"https://x.com/{X_HANDLE}/status/{tid}",
            "date": dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "dt": dt,
            "image": item.get("image") or "",
            "is_pinned": is_pinned,
        })
    return results


async def try_dismiss_profile_gate(page):
    selectors = [
        '[data-testid="empty_state_button_text"]',
        'button:has-text("Yes, view profile")',
        'button:has-text("예, 프로필을 봅니다")',
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=500):
                print(f"프로필 경고창 버튼 클릭: {sel}")
                await btn.click()
                await page.wait_for_timeout(3000)
                return True
        except Exception:
            pass
    return False


async def main():
    if not X_HANDLE or X_HANDLE == "여기에_계정아이디_입력":
        print("X_HANDLE 값이 설정되지 않았습니다.", file=sys.stderr)
        sys.exit(1)
    if not X_AUTH_TOKEN or not X_CT0:
        print("X_AUTH_TOKEN 또는 X_CT0 Secret이 설정되지 않았습니다.", file=sys.stderr)
        sys.exit(1)

    state = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    initial_seen = set(state.get("seenIds") or [])
    seen_set = set(initial_seen)

    collected_by_id = {}
    graphql_logs = []
    response_tasks = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="ko-KR",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )
        await context.add_cookies([
            {
                "name": "auth_token",
                "value": X_AUTH_TOKEN,
                "domain": ".x.com",
                "path": "/",
                "httpOnly": True,
                "secure": True,
                "sameSite": "None",
            },
            {
                "name": "ct0",
                "value": X_CT0,
                "domain": ".x.com",
                "path": "/",
                "httpOnly": False,
                "secure": True,
                "sameSite": "Lax",
            },
        ])

        page = await context.new_page()

        async def handle_response(res):
            try:
                data = await res.json()
                for tw in extract_tweets_from_graphql(data):
                    collected_by_id[tw["id"]] = tw
            except Exception as e:
                print(f"응답 파싱 경고: {e}")

        def on_response(res):
            if "/graphql/" in res.url:
                op_name = res.url.split("/graphql/")[-1].split("?")[0]
                if any(k in op_name for k in ("UserTweets", "UserByScreenName")):
                    graphql_logs.append(f"{op_name} -> HTTP {res.status}")
                if "UserTweets" in op_name and "UserTweetsAndReplies" not in op_name and res.status == 200:
                    response_tasks.append(asyncio.create_task(handle_response(res)))

        page.on("response", on_response)

        await page.goto(f"https://x.com/{X_HANDLE}", wait_until="domcontentloaded", timeout=60000)

        # 최대 20초 동안 트윗 로딩 또는 민감 콘텐츠 경고 버튼 대기
        for _ in range(10):
            await page.wait_for_timeout(2000)
            if response_tasks:
                await asyncio.gather(*response_tasks, return_exceptions=True)
                response_tasks.clear()

            if await try_dismiss_profile_gate(page):
                continue

            article_count = await page.locator('article[data-testid="tweet"]').count()
            if collected_by_id or article_count > 0:
                break

        # DOM 백업 추출 (GraphQL이 안 잡혔어도 화면에 트윗이 떴으면 바로 수집)
        for tw in await extract_tweets_from_dom(page):
            collected_by_id.setdefault(tw["id"], tw)

        no_growth_count = 0
        for _ in range(MAX_SCROLLS):
            if not collected_by_id:
                break

            non_pinned = [t for t in collected_by_id.values() if not t["is_pinned"]]
            if non_pinned:
                oldest_dt = min(t["dt"] for t in non_pinned)
                if oldest_dt < START_TIME:
                    break
                if initial_seen and any(t["id"] in initial_seen for t in non_pinned):
                    break

            prev_count = len(collected_by_id)
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await page.wait_for_timeout(2500)

            if response_tasks:
                await asyncio.gather(*response_tasks, return_exceptions=True)
                response_tasks.clear()

            for tw in await extract_tweets_from_dom(page):
                collected_by_id.setdefault(tw["id"], tw)

            if len(collected_by_id) == prev_count:
                no_growth_count += 1
                if no_growth_count >= 2:
                    break
            else:
                no_growth_count = 0

        current_url = page.url
        page_title = await page.title()
        body_snippet = ""
        if not collected_by_id:
            try:
                raw_body = await page.evaluate("() => document.body?.innerText || ''")
                body_snippet = " ".join(raw_body.split())[:350]
            except Exception:
                pass
        await browser.close()

    collected = list(collected_by_id.values())
    if not collected:
        print(f"트윗을 수집하지 못했습니다.", file=sys.stderr)
        print(f"- 현재 URL: {current_url}", file=sys.stderr)
        print(f"- 페이지 제목: {page_title}", file=sys.stderr)
        print(f"- 감지된 GraphQL: {graphql_logs}", file=sys.stderr)
        print(f"- 화면 텍스트: {body_snippet}", file=sys.stderr)
        sys.exit(1)

    for tw in collected:
        if tw["dt"] >= START_TIME:
            seen_set.add(tw["id"])

    collected.sort(key=lambda x: x["dt"], reverse=True)
    newest = collected[0]

    prev_latest = state.get("latestPost")
    prev_dt = (
        datetime.fromisoformat(prev_latest["date"].replace("Z", "+00:00"))
        if prev_latest and prev_latest.get("date")
        else datetime.min.replace(tzinfo=timezone.utc)
    )

    if newest["dt"] >= prev_dt:
        latest_post = {
            "id": newest["id"],
            "text": newest["text"],
            "url": newest["url"],
            "date": newest["date"],
            "image": newest["image"],
        }
    else:
        latest_post = prev_latest

    base_count = int(state.get("baseCount") or 0)
    new_seen = sorted(seen_set)
    prev_seen = sorted(set(state.get("seenIds") or []))

    changed = (
        state.get("handle") != f"@{X_HANDLE}"
        or int(state.get("totalCount") or 0) != base_count + len(seen_set)
        or prev_seen != new_seen
        or state.get("latestPost") != latest_post
    )
    if not changed:
        print(f"변경 사항 없음 (누적 카운트 {base_count + len(seen_set)}개 유지)")
        return

    next_state = {
        "handle": f"@{X_HANDLE}",
        "baseCount": base_count,
        "totalCount": base_count + len(seen_set),
        "seenIds": new_seen,
        "latestPost": latest_post,
        "updatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }

    DATA_FILE.write_text(
        json.dumps(next_state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"업데이트 완료 - 수집 {len(collected)}건 / 누적 카운트 {next_state['totalCount']}개")


if __name__ == "__main__":
    asyncio.run(main())