import asyncio
import html
import json
import os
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
            # 단일 트윗
            item_content = content.get("itemContent")
            if isinstance(item_content, dict):
                tw_res = item_content.get("tweet_results", {}).get("result")
                parsed = parse_tweet_result(tw_res, is_pinned=is_pinned)
                if parsed:
                    results.append(parsed)
            # 스레드/모듈 형태 트윗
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
    graphql_hits = 0
    response_tasks = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="ko-KR",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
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
            nonlocal graphql_hits
            try:
                data = await res.json()
                graphql_hits += 1
                for tw in extract_tweets_from_graphql(data):
                    collected_by_id[tw["id"]] = tw
            except Exception as e:
                print(f"응답 파싱 경고: {e}")

        def on_response(res):
            if "/UserTweets" in res.url and "/UserTweetsAndReplies" not in res.url and res.status == 200:
                response_tasks.append(asyncio.create_task(handle_response(res)))

        page.on("response", on_response)

        await page.goto(f"https://x.com/{X_HANDLE}", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)

        if "/i/flow/login" in page.url or "/login" in page.url:
            print("로그인 페이지로 리다이렉트되었습니다. X_AUTH_TOKEN, X_CT0 쿠키를 다시 확인해 주세요.", file=sys.stderr)
            await browser.close()
            sys.exit(1)

        if response_tasks:
            await asyncio.gather(*response_tasks, return_exceptions=True)
            response_tasks.clear()

        no_growth_count = 0
        for _ in range(MAX_SCROLLS):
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

            if len(collected_by_id) == prev_count:
                no_growth_count += 1
                if no_growth_count >= 2:
                    break
            else:
                no_growth_count = 0

        current_url = page.url
        await browser.close()

    collected = list(collected_by_id.values())
    if graphql_hits == 0 and not collected:
        print(
            f"UserTweets 데이터를 받지 못했습니다. (현재 URL: {current_url}) "
            "계정 아이디가 정확한지, 비공개 계정이 아닌지, 쿠키가 유효한지 확인해 주세요.",
            file=sys.stderr,
        )
        sys.exit(1)

    for tw in collected:
        if tw["dt"] >= START_TIME:
            seen_set.add(tw["id"])

    collected.sort(key=lambda x: x["dt"], reverse=True)
    newest = collected[0] if collected else None

    prev_latest = state.get("latestPost")
    prev_dt = (
        datetime.fromisoformat(prev_latest["date"].replace("Z", "+00:00"))
        if prev_latest and prev_latest.get("date")
        else datetime.min.replace(tzinfo=timezone.utc)
    )

    if newest and newest["dt"] >= prev_dt:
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
    next_state = {
        "handle": f"@{X_HANDLE}",
        "baseCount": base_count,
        "totalCount": base_count + len(seen_set),
        "seenIds": sorted(seen_set),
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