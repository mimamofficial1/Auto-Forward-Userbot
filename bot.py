import time
import threading
import urllib.request
import os
import logging
from datetime import datetime, timezone, timedelta
from aiohttp import web
from pyrogram import Client
from Mrn_OfficialXForward.forward import start_forwarder, stop_forwarder
from Mrn_OfficialXForward import web_server
from Mrn_OfficialXForward.logger import send_log
from config import API_ID, API_HASH, BOT_TOKEN, TG_WORKERS, WEB_SERVER, PORT, APP_URL

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def ping_loop():
    while True:
        try:
            with urllib.request.urlopen(APP_URL, timeout=10) as response:
                if response.status == 200:
                    logger.info("✅ Ping Successful")
                else:
                    logger.error(f"⚠️ Ping Failed: {response.status}")
        except Exception as e:
            logger.debug(f"❌ Exception During Ping: {e}")
        time.sleep(300)

if APP_URL:
    threading.Thread(target=ping_loop, daemon=True).start()

async def create_server():
    try:
        app = web.AppRunner(await web_server())
        await app.setup()
        await web.TCPSite(app, "0.0.0.0", PORT).start()
        logger.info(f"Web server started on port {PORT}")
    except Exception as e:
        logger.error(f"Failed to start web server: {e}")


async def send_restart_message(client):
    """Bot start hote hi LOG_CHANNEL mein 'Bot Restarted' message bhejo (LOG_CHANNEL na ho to skip)."""
    tz_name = os.environ.get("TIMEZONE", "Asia/Kolkata")
    version = os.environ.get("BOT_VERSION", "v2.7.1")
    build   = os.environ.get("BUILD_STATUS", "Stable")
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(tz_name))
    except Exception:
        now, tz_name = datetime.now(timezone(timedelta(hours=5, minutes=30))), "Asia/Kolkata"
    await send_log(client, "\n".join([
        "🔄 <b>Bot Restarted!</b>",
        "",
        "📅 <b>Date</b> : " + now.strftime("%Y-%m-%d"),
        "⏰ <b>Time</b> : " + now.strftime("%I:%M:%S %p"),
        "🌐 <b>Timezone</b> : " + tz_name,
        "🛠 <b>Build Status</b> : " + version + " [ " + build + " ]",
    ]))


class Bot(Client):
    def __init__(self):
        super().__init__(
            "Mrn_OfficialXForwardBot",
            api_id=API_ID,
            api_hash=API_HASH,
            bot_token=BOT_TOKEN,
            workers=TG_WORKERS,
            sleep_threshold=10,
            plugins={"root": "Mrn_OfficialXForward"}
        )

    async def start(self, *args, **kwargs):
        await super().start(*args, **kwargs)
        me = await self.get_me()
        logger.info(f"Bot Started! Name: {me.first_name} (@{me.username})")

        if WEB_SERVER:
            await create_server()

        # start forwarder workers (safe for different Pyrogram versions)
        await start_forwarder(self)
        tasks = getattr(self, "_queue_tasks", [])
        logger.info(f"✅ Auto Forwarding Started — workers: {len(tasks)}")

        try:
            from Mrn_OfficialXForward.fontstyle import load_font
            await load_font()           # saved font (/font) wapas lagao
        except Exception as e:
            logger.warning(f"Font load failed: {e}")

        try:
            await send_restart_message(self)
        except Exception as e:
            logger.warning(f"Restart message failed: {e}")

        try:
            from Mrn_OfficialXForward.qualityorder import resume_held
            await resume_held(self)     # restart se pehle roki hui qualities wapas bhejo
        except Exception as e:
            logger.warning(f"Quality-hold resume failed: {e}")

        try:
            from Mrn_OfficialXForward.oldforward import resume_jobs
            await resume_jobs(self)     # adhoore Old Forward jobs wahin se aage chalenge
        except Exception as e:
            logger.warning(f"Old-forward resume failed: {e}")

    async def stop(self, *args, **kwargs):
        logger.info("🛑 Stopping Auto Forwarding...")
        await stop_forwarder(self)
        await super().stop(*args, **kwargs)
        logger.info("Bot Stopped")

if __name__ == '__main__':
    Bot().run()
