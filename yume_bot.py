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
CLAIMS = ("CREATE TABLE IF NOT EXISTS claims (guild INTEGER, user INTEGER, "
          "name TEXT, source TEXT, PRIMARY KEY (guild, user, name, source))")
db.execute(CLAIMS)
# upgrade an older yume.db that only allowed one yume per person
if sum(1 for column in db.execute("PRAGMA table_info(claims)") if column[5]) == 2:
    db.executescript(f"BEGIN; ALTER TABLE claims RENAME TO old_claims; {CLAIMS}; "
                     "INSERT INTO claims SELECT * FROM old_claims; "
                     "DROP TABLE old_claims; COMMIT;")
db.execute("CREATE TABLE IF NOT EXISTS partners (guild INTEGER, partner INTEGER, "
           "PRIMARY KEY (guild, partner))")
db.execute("CREATE TABLE IF NOT EXISTS pending (channel INTEGER PRIMARY KEY, "
           "user INTEGER, name TEXT, source TEXT)")
db.execute("CREATE TABLE IF NOT EXISTS roles (guild INTEGER PRIMARY KEY, role INTEGER)")


def verified_role(guild):
    """The role from /verifiedrole, only if the bot is able to give it."""
    row = db.execute("SELECT role FROM roles WHERE guild=?", (guild.id,)).fetchone()
    role = guild.get_role(row[0] if row else VERIFIED_ROLE)
    ok = role and role.is_assignable() and guild.me.guild_permissions.manage_roles
    return role if ok else None


NO_ROLE = ("You're **not verified** yet: the verified role isn't set up. Staff need to "
           "run /verifiedrole, give me Manage Roles and put my role above that one.")
db.execute("CREATE TABLE IF NOT EXISTS partner_names "
           "(guild INTEGER, partner INTEGER, name TEXT, PRIMARY KEY (guild, partner))")
db.execute("CREATE TABLE IF NOT EXISTS partner_settings "
           "(guild INTEGER PRIMARY KEY, channel INTEGER, ad TEXT)")


def partner_settings(guild):
    row = db.execute("SELECT channel, ad FROM partner_settings WHERE guild=?",
                     (guild.id,)).fetchone() or (None, None)
    return guild.get_channel(row[0] or PARTNER_CHANNEL), row[1] or OUR_AD


def save_partner_setting(guild, column, value):
    with db:
        db.execute("INSERT OR IGNORE INTO partner_settings (guild) VALUES (?)", (guild.id,))
        db.execute(f"UPDATE partner_settings SET {column}=? WHERE guild=?",
                   (value, guild.id))
db.execute("CREATE TABLE IF NOT EXISTS blocklist "
           "(guild INTEGER, kind TEXT, value TEXT, PRIMARY KEY (guild, kind, value))")


def is_listed(guild_id, name, source):
    rows = db.execute("SELECT kind, value FROM blocklist WHERE guild=?", (guild_id,))
    for kind, value in rows:
        if kind == "character":  # any name order
            if set(value.split()) <= set(name.split()):
                return True
        elif f" {value} " in f" {source} ":
            return True
    return False


def clean(text):
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def is_blocked(*answers):
    return any(f" {word} " in f" {answer} "
               for answer in answers for word in BLOCKED)


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() >= MATCH_STRICTNESS


def is_taken(guild_id, user_id, name, source):
    rows = db.execute("SELECT name, source, user FROM claims WHERE guild=? AND user!=?",
                      (guild_id, user_id))
    # sorted() catches "Last First" against "First Last"
    key = " ".join(sorted(name.split()))
    return next(((n, s, u) for n, s, u in rows
                 if similar(key, " ".join(sorted(n.split()))) and similar(source, s)),
                None)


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

        if is_blocked(name, source) or is_listed(guild.id, name, source):
            await interaction.followup.send(
                "❌ You're **not verified**. That answer isn't allowed, please enter a real yume.",
                ephemeral=True)
            return

        match = is_taken(guild.id, user.id, name, source)
        if not name or not source or match:
            why = (f"matched {match[0]} ({match[1]}), claimed by user ID {match[2]}"
                   if match else "name or source had no letters or numbers")
            print(f"Ticket for {user}: typed {name!r} ({source!r}), {why}")
            channel = await open_ticket(
                interaction,
                f"needs a check for **{discord.utils.escape_markdown(self.name.value)}** "
                f"({discord.utils.escape_markdown(self.source.value)})\n-# {why}",
                PING_ON_DUPLICATE)
            with db:
                db.execute("INSERT OR REPLACE INTO pending VALUES (?,?,?,?)",
                           (channel.id, user.id, name, source))
            await interaction.followup.send(
                f"❌ You're **not verified** yet. Staff will check in {channel.mention}",
                ephemeral=True)
            return

        role = verified_role(guild)
        if role is None:
            return await interaction.followup.send(NO_ROLE, ephemeral=True)

        # no await between the check and this save, so two people can't both claim
        with db:
            db.execute("INSERT OR REPLACE INTO claims VALUES (?,?,?,?)",
                       (guild.id, user.id, name, source))
        await user.add_roles(role)
        await interaction.followup.send(
            "✅ You're **verified**! Your yume is on the list ♡", ephemeral=True)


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

        channel, our_ad = partner_settings(interaction.guild)
        if channel is None:
            return await reply("Staff need to run /partnerchannel first.")

        key = (interaction.guild.id, invite.guild.id)
        if db.execute("SELECT 1 FROM partners WHERE guild=? AND partner=?", key).fetchone():
            return await reply("We're already partnered with that server.")
        with db:
            db.execute("INSERT INTO partners VALUES (?,?)", key)

        try:
            await channel.send(f"{self.ad.value}\n{invite.url}",
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            with db:
                db.execute("DELETE FROM partners WHERE guild=? AND partner=?", key)
            return await reply("I couldn't post in the partner channel.")
        with db:
            db.execute("INSERT OR REPLACE INTO partner_names VALUES (?,?,?)",
                       (*key, invite.guild.name))
        await reply(f"Posted! Here's our ad to share in your server:\n\n{our_ad}")


class Panel(discord.ui.View):
    def __init__(self, verify_label="Verify ♡", partner_label="Partner ✦"):
        super().__init__(timeout=None)
        self.verify.label = verify_label[:80]
        self.partner.label = partner_label[:80]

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
        role = verified_role(interaction.guild)
        if role is None:
            return await interaction.response.send_message(NO_ROLE, ephemeral=True)
        await member.add_roles(role)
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

    async def on_ready(self):
        # unclaim yumes of anyone who left while the bot was offline
        for guild in self.guilds:
            if not guild.chunked:
                await guild.chunk()
            for (user,) in db.execute("SELECT user FROM claims WHERE guild=?",
                                      (guild.id,)).fetchall():
                if guild.get_member(user) is None:
                    with db:
                        db.execute("DELETE FROM claims WHERE guild=? AND user=?",
                                   (guild.id, user))

    async def on_raw_member_remove(self, payload):
        with db:
            db.execute("DELETE FROM claims WHERE guild=? AND user=?",
                       (payload.guild_id, payload.user.id))


bot = Bot()


@bot.tree.command(description="Post the verify and partner panel")
@app_commands.describe(title="Panel heading", text="Main text (use \\n for a new line)",
                       colour="Hex code, like ffb6c1", image="Banner picture")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def panel(interaction: discord.Interaction,
                title: str = "♡ Welcome!",
                text: str = "Claim your yume to get verified, or partner with us.",
                colour: str = "ffb6c1",
                image: discord.Attachment = None,
                verify_button: str = "Verify ♡",
                partner_button: str = "Partner ✦"):
    try:
        shade = discord.Colour(int(colour.lstrip("#"), 16))
        embed = discord.Embed(title=title[:256], colour=shade,
                              description=text.replace("\\n", "\n")[:4000])
        files = []
        if image:
            await interaction.response.defer(ephemeral=True)
            file = await image.to_file()
            embed.set_image(url=f"attachment://{file.filename}")
            files.append(file)
        await interaction.channel.send(embed=embed, files=files, view=Panel(verify_button, partner_button))
    except (ValueError, discord.HTTPException):
        message = "Couldn't post that. Check the colour, image and my permissions."
    else:
        message = "Panel posted."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


@bot.tree.command(description="Choose the role verified members get")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def verifiedrole(interaction: discord.Interaction, role: discord.Role):
    if not role.is_assignable():
        return await interaction.response.send_message(
            "I can't give that role. Put my role above it first.", ephemeral=True)
    with db:
        db.execute("INSERT OR REPLACE INTO roles VALUES (?,?)",
                   (interaction.guild.id, role.id))
    await interaction.response.send_message(
        f"Verified role set to {role.mention}.", ephemeral=True)


@bot.tree.command(description="Give up one of your yumes")
@app_commands.guild_only()
async def unclaim(interaction: discord.Interaction, name: str, source: str):
    with db:
        done = db.execute(
            "DELETE FROM claims WHERE guild=? AND user=? AND name=? AND source=?",
            (interaction.guild.id, interaction.user.id, clean(name), clean(source)))
    await interaction.response.send_message(
        "Unclaimed ♡" if done.rowcount else
        "You don't have that one. Check the spelling in /yumes.", ephemeral=True)


class AdForm(discord.ui.Modal, title="Our partnership ad"):
    ad = discord.ui.TextInput(label="Ad", style=discord.TextStyle.paragraph,
                              max_length=1500)

    async def on_submit(self, interaction):
        save_partner_setting(interaction.guild, "ad", self.ad.value)
        await interaction.response.send_message("Ad saved ♡", ephemeral=True)


@bot.tree.command(description="Partner your server with ours")
@app_commands.guild_only()
async def partner(interaction: discord.Interaction):
    await interaction.response.send_modal(PartnerForm())


@bot.tree.command(description="Choose where partner ads are posted")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def partnerchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    save_partner_setting(interaction.guild, "channel", channel.id)
    await interaction.response.send_message(
        f"Partner ads will go in {channel.mention}.", ephemeral=True)


@bot.tree.command(description="Edit our own partnership ad")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def partnerad(interaction: discord.Interaction):
    await interaction.response.send_modal(AdForm())


@bot.tree.command(description="List our partners")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def partners(interaction: discord.Interaction):
    rows = db.execute(
        "SELECT p.partner, n.name FROM partners p LEFT JOIN partner_names n "
        "USING (guild, partner) WHERE p.guild=?", (interaction.guild.id,)).fetchall()
    text = "\n".join(f"♡ {name or 'Unknown'} (ID {sid})" for sid, name in rows)
    await interaction.response.send_message(
        text[:1900] or "No partners yet.", ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(description="Remove a partner using the ID from /partners")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def partnerremove(interaction: discord.Interaction, server_id: str):
    with db:
        done = db.execute(
            "DELETE FROM partners WHERE guild=? AND CAST(partner AS TEXT)=?",
            (interaction.guild.id, server_id.strip()))
    await interaction.response.send_message(
        "Partner removed. Delete their ad post by hand." if done.rowcount else
        "No partner with that ID.", ephemeral=True)


KINDS = [app_commands.Choice(name=k, value=k) for k in ("character", "media")]


@bot.tree.command(description="Block a character or a whole media")
@app_commands.choices(kind=KINDS)
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def block(interaction: discord.Interaction, kind: str, name: str):
    value = clean(name)
    if value:
        with db:
            db.execute("INSERT OR IGNORE INTO blocklist VALUES (?,?,?)",
                       (interaction.guild.id, kind, value))
    await interaction.response.send_message(
        f"Blocked {kind}: {value}" if value else "Type a name.", ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(description="Remove something from the block list")
@app_commands.choices(kind=KINDS)
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def unblock(interaction: discord.Interaction, kind: str, name: str):
    with db:
        done = db.execute("DELETE FROM blocklist WHERE guild=? AND kind=? AND value=?",
                          (interaction.guild.id, kind, clean(name)))
    await interaction.response.send_message(
        "Unblocked." if done.rowcount else "That isn't on the list.", ephemeral=True)


@bot.tree.command(description="See blocked characters and media")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def blocklist(interaction: discord.Interaction):
    rows = db.execute("SELECT kind, value FROM blocklist WHERE guild=? ORDER BY kind, value",
                      (interaction.guild.id,)).fetchall()
    text = "\n".join(f"{kind}: {value}" for kind, value in rows)
    await interaction.response.send_message(
        text[:1900] or "Nothing blocked yet.", ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(description="See which yumes are claimed")
@app_commands.guild_only()
async def yumes(interaction: discord.Interaction):
    rows = db.execute("SELECT name, source, user FROM claims WHERE guild=? "
                      "ORDER BY source, name", (interaction.guild.id,)).fetchall()
    pages = [""]
    for name, source, user in rows:
        line = f"♡ {name.title()} ({source.title()}): <@{user}>"
        member = interaction.guild.get_member(user)
        if member:
            line += f" ({discord.utils.escape_markdown(member.name)})"
        line += "\n"
        if len(pages[-1]) + len(line) > 1900:
            pages.append("")
        pages[-1] += line
    await interaction.response.defer(ephemeral=True)
    for page in pages:
        await interaction.followup.send(
            page or "No yumes claimed yet.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


bot.run(os.environ["DISCORD_TOKEN"])
