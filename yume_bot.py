"""Yumeship server bot: verification, tickets and partnerships.
Setup: pip install -U discord.py
Turn on "Server Members Intent" in the Discord developer portal.
Set the DISCORD_TOKEN environment variable, fill in the IDs, then run /panel.
"""
import difflib
import os
import re
import sqlite3

import discord
from discord import app_commands

# ---------- settings ----------
VERIFIED_ROLE = 0       # role given when verified
STAFF_ROLE = 0          # role that sees tickets
TICKET_CATEGORY = 0     # category for ticket channels
PARTNER_CHANNEL = 0     # channel where partner ads are posted
PING_ON_DUPLICATE = True
MATCH_STRICTNESS = 0.85  # 1.0 = exact matches only
# troll answers: whole words or phrases, lowercase. Add your own.
BLOCKED = ["poop", "pee", "fart", "toilet", "skibidi",
           "donald trump", "trump", "joe biden", "biden", "kamala harris",
           "barack obama", "obama", "vladimir putin", "putin"]
OUR_AD = """♡ **[SERVER NAME]**
*a cozy yumeship server*
✦ no doubling yumes
[your invite link]"""

db = sqlite3.connect("yume.db")
db.execute("CREATE TABLE IF NOT EXISTS claims (guild INTEGER, user INTEGER, "
           "name TEXT, source TEXT, PRIMARY KEY (guild, user))")
db.execute("CREATE TABLE IF NOT EXISTS partners (guild INTEGER, partner INTEGER, "
           "PRIMARY KEY (guild, partner))")
db.execute("CREATE TABLE IF NOT EXISTS pending (channel INTEGER PRIMARY KEY, "
           "user INTEGER, name TEXT, source TEXT)")


def clean(text):
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def is_blocked(*answers):
    return any(f" {word} " in f" {answer} "
               for answer in answers for word in BLOCKED)


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() >= MATCH_STRICTNESS


def is_taken(guild_id, user_id, name, source):
    rows = db.execute("SELECT name, source FROM claims WHERE guild=? AND user!=?",
                      (guild_id, user_id))
    # sorted() catches "Last First" against "First Last"
    key = " ".join(sorted(name.split()))
    return any(similar(key, " ".join(sorted(n.split()))) and similar(source, s)
               for n, s in rows)


async def open_ticket(interaction, reason, ping):
    guild, user = interaction.guild, interaction.user
    topic = f"ticket:{user.id}"
    channel = discord.utils.get(guild.text_channels, topic=topic)
    if channel is None:
        see = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        channel = await guild.create_text_channel(
            f"ticket-{user.name}",
            category=guild.get_channel(TICKET_CATEGORY),
            topic=topic,
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.get_role(STAFF_ROLE): see,
                guild.me: see,
                user: see,
            })
    mention = f"<@&{STAFF_ROLE}> " if ping else ""
    await channel.send(
        f"{mention}{user.mention}: {reason}", view=CloseView(),
        allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=True, users=[user]))
    return channel


class VerifyForm(discord.ui.Modal, title="Claim your yume"):
    name = discord.ui.TextInput(label="Yume's full name", max_length=80)
    source = discord.ui.TextInput(label="Source (full title)", max_length=80)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)
        guild, user = interaction.guild, interaction.user
        name, source = clean(self.name.value), clean(self.source.value)

        if is_blocked(name, source):
            await interaction.followup.send(
                "That answer isn't allowed. Please enter a real yume.",
                ephemeral=True)
            return

        if not name or not source or is_taken(guild.id, user.id, name, source):
            channel = await open_ticket(
                interaction,
                f"needs a check for **{discord.utils.escape_markdown(self.name.value)}** "
                f"({discord.utils.escape_markdown(self.source.value)})",
                PING_ON_DUPLICATE)
            with db:
                db.execute("INSERT OR REPLACE INTO pending VALUES (?,?,?,?)",
                           (channel.id, user.id, name, source))
            await interaction.followup.send(
                f"That may already be claimed. Head to {channel.mention}", ephemeral=True)
            return

        # no await between the check and this save, so two people can't both claim
        with db:
            db.execute("INSERT OR REPLACE INTO claims VALUES (?,?,?,?)",
                       (guild.id, user.id, name, source))
        await user.add_roles(guild.get_role(VERIFIED_ROLE))
        await interaction.followup.send("Verified! ♡", ephemeral=True)


class PartnerForm(discord.ui.Modal, title="Partnership"):
    invite = discord.ui.TextInput(label="Permanent invite link")
    ad = discord.ui.TextInput(label="Your server's ad",
                              style=discord.TextStyle.paragraph, max_length=1500)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)

        async def reply(text):
            await interaction.followup.send(text, ephemeral=True)

        try:
            invite = await interaction.client.fetch_invite(self.invite.value.strip())
        except discord.HTTPException:
            return await reply("That invite doesn't work.")
        if invite.guild is None or invite.max_age or invite.expires_at:
            return await reply("Please send a server invite that never expires.")

        links = re.findall(r"(?:discord\.gg|discord(?:app)?\.com/invite)/([\w-]+)",
                           self.ad.value, re.I)
        if any(code != invite.code for code in links):
            return await reply("Your ad can only contain the invite you entered.")

        key = (interaction.guild.id, invite.guild.id)
        if db.execute("SELECT 1 FROM partners WHERE guild=? AND partner=?", key).fetchone():
            return await reply("We're already partnered with that server.")
        with db:
            db.execute("INSERT INTO partners VALUES (?,?)", key)

        channel = interaction.guild.get_channel(PARTNER_CHANNEL)
        await channel.send(f"{self.ad.value}\n{invite.url}",
                           allowed_mentions=discord.AllowedMentions.none())
        await reply(f"Posted! Here's our ad to share in your server:\n\n{OUR_AD}")


class Panel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify ♡", custom_id="panel:verify",
                       style=discord.ButtonStyle.primary)
    async def verify(self, interaction, button):
        await interaction.response.send_modal(VerifyForm())

    @discord.ui.button(label="Partner ✦", custom_id="panel:partner")
    async def partner(self, interaction, button):
        await interaction.response.send_modal(PartnerForm())


class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Approve ♡", custom_id="ticket:approve",
                       style=discord.ButtonStyle.success)
    async def approve(self, interaction, button):
        if interaction.user.get_role(STAFF_ROLE) is None:
            return await interaction.response.send_message(
                "Only staff can approve.", ephemeral=True)
        row = db.execute("SELECT user, name, source FROM pending WHERE channel=?",
                         (interaction.channel.id,)).fetchone()
        member = row and interaction.guild.get_member(row[0])
        if member is None:
            return await interaction.response.send_message(
                "Nothing to approve here, or they've left.", ephemeral=True)
        await member.add_roles(interaction.guild.get_role(VERIFIED_ROLE))
        with db:
            db.execute("INSERT OR REPLACE INTO claims VALUES (?,?,?,?)",
                       (interaction.guild.id, *row))
            db.execute("DELETE FROM pending WHERE channel=?",
                       (interaction.channel.id,))
        await interaction.response.send_message(
            f"{member.mention} is verified and added to the yume list ♡")

    @discord.ui.button(label="Close ticket", custom_id="ticket:close",
                       style=discord.ButtonStyle.danger)
    async def close(self, interaction, button):
        if interaction.user.get_role(STAFF_ROLE) is None:
            return await interaction.response.send_message(
                "Only staff can close tickets.", ephemeral=True)
        await interaction.channel.delete()


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        # keeps old panels working after restarts and updates
        self.add_view(Panel())
        self.add_view(CloseView())
        await self.tree.sync()

    async def on_member_remove(self, member):
        with db:
            db.execute("DELETE FROM claims WHERE guild=? AND user=?",
                       (member.guild.id, member.id))


bot = Bot()


@bot.tree.command(description="Post the verify and partner panel")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def panel(interaction: discord.Interaction):
    await interaction.channel.send(
        "♡ **Welcome!** Claim your yume to get verified, or partner with us.",
        view=Panel())
    await interaction.response.send_message("Panel posted.", ephemeral=True)


@bot.tree.command(description="See which yumes are claimed")
@app_commands.guild_only()
async def yumes(interaction: discord.Interaction):
    rows = db.execute("SELECT name, source, user FROM claims WHERE guild=? "
                      "ORDER BY source, name", (interaction.guild.id,)).fetchall()
    pages = [""]
    for name, source, user in rows:
        line = f"♡ {name.title()} ({source.title()}): <@{user}>\n"
        if len(pages[-1]) + len(line) > 1900:
            pages.append("")
        pages[-1] += line
    await interaction.response.defer(ephemeral=True)
    for page in pages:
        await interaction.followup.send(
            page or "No yumes claimed yet.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


bot.run(os.environ["DISCORD_TOKEN"])
"""Yumeship server bot: verification, tickets and partnerships.
Setup: pip install -U discord.py
Turn on "Server Members Intent" in the Discord developer portal.
Set the DISCORD_TOKEN environment variable, fill in the IDs, then run /panel.
"""
import difflib
import os
import re
import sqlite3

import discord
from discord import app_commands

# ---------- settings ----------
VERIFIED_ROLE = 0       # role given when verified
STAFF_ROLE = 0          # role that sees tickets
TICKET_CATEGORY = 0     # category for ticket channels
PARTNER_CHANNEL = 0     # channel where partner ads are posted
PING_ON_DUPLICATE = True
MATCH_STRICTNESS = 0.85  # 1.0 = exact matches only
# troll answers: whole words or phrases, lowercase. Add your own.
BLOCKED = ["poop", "pee", "fart", "toilet", "skibidi",
           "donald trump", "trump", "joe biden", "biden", "kamala harris",
           "barack obama", "obama", "vladimir putin", "putin"]
OUR_AD = """♡ **[SERVER NAME]**
*a cozy yumeship server*
✦ no doubling yumes
[your invite link]"""

db = sqlite3.connect("yume.db")
db.execute("CREATE TABLE IF NOT EXISTS claims (guild INTEGER, user INTEGER, "
           "name TEXT, source TEXT, PRIMARY KEY (guild, user))")
db.execute("CREATE TABLE IF NOT EXISTS partners (guild INTEGER, partner INTEGER, "
           "PRIMARY KEY (guild, partner))")
db.execute("CREATE TABLE IF NOT EXISTS pending (channel INTEGER PRIMARY KEY, "
           "user INTEGER, name TEXT, source TEXT)")


def clean(text):
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def is_blocked(*answers):
    return any(f" {word} " in f" {answer} "
               for answer in answers for word in BLOCKED)


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() >= MATCH_STRICTNESS


def is_taken(guild_id, user_id, name, source):
    rows = db.execute("SELECT name, source FROM claims WHERE guild=? AND user!=?",
                      (guild_id, user_id))
    # sorted() catches "Last First" against "First Last"
    key = " ".join(sorted(name.split()))
    return any(similar(key, " ".join(sorted(n.split()))) and similar(source, s)
               for n, s in rows)


async def open_ticket(interaction, reason, ping):
    guild, user = interaction.guild, interaction.user
    topic = f"ticket:{user.id}"
    channel = discord.utils.get(guild.text_channels, topic=topic)
    if channel is None:
        see = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        channel = await guild.create_text_channel(
            f"ticket-{user.name}",
            category=guild.get_channel(TICKET_CATEGORY),
            topic=topic,
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.get_role(STAFF_ROLE): see,
                guild.me: see,
                user: see,
            })
    mention = f"<@&{STAFF_ROLE}> " if ping else ""
    await channel.send(
        f"{mention}{user.mention}: {reason}", view=CloseView(),
        allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=True, users=[user]))
    return channel


class VerifyForm(discord.ui.Modal, title="Claim your yume"):
    name = discord.ui.TextInput(label="Yume's full name", max_length=80)
    source = discord.ui.TextInput(label="Source (full title)", max_length=80)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)
        guild, user = interaction.guild, interaction.user
        name, source = clean(self.name.value), clean(self.source.value)

        if is_blocked(name, source):
            await interaction.followup.send(
                "That answer isn't allowed. Please enter a real yume.",
                ephemeral=True)
            return

        if not name or not source or is_taken(guild.id, user.id, name, source):
            channel = await open_ticket(
                interaction,
                f"needs a check for **{discord.utils.escape_markdown(self.name.value)}** "
                f"({discord.utils.escape_markdown(self.source.value)})",
                PING_ON_DUPLICATE)
            with db:
                db.execute("INSERT OR REPLACE INTO pending VALUES (?,?,?,?)",
                           (channel.id, user.id, name, source))
            await interaction.followup.send(
                f"That may already be claimed. Head to {channel.mention}", ephemeral=True)
            return

        # no await between the check and this save, so two people can't both claim
        with db:
            db.execute("INSERT OR REPLACE INTO claims VALUES (?,?,?,?)",
                       (guild.id, user.id, name, source))
        await user.add_roles(guild.get_role(VERIFIED_ROLE))
        await interaction.followup.send("Verified! ♡", ephemeral=True)


class PartnerForm(discord.ui.Modal, title="Partnership"):
    invite = discord.ui.TextInput(label="Permanent invite link")
    ad = discord.ui.TextInput(label="Your server's ad",
                              style=discord.TextStyle.paragraph, max_length=1500)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)

        async def reply(text):
            await interaction.followup.send(text, ephemeral=True)

        try:
            invite = await interaction.client.fetch_invite(self.invite.value.strip())
        except discord.HTTPException:
            return await reply("That invite doesn't work.")
        if invite.guild is None or invite.max_age or invite.expires_at:
            return await reply("Please send a server invite that never expires.")

        links = re.findall(r"(?:discord\.gg|discord(?:app)?\.com/invite)/([\w-]+)",
                           self.ad.value, re.I)
        if any(code != invite.code for code in links):
            return await reply("Your ad can only contain the invite you entered.")

        key = (interaction.guild.id, invite.guild.id)
        if db.execute("SELECT 1 FROM partners WHERE guild=? AND partner=?", key).fetchone():
            return await reply("We're already partnered with that server.")
        with db:
            db.execute("INSERT INTO partners VALUES (?,?)", key)

        channel = interaction.guild.get_channel(PARTNER_CHANNEL)
        await channel.send(f"{self.ad.value}\n{invite.url}",
                           allowed_mentions=discord.AllowedMentions.none())
        await reply(f"Posted! Here's our ad to share in your server:\n\n{OUR_AD}")


class Panel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify ♡", custom_id="panel:verify",
                       style=discord.ButtonStyle.primary)
    async def verify(self, interaction, button):
        await interaction.response.send_modal(VerifyForm())

    @discord.ui.button(label="Partner ✦", custom_id="panel:partner")
    async def partner(self, interaction, button):
        await interaction.response.send_modal(PartnerForm())


class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Approve ♡", custom_id="ticket:approve",
                       style=discord.ButtonStyle.success)
    async def approve(self, interaction, button):
        if interaction.user.get_role(STAFF_ROLE) is None:
            return await interaction.response.send_message(
                "Only staff can approve.", ephemeral=True)
        row = db.execute("SELECT user, name, source FROM pending WHERE channel=?",
                         (interaction.channel.id,)).fetchone()
        member = row and interaction.guild.get_member(row[0])
        if member is None:
            return await interaction.response.send_message(
                "Nothing to approve here, or they've left.", ephemeral=True)
        await member.add_roles(interaction.guild.get_role(VERIFIED_ROLE))
        with db:
            db.execute("INSERT OR REPLACE INTO claims VALUES (?,?,?,?)",
                       (interaction.guild.id, *row))
            db.execute("DELETE FROM pending WHERE channel=?",
                       (interaction.channel.id,))
        await interaction.response.send_message(
            f"{member.mention} is verified and added to the yume list ♡")

    @discord.ui.button(label="Close ticket", custom_id="ticket:close",
                       style=discord.ButtonStyle.danger)
    async def close(self, interaction, button):
        if interaction.user.get_role(STAFF_ROLE) is None:
            return await interaction.response.send_message(
                "Only staff can close tickets.", ephemeral=True)
        await interaction.channel.delete()


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        # keeps old panels working after restarts and updates
        self.add_view(Panel())
        self.add_view(CloseView())
        await self.tree.sync()

    async def on_member_remove(self, member):
        with db:
            db.execute("DELETE FROM claims WHERE guild=? AND user=?",
                       (member.guild.id, member.id))


bot = Bot()


@bot.tree.command(description="Post the verify and partner panel")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def panel(interaction: discord.Interaction):
    await interaction.channel.send(
        "♡ **Welcome!** Claim your yume to get verified, or partner with us.",
        view=Panel())
    await interaction.response.send_message("Panel posted.", ephemeral=True)


@bot.tree.command(description="See which yumes are claimed")
@app_commands.guild_only()
async def yumes(interaction: discord.Interaction):
    rows = db.execute("SELECT name, source, user FROM claims WHERE guild=? "
                      "ORDER BY source, name", (interaction.guild.id,)).fetchall()
    pages = [""]
    for name, source, user in rows:
        line = f"♡ {name.title()} ({source.title()}): <@{user}>\n"
        if len(pages[-1]) + len(line) > 1900:
            pages.append("")
        pages[-1] += line
    await interaction.response.defer(ephemeral=True)
    for page in pages:
        await interaction.followup.send(
            page or "No yumes claimed yet.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


bot.run(os.environ["DISCORD_TOKEN"])
