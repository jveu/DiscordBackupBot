import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", "./backups")).resolve()

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing from .env")

if not GUILD_ID:
    raise RuntimeError("GUILD_ID is missing from .env")

try:
    GUILD_ID = int(GUILD_ID)
except ValueError:
    raise RuntimeError("GUILD_ID must be a Discord server ID.")

BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def safe_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip())
    name = re.sub(r"-{2,}", "-", name).strip("-")
    return name[:80] or "backup"


def backup_file(name: str) -> Path:
    return BACKUP_DIR / f"{safe_name(name)}.json"


def assets_dir(name: str) -> Path:
    return BACKUP_DIR / f"{safe_name(name)}-assets"


def permission_overwrite_data(overwrite: discord.PermissionOverwrite, target_id: int, target_type: int):
    allow, deny = overwrite.pair()
    return {
        "id": target_id,
        "type": target_type,
        "allow": allow.value,
        "deny": deny.value,
    }


async def download_file(url: str, destination: Path):
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            response.raise_for_status()
            destination.write_bytes(await response.read())


async def create_backup(guild: discord.Guild, requested_name: str | None):
    timestamp = datetime.now(timezone.utc)
    default = f"{safe_name(guild.name)}-{timestamp.strftime('%Y%m%d-%H%M%S')}"
    name = safe_name(requested_name or default)

    destination = backup_file(name)
    if destination.exists():
        raise ValueError(f'A backup named "{name}" already exists.')

    asset_dir = assets_dir(name)
    asset_dir.mkdir(parents=True, exist_ok=True)

    roles = []
    for role in sorted(guild.roles, key=lambda r: r.position):
        roles.append({
            "id": role.id,
            "name": role.name,
            "colour": role.colour.value,
            "hoist": role.hoist,
            "position": role.position,
            "permissions": role.permissions.value,
            "mentionable": role.mentionable,
            "managed": role.managed,
        })

    channels = []
    for channel in sorted(guild.channels, key=lambda c: (c.position, c.id)):
        data = {
            "id": channel.id,
            "name": channel.name,
            "type": channel.type.value,
            "position": channel.position,
            "category_id": channel.category_id,
            "overwrites": [],
        }

        for target, overwrite in channel.overwrites.items():
            target_type = 0 if isinstance(target, discord.Role) else 1
            data["overwrites"].append(
                permission_overwrite_data(overwrite, target.id, target_type)
            )

        if isinstance(channel, discord.TextChannel):
            data.update({
                "topic": channel.topic,
                "nsfw": channel.nsfw,
                "slowmode_delay": channel.slowmode_delay,
                "default_auto_archive_duration": channel.default_auto_archive_duration,
            })

        elif isinstance(channel, discord.VoiceChannel):
            data.update({
                "bitrate": channel.bitrate,
                "user_limit": channel.user_limit,
                "rtc_region": channel.rtc_region,
            })

        elif isinstance(channel, discord.StageChannel):
            data.update({
                "bitrate": channel.bitrate,
                "user_limit": channel.user_limit,
                "rtc_region": channel.rtc_region,
            })

        elif isinstance(channel, discord.ForumChannel):
            data.update({
                "topic": channel.topic,
                "nsfw": channel.nsfw,
                "slowmode_delay": channel.slowmode_delay,
                "default_auto_archive_duration": channel.default_auto_archive_duration,
                "default_thread_slowmode_delay": channel.default_thread_slowmode_delay,
                "default_sort_order": (
                    channel.default_sort_order.value
                    if channel.default_sort_order else None
                ),
                "default_layout": (
                    channel.default_layout.value
                    if channel.default_layout else None
                ),
                "available_tags": [
                    {
                        "name": tag.name,
                        "moderated": tag.moderated,
                        "emoji_id": tag.emoji_id,
                        "emoji_name": tag.emoji_name,
                    }
                    for tag in channel.available_tags
                ],
            })

        channels.append(data)

    emojis = []
    for emoji in guild.emojis:
        filename = None
        if emoji.url:
            extension = "gif" if emoji.animated else "png"
            filename = f"emoji-{emoji.id}.{extension}"
            try:
                await download_file(str(emoji.url), asset_dir / filename)
            except Exception as exc:
                print(f"Could not download emoji {emoji.name}: {exc}")
                filename = None

        emojis.append({
            "id": emoji.id,
            "name": emoji.name,
            "animated": emoji.animated,
            "managed": emoji.managed,
            "filename": filename,
        })

    backup = {
        "schema_version": 1,
        "created_at": timestamp.isoformat(),
        "source_guild": {
            "id": guild.id,
            "name": guild.name,
            "icon_url": str(guild.icon.url) if guild.icon else None,
        },
        "settings": {
            "name": guild.name,
            "verification_level": guild.verification_level.value,
            "default_notifications": guild.default_notifications.value,
            "explicit_content_filter": guild.explicit_content_filter.value,
            "afk_timeout": guild.afk_timeout,
            "afk_channel_id": guild.afk_channel_id,
            "system_channel_id": guild.system_channel_id,
            "rules_channel_id": guild.rules_channel_id,
            "public_updates_channel_id": guild.public_updates_channel_id,
        },
        "roles": roles,
        "channels": channels,
        "emojis": emojis,
    }

    destination.write_text(json.dumps(backup, indent=2), encoding="utf-8")
    return name, backup


def load_backup(name: str):
    path = backup_file(name)
    if not path.exists():
        raise ValueError(f'Backup "{name}" was not found.')
    return json.loads(path.read_text(encoding="utf-8"))


def list_backups():
    results = []
    for path in BACKUP_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            results.append({
                "name": path.stem,
                "created_at": data.get("created_at", ""),
                "channels": len(data.get("channels", [])),
                "roles": len(data.get("roles", [])),
            })
        except (OSError, json.JSONDecodeError):
            continue

    return sorted(results, key=lambda x: x["created_at"], reverse=True)


async def restore_backup(guild: discord.Guild, name: str):
    backup = load_backup(name)

    role_map = {int(backup["source_guild"]["id"]): guild.id}

    # Restore roles first.
    for role_data in sorted(
        backup.get("roles", []),
        key=lambda r: r["position"]
    ):
        if role_data.get("managed") or role_data["id"] == backup["source_guild"]["id"]:
            continue

        existing = discord.utils.find(
            lambda r: not r.managed and r.name == role_data["name"],
            guild.roles
        )

        if existing:
            role = existing
        else:
            role = await guild.create_role(
                name=role_data["name"],
                colour=discord.Colour(role_data["colour"]),
                hoist=role_data["hoist"],
                permissions=discord.Permissions(role_data["permissions"]),
                mentionable=role_data["mentionable"],
                reason=f"Backup restore: {name}",
            )

        role_map[role_data["id"]] = role.id

    channel_map = {}

    # Categories first.
    category_data = [
        c for c in backup.get("channels", [])
        if c["type"] == discord.ChannelType.category.value
    ]

    for data in sorted(category_data, key=lambda c: c["position"]):
        existing = discord.utils.find(
            lambda c: c.category is None
            and isinstance(c, discord.CategoryChannel)
            and c.name == data["name"],
            guild.channels
        )

        category = existing or await guild.create_category(
            data["name"],
            reason=f"Backup restore: {name}"
        )
        channel_map[data["id"]] = category.id
        await restore_overwrites(category, data.get("overwrites", []), role_map, guild.id)

    # Restore normal channels.
    normal = [
        c for c in backup.get("channels", [])
        if c["type"] != discord.ChannelType.category.value
    ]

    for data in sorted(normal, key=lambda c: c["position"]):
        channel_type = discord.ChannelType(data["type"])
        parent_id = channel_map.get(data.get("category_id"))
        existing = discord.utils.find(
            lambda c: c.name == data["name"] and c.type == channel_type,
            guild.channels
        )

        if existing:
            channel = existing
        else:
            kwargs = {
                "name": data["name"],
                "reason": f"Backup restore: {name}",
            }
            if parent_id:
                kwargs["category"] = guild.get_channel(parent_id)

            if isinstance(channel_type, discord.ChannelType):
                if channel_type == discord.ChannelType.text:
                    kwargs.update({
                        "topic": data.get("topic"),
                        "nsfw": data.get("nsfw", False),
                        "slowmode_delay": data.get("slowmode_delay", 0),
                    })
                elif channel_type == discord.ChannelType.news:
                    kwargs.update({
                        "topic": data.get("topic"),
                        "nsfw": data.get("nsfw", False),
                        "slowmode_delay": data.get("slowmode_delay", 0),
                    })
                elif channel_type == discord.ChannelType.voice:
                    kwargs.update({
                        "bitrate": data.get("bitrate", 64000),
                        "user_limit": data.get("user_limit", 0),
                        "rtc_region": data.get("rtc_region"),
                    })
                elif channel_type == discord.ChannelType.stage_voice:
                    kwargs.update({
                        "bitrate": data.get("bitrate", 64000),
                        "user_limit": data.get("user_limit", 0),
                        "rtc_region": data.get("rtc_region"),
                    })

            try:
                channel = await guild.create_channel(channel_type, **kwargs)
            except Exception as exc:
                print(f"Could not create {data['name']}: {exc}")
                continue

        channel_map[data["id"]] = channel.id
        await restore_overwrites(channel, data.get("overwrites", []), role_map, guild.id)

    # Restore positions after everything exists.
    for data in backup.get("channels", []):
        channel_id = channel_map.get(data["id"])
        if not channel_id:
            continue
        channel = guild.get_channel(channel_id)
        if channel:
            try:
                await channel.edit(position=data["position"])
            except discord.HTTPException:
                pass

    # Restore role positions.
    for role_data in backup.get("roles", []):
        new_id = role_map.get(role_data["id"])
        if not new_id:
            continue
        role = guild.get_role(new_id)
        if role and not role.managed:
            try:
                await role.edit(position=role_data["position"], reason=f"Backup restore: {name}")
            except discord.HTTPException:
                pass

    # Restore basic guild settings where Discord allows it.
    settings = backup.get("settings", {})
    try:
        await guild.edit(
            name=settings.get("name", guild.name),
            verification_level=discord.VerificationLevel(
                settings.get("verification_level", guild.verification_level.value)
            ),
            default_notifications=discord.NotificationLevel(
                settings.get("default_notifications", guild.default_notifications.value)
            ),
            explicit_content_filter=discord.ContentFilter(
                settings.get("explicit_content_filter", guild.explicit_content_filter.value)
            ),
            afk_timeout=settings.get("afk_timeout", guild.afk_timeout),
            reason=f"Backup restore: {name}",
        )
    except Exception as exc:
        print(f"Could not restore all server settings: {exc}")

    # Restore emojis.
    asset_dir = assets_dir(name)
    emoji_count = 0

    for emoji_data in backup.get("emojis", []):
        if emoji_data.get("managed"):
            continue

        if discord.utils.get(guild.emojis, name=emoji_data["name"]):
            continue

        filename = emoji_data.get("filename")
        if not filename:
            continue

        file_path = asset_dir / filename
        if not file_path.exists():
            continue

        try:
            with file_path.open("rb") as fp:
                await guild.create_custom_emoji(
                    name=emoji_data["name"],
                    image=fp.read(),
                    reason=f"Backup restore: {name}",
                )
            emoji_count += 1
        except Exception as exc:
            print(f"Could not restore emoji {emoji_data['name']}: {exc}")

    return {
        "channels": len(channel_map),
        "roles": max(0, len(role_map) - 1),
        "emojis": emoji_count,
    }


async def restore_overwrites(channel, overwrites, role_map, guild_id):
    for overwrite in overwrites:
        old_id = int(overwrite["id"])
        target_id = guild_id if old_id == guild_id else role_map.get(old_id)
        if not target_id:
            continue

        target = channel.guild.get_role(target_id)
        if not target:
            continue

        allow = discord.Permissions(overwrite["allow"])
        deny = discord.Permissions(overwrite["deny"])

        try:
            await channel.set_permissions(
                target,
                overwrite=discord.PermissionOverwrite.from_pair(allow, deny),
                reason="Backup restore",
            )
        except discord.HTTPException:
            pass


class BackupBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.none()
        intents.guilds = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None,
        )

    async def setup_hook(self):
        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)


bot = BackupBot()


def admin_only():
    async def predicate(interaction: discord.Interaction):
        if not interaction.guild:
            raise app_commands.CheckFailure("This command can only be used in a server.")
        if not interaction.user.guild_permissions.administrator:
            raise app_commands.CheckFailure(
                "You need Administrator permission to use backup commands."
            )
        return True

    return app_commands.check(predicate)


backup_group = app_commands.Group(
    name="backup",
    description="Create and manage server backups."
)


@backup_group.command(name="create", description="Create a server backup.")
@app_commands.describe(name="Optional name for the backup.")
@admin_only()
async def backup_create(interaction: discord.Interaction, name: str | None = None):
    await interaction.response.defer(ephemeral=True)

    try:
        backup_name, data = await create_backup(interaction.guild, name)
        await interaction.followup.send(
            f"✅ **Backup created:** `{backup_name}`\n"
            f"Channels: **{len(data['channels'])}** • "
            f"Roles: **{len(data['roles'])}** • "
            f"Emojis: **{len(data['emojis'])}**",
            ephemeral=True,
        )
    except Exception as exc:
        await interaction.followup.send(f"❌ {exc}", ephemeral=True)


@backup_group.command(name="list", description="List available server backups.")
@admin_only()
async def backup_list(interaction: discord.Interaction):
    backups = list_backups()

    if not backups:
        await interaction.response.send_message(
            "📦 No backups have been created yet.",
            ephemeral=True,
        )
        return

    lines = []
    for item in backups[:20]:
        try:
            timestamp = int(datetime.fromisoformat(
                item["created_at"].replace("Z", "+00:00")
            ).timestamp())
            date = f"<t:{timestamp}:R>"
        except Exception:
            date = item["created_at"]

        lines.append(
            f"**`{item['name']}`** — {date} — "
            f"{item['channels']} channels, {item['roles']} roles"
        )

    await interaction.response.send_message(
        "📦 **Available Backups**\n\n" + "\n".join(lines),
        ephemeral=True,
    )


@backup_group.command(name="restore", description="Restore a server backup.")
@app_commands.describe(name="Name of the backup to restore.")
@admin_only()
async def backup_restore(interaction: discord.Interaction, name: str):
    await interaction.response.defer(ephemeral=True)

    try:
        result = await restore_backup(interaction.guild, name)
        await interaction.followup.send(
            f"✅ **Restore completed:** `{safe_name(name)}`\n"
            f"Channels processed: **{result['channels']}**\n"
            f"Roles processed: **{result['roles']}**\n"
            f"Emojis restored: **{result['emojis']}**\n\n"
            f"Existing channels and roles were not automatically deleted.",
            ephemeral=True,
        )
    except Exception as exc:
        await interaction.followup.send(f"❌ {exc}", ephemeral=True)


@backup_group.command(name="delete", description="Delete a server backup.")
@app_commands.describe(name="Name of the backup to delete.")
@admin_only()
async def backup_delete(interaction: discord.Interaction, name: str):
    path = backup_file(name)

    if not path.exists():
        await interaction.response.send_message(
            f"❌ Backup `{safe_name(name)}` was not found.",
            ephemeral=True,
        )
        return

    path.unlink()
    asset_dir = assets_dir(name)
    if asset_dir.exists():
        import shutil
        shutil.rmtree(asset_dir)

    await interaction.response.send_message(
        f"🗑️ Deleted backup `{safe_name(name)}`.",
        ephemeral=True,
    )


bot.tree.add_command(backup_group)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print(f"Connected to {len(bot.guilds)} server(s).")
    print(f"Backup directory: {BACKUP_DIR}")


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        message = str(error) or "You do not have permission to use this command."
    else:
        print(f"Command error: {error}")
        message = "An unexpected error occurred."

    if interaction.response.is_done():
        await interaction.followup.send(f"❌ {message}", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ {message}", ephemeral=True)


if __name__ == "__main__":
    bot.run(TOKEN)
