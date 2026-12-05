import fs from 'node:fs/promises';

const DATA_FILE = './posts-data.json';
const START_TIME = new Date('2026-09-28T13:52:00+09:00').getTime();
const X_HANDLE = (process.env.X_HANDLE || '').replace(/^@/, '').trim();
const INCLUDE_RETWEETS = false; // 리트윗(재게시)도 글 수에 포함하려면 true로 변경

if (!X_HANDLE || X_HANDLE === '여기에_계정아이디_입력') {
  console.error('X_HANDLE 값이 설정되지 않았습니다. .github/workflows/update-x.yml에서 아이디를 입력해 주세요.');
  process.exit(1);
}

function decodeHtmlEntities(str) {
  return str
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'");
}

const raw = await fs.readFile(DATA_FILE, 'utf-8');
const state = JSON.parse(raw);

const url = `https://syndication.twitter.com/srv/timeline-profile/screen-name/${encodeURIComponent(X_HANDLE)}`;
const res = await fetch(url, {
  headers: {
    'User-Agent':
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36',
    'Accept-Language': 'ko-KR,ko;q=0.9,en;q=0.8',
  },
});

if (!res.ok) {
  throw new Error(`X Syndication 요청 실패: HTTP ${res.status}`);
}

const html = await res.text();
const match = html.match(/<script id="__NEXT_DATA__" type="application\/json">([\s\S]*?)<\/script>/);
if (!match) {
  throw new Error('__NEXT_DATA__ JSON을 찾을 수 없습니다. (계정 아이디 오타 또는 일시적 차단)');
}

const nextData = JSON.parse(match[1]);
const entries = nextData?.props?.pageProps?.timeline?.entries || [];

const tweets = entries
  .filter((e) => e.type === 'tweet' && e.content?.tweet)
  .map((e) => e.content.tweet)
  .filter((t) => {
    const isRetweet =
      Boolean(t.retweeted_status_result) ||
      (t.full_text || '').startsWith('RT @') ||
      (t.user?.screen_name && t.user.screen_name.toLowerCase() !== X_HANDLE.toLowerCase());
    return INCLUDE_RETWEETS ? true : !isRetweet;
  })
  .map((t) => {
    const media = t.extended_entities?.media?.[0] || t.entities?.media?.[0];
    const imageUrl =
      media?.media_url_https ||
      t.mediaDetails?.[0]?.media_url_https ||
      t.photos?.[0]?.url ||
      '';

    let text = decodeHtmlEntities((t.full_text || t.text || '').trim());
    if (media?.url) {
      text = text.replace(media.url, '').trim();
    }

    const id = String(t.id_str || t.id || '');
    return {
      id,
      text,
      url: `https://x.com/${X_HANDLE}/status/${id}`,
      date: new Date(t.created_at).toISOString(),
      timestamp: new Date(t.created_at).getTime(),
      image: imageUrl,
    };
  })
  .filter((t) => t.id && !Number.isNaN(t.timestamp));

const seenSet = new Set(state.seenIds || []);
for (const tweet of tweets) {
  if (tweet.timestamp >= START_TIME) {
    seenSet.add(tweet.id);
  }
}

tweets.sort((a, b) => b.timestamp - a.timestamp);
const newest = tweets[0];

const prevLatestTime = state.latestPost?.date ? new Date(state.latestPost.date).getTime() : 0;
const latestPost =
  newest && newest.timestamp >= prevLatestTime
    ? {
        id: newest.id,
        text: newest.text,
        url: newest.url,
        date: newest.date,
        image: newest.image,
      }
    : state.latestPost;

const nextState = {
  handle: `@${X_HANDLE}`,
  baseCount: Number(state.baseCount || 0),
  totalCount: Number(state.baseCount || 0) + seenSet.size,
  seenIds: [...seenSet],
  latestPost,
  updatedAt: new Date().toISOString(),
};

await fs.writeFile(DATA_FILE, JSON.stringify(nextState, null, 2) + '\n', 'utf-8');
console.log(`업데이트 완료 - 수집된 글 ${tweets.length}개 / 누적 카운트 ${nextState.totalCount}개`);
