import asyncio
import logging
import os

import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()

_log_level_name = os.getenv("LOG_LEVEL", "INFO").upper()
_log_level = getattr(logging, _log_level_name, logging.INFO)

logging.basicConfig(
    level=_log_level,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _env_int(name: str, default: int | None = None) -> int:
    value = os.getenv(name)
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError(f"Missing required environment variable: {name}")
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got: {value!r}") from exc


# Single stream configuration loaded from environment:
#   MODULE      -> stream label (e.g. B, S, etc.)
#   PORT        -> local UDP port ffmpeg should read from
#   CHANNEL_ID  -> Discord voice channel ID
MODULE_CONFIG = {
    "module": os.getenv("MODULE", "B"),
    "port": _env_int("PORT", 2202),
    "channel_id": _env_int("CHANNEL_ID"),
}


class MonitorBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(command_prefix="!", intents=intents)
        self.voice_client_ref: discord.VoiceClient | None = None

    async def on_ready(self):
        logger.info(f"Logged in as {self.user}")
        logger.info(f"Message Content Intent Active: {self.intents.message_content}")

        # Give Discord a few seconds to sync guild/channel cache.
        await asyncio.sleep(5)

        try:
            channel = self.get_channel(MODULE_CONFIG["channel_id"]) or await self.fetch_channel(
                MODULE_CONFIG["channel_id"]
            )
            if channel:
                await self.start_stream()
            else:
                logger.warning(f"Could not find channel ID {MODULE_CONFIG['channel_id']}")
        except Exception as e:
            logger.exception(f"Failed to auto-start module {MODULE_CONFIG['module']}: {e}")

        if not self.maintenance_loop.is_running():
            self.maintenance_loop.start()

    async def start_stream(self):
        module_name = MODULE_CONFIG["module"]
        channel = self.get_channel(MODULE_CONFIG["channel_id"])

        if not channel:
            logger.warning(f"Could not find channel for module {module_name}")
            return

        logger.info(f"Module {module_name} connecting to {channel}")

        vc = discord.utils.get(self.voice_clients, guild=channel.guild)
        if not vc:
            vc = await channel.connect(reconnect=True)
        elif vc.channel.id != channel.id:
            await vc.move_to(channel)

        if vc.is_playing():
            vc.stop()

        source = discord.FFmpegPCMAudio(
            f"udp://127.0.0.1:{MODULE_CONFIG['port']}",
            before_options="-f s16le -ar 8000 -ac 1 -readrate 1",
            options='-filter:a "volume=1.5"',
        )

        vc.play(source, after=lambda e: logger.info(f"Stream {module_name} ended: {e}"))
        self.voice_client_ref = vc
        logger.info(f"Started monitoring module {module_name} on port {MODULE_CONFIG['port']}")

    @tasks.loop(seconds=30)
    async def maintenance_loop(self):
        """Checks if the bot is still playing; restarts if silent/stopped."""
        vc = self.voice_client_ref
        if vc and vc.is_connected() and not vc.is_playing():
            logger.warning(f"Module {MODULE_CONFIG['module']} went silent or stopped. Restarting source...")
            await self.start_stream()

    @commands.command()
    async def monitor(self, ctx):
        await self.start_stream()
        await ctx.send(
            f"Monitoring module {MODULE_CONFIG['module']} on port {MODULE_CONFIG['port']}."
        )

    async def on_message(self, message):
        logger.info(f"I saw a message: {message.content}")
        await self.process_commands(message)


token = os.getenv("DISCORD_TOKEN")
if not token:
    raise ValueError("Missing required environment variable: DISCORD_TOKEN")

bot = MonitorBot()
bot.run(token)
