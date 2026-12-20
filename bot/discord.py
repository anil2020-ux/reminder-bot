import logging

import discord
from discord import app_commands

from .commands import execute
from .scheduler import ClosedDM


class Client(discord.Client):
    def __init__(self, factory):
        super().__init__(intents=discord.Intents(guilds=True, members=True))
        tree = app_commands.CommandTree(self)
        self.tree = tree
        tasks = app_commands.Group(
            name="task", description="Manage group reminders", guild_only=True
        )
        tree.add_command(tasks)

        async def run(i, action, raw):
            await i.response.defer(ephemeral=True)
            try:
                result = execute(
                    factory,
                    "discord",
                    i.guild_id,
                    i.channel_id,
                    i.user.id,
                    i.user.display_name,
                    i.permissions.manage_guild,
                    action,
                    raw,
                )
            except Exception:
                logging.getLogger(__name__).exception("Discord command failed")
                result = "Command failed. Check server logs."
            for start in range(0, len(result), 1800):
                await i.followup.send(
                    result[start : start + 1800],
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )

        @tasks.command(
            description="Create a task with title=... assigned=... due=YYYY-MM-DDTHH:MM"
        )
        async def add(interaction: discord.Interaction, fields: str):
            await run(interaction, "add", fields)

        @tasks.command(description="Change task fields using key=value")
        async def edit(interaction: discord.Interaction, task_id: int, fields: str):
            await run(interaction, "edit", f"{task_id} {fields}")

        @tasks.command(name="list", description="Use all, mine, upcoming or member ID")
        async def listing(interaction: discord.Interaction, scope: str = "all"):
            await run(interaction, "list", scope)

        def register(action):
            @tasks.command(name=action, description=f"{action.capitalize()} a task")
            async def change(interaction: discord.Interaction, task_id: int):
                await run(interaction, action, str(task_id))

        for action in ("done", "skip", "delete"):
            register(action)

        @tree.command(description="Configure group, link chats or manage members")
        @app_commands.guild_only()
        async def settings(interaction: discord.Interaction, options: str = ""):
            await run(interaction, "settings", options)

    async def setup_hook(self):
        await self.tree.sync()

    async def send(self, channel, data):
        uid = data["recipient"]
        dm = channel == "discord_dm"
        target = await self.fetch_user(uid) if dm else self.get_partial_messageable(uid)
        users = [discord.Object(data["mention"])] if data["mention"] else False
        try:
            await target.send(
                data["text"],
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=users
                ),
            )
        except discord.Forbidden as exc:
            if dm:
                raise ClosedDM from exc
            raise
