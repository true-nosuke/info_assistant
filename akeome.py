"""Discord あけおめ最速送信Bot   準備: pip install aiohttp

環境変数: DISCORD_TOKEN(Botのトークン) / TEST_CH(測定用ch ID) / MAIN_CH(本番ch ID)
練習: python akeome.py --rehearsal   (約60秒後を0時とみなしTEST_CHへ送信)
本番: python akeome.py               (次の1/1 0:00 JST にMAIN_CHへ送信)
"""
import argparse, asyncio, os, statistics, time
from datetime import datetime, timedelta, timezone
import aiohttp

TEXT = "あけおめ！"
# 0時から何ms後の着弾を狙うか（マイナスは0時前＝フライング）
# フライングが失格なら [10, 25, 45, 80, 150]、自動は1件だけなら [25] に変える
SHOTS_MS = [-40, -15, 5, 25, 60]

API = os.environ.get("API_BASE", "https://discord.com/api/v10")
JST = timezone(timedelta(hours=9))
BASE = time.time() - time.perf_counter()


def now_ms():
    return (BASE + time.perf_counter()) * 1000


def id_ms(mid):
    """メッセージIDに埋め込まれた、Discord側の受付時刻(ms)"""
    return (int(mid) >> 22) + 1420070400000


async def send(s, ch, text):
    t = now_ms()
    async with s.post(f"{API}/channels/{ch}/messages", json={"content": text}) as r:
        body = await r.json()
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}: {body}")
        return t, id_ms(body["id"])


async def warm(s, ch):
    async def one():
        async with s.get(f"{API}/channels/{ch}") as r:
            await r.read()
            if r.status != 200:
                raise RuntimeError(f"チャンネル {ch} を開けません: HTTP {r.status}")
    await asyncio.gather(*(one() for _ in SHOTS_MS))


async def wait_until(ms):
    while (left := ms - now_ms()) > 0:
        await asyncio.sleep((left - 50) / 1000 if left > 60 else 0)


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--rehearsal", action="store_true")
    a = p.parse_args()
    test = os.environ["TEST_CH"]
    if a.rehearsal:
        ch, target = test, (int(now_ms() / 1000) + 60) * 1000
    else:
        ch = os.environ["MAIN_CH"]
        year = datetime.now(JST).year + 1
        target = datetime(year, 1, 1, tzinfo=JST).timestamp() * 1000
    print("目標:", datetime.fromtimestamp(target / 1000, JST))

    async with aiohttp.ClientSession(
        headers={"Authorization": "Bot " + os.environ["DISCORD_TOKEN"],
                 "User-Agent": "DiscordBot (https://example.com, 1.0)"},
        connector=aiohttp.TCPConnector(limit=20, keepalive_timeout=60),
        timeout=aiohttp.ClientTimeout(total=15),
    ) as s:
        await warm(s, ch)  # 設定ミスはここで即エラーになる
        await wait_until(target - 45000)
        await warm(s, ch)
        d = []
        for i in range(12):
            if d and now_ms() > target - 8000:
                break  # 起動が遅れたときは測定を切り上げる
            t, got = await send(s, test, f"測定 {i + 1}")
            d.append(got - t)
            await asyncio.sleep(1.5)
        lag = statistics.median(d)
        print(f"補正 {lag:.0f}ms (最小 {min(d):.0f} / 最大 {max(d):.0f})")

        await wait_until(target - 4000)
        await warm(s, ch)

        async def shot(off):
            await wait_until(target + off - lag)
            return await send(s, ch, TEXT)

        for off, r in zip(SHOTS_MS, await asyncio.gather(
                *(shot(o) for o in SHOTS_MS), return_exceptions=True)):
            print(f"狙い {off:+}ms ->", r if isinstance(r, Exception) else f"実際 {r[1] - target:+.0f}ms")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:
        print(f"失敗: {type(e).__name__}: {e}")
        raise SystemExit(1)
