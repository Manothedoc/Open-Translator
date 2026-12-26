import asyncio
import json
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands
from deep_translator import GoogleTranslator
from dotenv import load_dotenv
from langdetect import DetectorFactory, LangDetectException, detect

# Make language detection deterministic across short messages
DetectorFactory.seed = 0

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise ValueError("Missing DISCORD_TOKEN environment variable.")

CONFIG_FILE = Path("channels.json")

# Cache channel webhooks to stay fast and avoid rate limits
webhook_cache: dict[int, discord.Webhook] = {}


def load_config() -> dict[str, str]:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_config(data: dict[str, str]) -> None:
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


channel_languages: dict[str, str] = load_config()

# Configure intents
intents = discord.Intents.default()
intents.message_content = True  # Required to read chat messages for translation

bot = commands.Bot(command_prefix="!", intents=intents)


def sanitize_webhook_name(name: str) -> str:
    """Discord webhook usernames cannot contain 'discord' or 'clyde' and max 80 chars."""
    cleaned = name.replace("discord", "disc").replace("Discord", "Disc")
    cleaned = cleaned.replace("clyde", "clyd").replace("Clyde", "Clyd")
    return cleaned[:80] if cleaned.strip() else "Translator"


def detect_and_translate(text: str, target_lang: str) -> tuple[str | None, str | None]:
    """
    Detects source language and translates to target_lang using GoogleTranslator.
    Returns (detected_lang, translated_text) or (None, None) if no translation is needed.
    """
    stripped = text.strip()
    if len(stripped) < 2:
        return None, None

    try:
        detected = detect(stripped).lower()
    except LangDetectException:
        detected = "auto"

    # Normalize common codes (e.g., zh-cn vs zh-CN)
    norm_detected = detected.split("-")[0]
    norm_target = target_lang.lower().split("-")[0]

    # Skip if the message is already in the target language
    if detected != "auto" and norm_detected == norm_target:
        return detected, None

    try:
        translated = GoogleTranslator(source="auto", target=target_lang).translate(stripped)
    except Exception:
        return None, None

    if not translated or translated.strip().lower() == stripped.lower():
        return detected, None

    return detected, translated.strip()


async def get_channel_webhook(channel: discord.TextChannel) -> discord.Webhook | None:
    if channel.id in webhook_cache:
        return webhook_cache[channel.id]

    try:
        webhooks = await channel.webhooks()
        for wh in webhooks:
            if wh.user == bot.user:
                webhook_cache[channel.id] = wh
                return wh
        wh = await channel.create_webhook(name="AutoTranslator")
        webhook_cache[channel.id] = wh
        return wh
    except discord.Forbidden:
        return None


@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"Logged in as {bot.user} (ID: {bot.user.id}) — Ready!")


@bot.event
async def on_message(message: discord.Message):
    # Ignore bots, webhooks, and DMs
    if message.author.bot or message.webhook_id is not None or not message.guild:
        return

    target_lang = channel_languages.get(str(message.channel.id))
    if not target_lang:
        await bot.process_commands(message)
        return

    # Ignore pure commands, URLs, or empty messages
    content = message.content.strip()
    if not content or content.startswith(("/", "!", "http://", "https://")):
        return

    # Run blocking translation in a worker thread so the bot stays responsive
    detected, translated = await asyncio.to_thread(detect_and_translate, content, target_lang)

    if translated:
        badge = f"`[{detected.upper()} → {target_lang.upper()}]` " if detected and detected != "auto" else ""
        webhook = await get_channel_webhook(message.channel)

        if webhook:
            await webhook.send(
                content=f"{badge}{translated}",
                username=sanitize_webhook_name(message.author.display_name),
                avatar_url=message.author.display_avatar.url,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            # Fallback if the bot lacks Manage Webhooks permission
            await message.reply(
                f"{badge}{translated}",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    await bot.process_commands(message)


# --- Slash Commands ---

@bot.tree.command(name="autotranslate", description="Auto-detect and translate all messages in this channel.")
@app_commands.describe(language="Target language code (e.g., en, es, fr, de, ja, ko, zh-CN, pt, ru, ar)")
@app_commands.checks.has_permissions(manage_channels=True)
async def autotranslate(interaction: discord.Interaction, language: str):
    code = language.strip()
    # Quick validation against GoogleTranslator
    try:
        GoogleTranslator(source="auto", target=code)
    except Exception:
        await interaction.response.send_message(
            f"❌ `{code}` is not a valid language code. Try codes like `en`, `es`, `fr`, `de`, `ja`, `ko`, `zh-CN`, `pt`.",
            ephemeral=True,
        )
        return

    channel_languages[str(interaction.channel_id)] = code
    save_config(channel_languages)
    await interaction.response.send_message(
        f"✅ Auto-translation enabled in {interaction.channel.mention}! Messages in other languages will be translated to **`{code}`**.",
        ephemeral=False,
    )


@bot.tree.command(name="stoptranslate", description="Disable auto-translation in this channel.")
@app_commands.checks.has_permissions(manage_channels=True)
async def stoptranslate(interaction: discord.Interaction):
    removed = channel_languages.pop(str(interaction.channel_id), None)
    save_config(channel_languages)
    if removed:
        await interaction.response.send_message("🛑 Auto-translation disabled in this channel.")
    else:
        await interaction.response.send_message("ℹ️ Auto-translation wasn't enabled here.", ephemeral=True)


@bot.tree.command(name="tr", description="Manually translate a piece of text to a target language.")
@app_commands.describe(language="Target language code (e.g., en, es, ja)", text="Text to translate")
async def tr(interaction: discord.Interaction, language: str, text: str):
    await interaction.response.defer(thinking=True)
    detected, translated = await asyncio.to_thread(detect_and_translate, text, language.strip())
    if not translated:
        await interaction.followup.send(f"No translation needed (or text is already in `{language}`).")
        return
    await interaction.followup.send(f"**`[{detected.upper()} → {language.upper()}]`** {translated}")


bot.run(TOKEN)
