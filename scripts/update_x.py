import asyncio
import html
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from twikit import Client

DATA_FILE = Path("posts-data.json")
KST = timezone(timedelta(hours=9))
START_TIME = datetime(2026, 9, 28, 13, 52, 0, tzinfo=KST)

X_HANDLE = os.environ.get("X_HANDLE", "").lstrip("@").strip()
X_AUTH_TOKEN = os.environ.get("X_AUTH_TOKEN", "").strip()
X_CT0 = os.environ.get("X_CT0", "").strip()
INCLUDE_RETWEETS = False  # 리트윗(재게시)도 글 수에 포함하려면 True로 변경
MAX_PAGES = 15            # 첫 실행 시 과거 글 자동 탐색 최대 페이지 수


def parse_tweet_dt(tweet):
    dt = getattr(tweet, "created_at_datetime", None)
    if isinstance(dt, datetime):
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    raw = getattr(tweet, "created_at", None)
    if raw:
        dt = parsedate_to_datetime(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def extract_tweet(tweet):
    dt = parse_tweet_dt(tweet)
    if dt is None:
        return None

    raw_text = (getattr(tweet, "full_text", None) or getattr(tweet, "text", None) or "").strip()
    author = getattr(getattr(tweet, "user", None), "screen_name", "") or ""
    is_rt = (
        getattr(tweet, "retweeted_tweet", None) is not None
        or raw_text.startswith("RT @")
        or (author and author.lower() != X_HANDLE.lower())
    )
    if is_rt and not INCLUDE_RETWEETS:
        return None

    image_url = ""
    short_urls = []
    for m in getattr(tweet, "media", None) or []:
        if isinstance(m, dict):
            url = m.get("media_url_https") or m.get("media_url") or ""
            short = m.get("url") or ""
        else:
            url = getattr(m, "media_url", None) or getattr(m, "media_url_https", None) or ""
            short = getattr(m, "url", None) or ""
        if not image_url and url:
            image_url = url
        if short:
            short_urls.append(short)

    text = html.unescape(raw_text)
    for su in short_urls:
        text = text.replace(su, "").strip()

    tid = str(getattr(tweet, "id", ""))
    return {
        "id": tid,
        "text": text,
        "url": f"https://x.com/{X_HANDLE}/status/{tid}",
        "date": dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "dt": dt,
        "image": image_url,
    }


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

    client = Client("ko")
    client.set_cookies({"auth_token": X_AUTH_TOKEN, "ct0": X_CT0})

    user = await client.get_user_by_screen_name(X_HANDLE)
    page = await user.get_tweets("Tweets", count=20)

    collected = []
    for page_idx in range(MAX_PAGES):
        if not page:
            break

        page_items = []
        for tw in page:
            dt = parse_tweet_dt(tw)
            parsed = extract_tweet(tw)
            if parsed:
                collected.append(parsed)
                if parsed["dt"] >= START_TIME:
                    seen_set.add(parsed["id"])
            if dt is not None:
                page_items.append((str(getattr(tw, "id", "")), dt))

        if not page_items:
            break

        # 마지막 트윗 기준(고정 트윗 제외)으로 기준 시각 이전이거나 기존 수집 지점에 도달하면 중단
        last_id, last_dt = page_items[-1]
        if last_dt < START_TIME:
            break
        if initial_seen and last_id in initial_seen:
            break

        try:
            await asyncio.sleep(1.5)
            page = await page.next()
        except Exception as e:
            print(f"다음 페이지 이동 중단 (page {page_idx + 1}): {e}")
            break

    # 가장 최신 글 1개 선택 (고정 트윗이 아니라 실제 작성 시각 기준)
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