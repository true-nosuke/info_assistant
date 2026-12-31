import discord
import requests
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone

#* Botのトークンを.envファイルから取得
def load_env():
    env = {}
    env_path = Path(__file__).parent / ".env"
    if not env_path.exists():
        raise RuntimeError(".env が見つかりません。main.py と同じフォルダに .env を作成してください")
    with env_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env

env = load_env()
TOKEN = env.get("DISCORD_BOT_TOKEN")  # .envファイルにDISCORD_BOT_TOKEN=あなたのトークンと記載しておく
if not TOKEN:
    raise RuntimeError("DISCORD_BOT_TOKEN が .env に設定されていません")

CHANNEL_ID = 1494984310518972498  # 送信したいチャンネルID

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

last_event_id = None  # 重複送信防止

#* ISO8601形式の日時をdatetimeオブジェクトに変換
def parse_quake_time(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value)
        except (OSError, ValueError, OverflowError):
            return None
    if isinstance(value, str):
        if value.isdigit():
            try:
                return datetime.fromtimestamp(int(value))
            except (OSError, ValueError, OverflowError):
                return None
        try:
            if value.endswith("Z"):
                value = value.replace("Z", "+00:00")
            return datetime.fromisoformat(value)
        except ValueError:
            try:
                return datetime.strptime(value, "%Y/%m/%d %H:%M:%S")
            except ValueError:
                return None
    return None

#* 地震情報をDiscordメッセージ用に整形
def build_quake_message(quake):
    place = quake["earthquake"]["hypocenter"]["name"]
    magnitude = quake["earthquake"]["hypocenter"]["magnitude"]
    max_scale = quake["earthquake"]["maxScale"] // 10  # 震度は10倍されているので元に戻す
    occurred_at = parse_quake_time(quake["earthquake"]["time"])
    if occurred_at:
        header = f"**地震発生 (<t:{int(occurred_at.timestamp())}:R>)**"
    else:
        header = "**地震発生**"
    return f"{header} \n震源地: {place}\nマグニチュード: {magnitude}\n最大震度: {max_scale}"

#* 地震情報をチェック&送信（5秒毎)
async def check_earthquake():
    global last_event_id
    await client.wait_until_ready()

    channel = client.get_channel(CHANNEL_ID)

    while not client.is_closed():
        try:
            url = "https://api.p2pquake.net/v2/history?codes=551&limit=1"
            res = requests.get(url).json()

            if res:
                quake = res[0]
                event_id = quake["id"]

                if event_id != last_event_id:
                    last_event_id = event_id

                    place = quake["earthquake"]["hypocenter"]["name"]

                    # 長野県を含むか判定
                    if "長野" in place:
                        msg = build_quake_message(quake)
                        await channel.send(msg)
                    
                    # msg = f"地震発生 \n震源地: {place}\nマグニチュード: {magnitude}\n最大震度: {max_scale}"
                    # await channel.send(msg)

        except Exception as e:
            print(e)

        await asyncio.sleep(5)  # 5秒ごとにチェック



#* ===== GitHubとの同期・更新 =====
REPO_DIR = Path(__file__).resolve().parent
update_lock = asyncio.Lock()  # 更新の同時実行を防ぐ

class UpdateError(Exception):
    """Discordにそのまま表示してよいエラー"""

def run_cmd(*args, timeout=60):
    res = subprocess.run(
        args, cwd=REPO_DIR, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if res.returncode != 0:
        print(res.stdout, res.stderr)  # 詳細はコンソールだけに出す
        raise UpdateError(f"`{args[0]} {args[1]}` に失敗しました。詳細はコンソールを確認してください")
    return res.stdout.strip()

def git(*args):
    return run_cmd("git", *args)

#* 最新情報を取得し、(こちらだけの件数, GitHubだけの件数, 未コミットの変更) を返す
def get_sync():
    git("fetch", "--quiet")
    ahead, behind = map(int, git("rev-list", "--left-right", "--count", "HEAD...@{u}").split())
    dirty = git("status", "--porcelain", "--untracked-files=no")
    return ahead, behind, dirty

def sync_text():
    ahead, behind, dirty = get_sync()
    lines = [f"現在: `{git('log', '-1', '--format=%h %s')}`"]
    if not ahead and not behind:
        lines.append("✅ GitHubと同期しています")
    if behind:
        lines.append(f"⬇️ GitHubに新しい更新が{behind}件あります")
        lines.append(git("log", "-5", "--format=- `%h` %s", "HEAD..@{u}"))
    if ahead:
        lines.append(f"⬆️ GitHubにないコミットが{ahead}件あります")
    if dirty:
        lines.append("⚠️ サーバー側に未コミットの変更があります")
    return "\n".join(lines)[:1900]

#* プルする。新しいコードに問題があれば元に戻す
def pull_text():
    ahead, behind, dirty = get_sync()
    if not behind:
        return "✅ すでに最新です"
    if dirty:
        raise UpdateError("サーバー側に未コミットの変更があるため、プルを中止しました")
    if ahead:
        raise UpdateError("サーバー側とGitHubの履歴が分かれているため、プルを中止しました")
    old = git("rev-parse", "HEAD")
    git("merge", "--ff-only", "@{u}")
    try:
        compile((REPO_DIR / "main.py").read_text(encoding="utf-8"), "main.py", "exec")
        if "requirements.txt" in git("diff", "--name-only", old, "HEAD").splitlines():
            run_cmd(sys.executable, "-m", "pip", "install", "-r", "requirements.txt", timeout=300)
    except Exception as e:
        print(e)
        git("reset", "--keep", old)
        raise UpdateError("新しいコードに問題があったため、元の版に戻しました") from e
    return f"⬇️ {behind}件の更新を取り込みました: `{git('log', '-1', '--format=%h %s')}`"

def restart(channel_id):
    stop_akeome()  # 二重に送らないよう止める。予約中なら再起動後に自動で再開する
    os.environ["RESTART_CHANNEL_ID"] = str(channel_id)  # 再起動後の完了報告用
    sys.stdout.flush()
    args = [sys.executable, str(REPO_DIR / "main.py")]
    if os.name == "nt":
        subprocess.Popen(args, cwd=REPO_DIR)
        os._exit(0)
    os.chdir(REPO_DIR)
    os.execv(sys.executable, args)

#* Botの持ち主（チーム所有ならメンバー）か判定
async def is_owner(user):
    app = await client.application_info()
    ids = {m.id for m in app.team.members} if app.team else {app.owner.id}
    return user.id in ids

async def handle_update_command(message, command):
    if not await is_owner(message.author):
        await message.channel.send("このコマンドはBotの持ち主だけが使えます")
        return
    if update_lock.locked():
        await message.channel.send("別の更新を実行中です")
        return
    async with update_lock:
        try:
            func = sync_text if command == "!sync" else pull_text
            text = await asyncio.to_thread(func)
            if command == "!pull" and text.startswith("⬇️"):
                text += "\n反映するには `!update` で再起動してください"
            if command == "!update":
                text += "\n🔄 再起動します"
            await message.channel.send(text)
        except UpdateError as e:
            await message.channel.send(f"❌ {e}")
            return
        except Exception as e:
            print(e)
            await message.channel.send("❌ 失敗しました。詳細はコンソールを確認してください")
            return
        if command == "!update":
            restart(message.channel.id)


#* ===== あけおめ送信 =====
# 送信は別プロセス(akeome.py)で行い、地震情報の処理に影響されないようにする
AKEOME_CHANNEL_ID = 1428304834276102260  # 本番の送信先
AKEOME_FILE = REPO_DIR / ".akeome.json"  # 予約の記録（再起動後の再開用）
JST = timezone(timedelta(hours=9))
akeome_proc = None
akeome_mode = None

def akeome_running():
    return akeome_proc is not None and akeome_proc.returncode is None

def stop_akeome():
    if akeome_running():
        akeome_proc.terminate()

#* 本番chに送信できない理由を返す（問題なければNone）
def akeome_problem():
    ch = client.get_channel(AKEOME_CHANNEL_ID)
    if ch is None:
        return "本番チャンネルが見えません。試合のサーバーへの招待と「チャンネルを見る」権限を確認してください"
    perms = ch.permissions_for(ch.guild.me)
    if not (perms.view_channel and perms.send_messages):
        return "本番チャンネルに「メッセージを送信」の権限がありません"
    return None

#* akeome.pyを起動し、終わったら結果をchannelに報告する
async def start_akeome(channel, rehearsal):
    global akeome_proc, akeome_mode
    args = [sys.executable, "-u", str(REPO_DIR / "akeome.py")]
    if rehearsal:
        args.append("--rehearsal")
    akeome_mode = "練習" if rehearsal else "本番"
    akeome_proc = await asyncio.create_subprocess_exec(
        *args, cwd=REPO_DIR, stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "DISCORD_TOKEN": TOKEN, "TEST_CH": str(channel.id),
             "MAIN_CH": str(AKEOME_CHANNEL_ID), "PYTHONIOENCODING": "utf-8"},
    )
    asyncio.create_task(report_akeome(channel, akeome_proc, akeome_mode))

async def report_akeome(channel, proc, mode):
    out, _ = await proc.communicate()
    text = out.decode("utf-8", "replace").strip()
    print(text)
    if proc.returncode is not None and proc.returncode < 0:
        return  # !akeome off や再起動で止めた場合
    if mode == "本番":
        AKEOME_FILE.unlink(missing_ok=True)
    mark = "🎍" if proc.returncode == 0 else "❌"
    await channel.send(f"{mark} あけおめ{mode}の結果\n```\n{text[-1700:]}\n```")

#* 再起動した場合、予約が残っていれば再開する
async def resume_akeome():
    if akeome_running() or not AKEOME_FILE.exists():
        return
    data = json.loads(AKEOME_FILE.read_text(encoding="utf-8"))
    channel = client.get_channel(data["channel"])
    if datetime.now(JST).year >= data["year"] or channel is None:
        AKEOME_FILE.unlink(missing_ok=True)
        return
    await start_akeome(channel, rehearsal=False)
    await channel.send("🎍 あけおめの予約を再開しました")

async def handle_akeome_command(message, action):
    channel = message.channel
    if not await is_owner(message.author):
        await channel.send("このコマンドはBotの持ち主だけが使えます")
        return
    if action == "off":
        AKEOME_FILE.unlink(missing_ok=True)
        was_running = akeome_running()
        stop_akeome()
        await channel.send("あけおめを取り消しました" if was_running else "予約はありません")
    elif action in ("test", "on"):
        if akeome_running():
            await channel.send(f"すでに{akeome_mode}が動いています。止めるには `!akeome off`")
            return
        if action == "test":
            await start_akeome(channel, rehearsal=True)
            await channel.send("🎍 練習開始。約1分後にこのチャンネルへ送信し、結果を報告します")
            return
        problem = akeome_problem()
        if problem:
            await channel.send(f"❌ {problem}")
            return
        year = datetime.now(JST).year + 1
        AKEOME_FILE.write_text(json.dumps({"year": year, "channel": channel.id}), encoding="utf-8")
        await start_akeome(channel, rehearsal=False)
        await channel.send(
            f"🎍 予約しました: {year}/1/1 0:00 に <#{AKEOME_CHANNEL_ID}> へ送信\n"
            "約45秒前から、このチャンネルで通信の測定をします")
    else:
        state = f"{akeome_mode}が待機中・実行中" if akeome_running() else "予約なし"
        await channel.send(
            f"状態: {state}\n本番ch: {akeome_problem() or '送信できます'}\n"
            "`!akeome test` 練習 / `!akeome on` 本番を予約 / `!akeome off` 取り消し")


# *ボット起動
@client.event
async def on_ready():
    print(f"ログイン成功: {client.user}")
    client.loop.create_task(check_earthquake())
    restarted_in = os.environ.pop("RESTART_CHANNEL_ID", None)
    if restarted_in and (ch := client.get_channel(int(restarted_in))):
        version = await asyncio.to_thread(git, "log", "-1", "--format=%h %s")
        await ch.send(f"✅ 再起動しました: `{version}`")
    await resume_akeome()

@client.event
async def on_message(message):
    if message.author == client.user:
        return
    # 通知先チャンネルがあるサーバー以外では反応しない
    home = client.get_channel(CHANNEL_ID)
    if home is None or message.guild != home.guild:
        return
    if message.content.strip() in ("!sync", "!pull", "!update"):
        await handle_update_command(message, message.content.strip())
        return
    words = message.content.split()
    if words and words[0] == "!akeome":
        await handle_akeome_command(message, words[1] if len(words) > 1 else "")
        return
    if message.content.strip() == "!debug":
        await message.channel.send("デバッグ: コマンドを受信しました")
    if message.content.strip() == "!quake":
        try:
            url = "https://api.p2pquake.net/v2/history?codes=551&limit=1"
            res = requests.get(url).json()
            if res:
                msg = build_quake_message(res[0])
                await message.channel.send(msg)
            else:
                await message.channel.send("地震情報が取得できませんでした")
        except Exception as e:
            print(e)
            await message.channel.send("地震情報の取得に失敗しました")

client.run(TOKEN)
