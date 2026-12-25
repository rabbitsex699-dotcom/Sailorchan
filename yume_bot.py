import os, re, sqlite3, unicodedata
from difflib import SequenceMatcher
import discord
from discord import app_commands

db = sqlite3.connect("yume.db")
db.executescript("""
CREATE TABLE IF NOT EXISTS config(guild INTEGER PRIMARY KEY, role INTEGER, category INTEGER,
  partner_channel INTEGER, ping INTEGER, ad TEXT, min_members INTEGER);
CREATE TABLE IF NOT EXISTS claims(guild INTEGER, user INTEGER, yume TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS partners(guild INTEGER, partner INTEGER, UNIQUE(guild, partner));
CREATE TABLE IF NOT EXISTS extra(guild INTEGER PRIMARY KEY, review INTEGER, role INTEGER);
CREATE TABLE IF NOT EXISTS adstyle(guild INTEGER PRIMARY KEY, title TEXT, colour TEXT, image TEXT);
CREATE TABLE IF NOT EXISTS blacklist(guild INTEGER, partner INTEGER, UNIQUE(guild, partner));
CREATE TABLE IF NOT EXISTS pending(message INTEGER PRIMARY KEY, guild INTEGER, partner INTEGER,
  name TEXT, ad TEXT, user INTEGER);
""")
try:
    db.execute("ALTER TABLE partners ADD COLUMN name TEXT")
except sqlite3.OperationalError:
    pass  # already added
NO_PINGS = discord.AllowedMentions.none()

def config(guild_id):
    return db.execute("SELECT role,category,partner_channel,ping,ad,min_members FROM config WHERE guild=?",
                      (guild_id,)).fetchone()

def clean(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())

def similar(a, b):
    a, b = clean(a), clean(b)
    if sorted(a.split()) == sorted(b.split()):  # catches "Gojo Satoru" vs "Satoru Gojo"
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.85

class TicketForm(discord.ui.Modal, title="Yume ticket"):
    yume = discord.ui.TextInput(label="Your yume (full name)", max_length=80)
    source = discord.ui.TextInput(label="What are they from?", max_length=80)

    async def on_submit(self, i: discord.Interaction):
        await i.response.defer(ephemeral=True)
        role_id, cat_id, _, ping, _, _ = config(i.guild_id)
        rows = db.execute("SELECT user,yume,source FROM claims WHERE guild=? AND user!=?",
                          (i.guild_id, i.user.id)).fetchall()
        matches = [r for r in rows if similar(r[1], self.yume.value)]
        role = i.guild.get_role(role_id)
        see = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        channel = await i.guild.create_text_channel(
            f"ticket-{i.user.name}", category=i.guild.get_channel(cat_id),
            overwrites={i.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                        i.user: see, role: see, i.guild.me: see})
        db.execute("INSERT INTO claims VALUES(?,?,?,?)",
                   (i.guild_id, i.user.id, self.yume.value, self.source.value))
        db.commit()
        await channel.send(f"{i.user.mention}\nYume: {self.yume.value}\nFrom: {self.source.value}",
                           allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        if matches:
            found = "\n".join(f"<@{u}>: {y} ({s})" for u, y, s in matches[:10])
            await channel.send(f"{role.mention if ping else ''} Possible same yume:\n{found}",
                               allowed_mentions=discord.AllowedMentions(roles=[role] if ping else False, users=False, everyone=False))
        await i.followup.send(f"Ticket opened: {channel.mention}", ephemeral=True)

def run(sql, *args):
    rows = db.execute(sql, args).fetchall()
    db.commit()
    return rows

def extra(guild_id):
    rows = run("SELECT review,role FROM extra WHERE guild=?", guild_id)
    return rows[0] if rows else (None, None)

def ad_embed(text, title, colour, image):
    embed = discord.Embed(title=title, description=text, colour=discord.Colour.from_str(colour))
    embed.set_image(url=image)
    return embed

async def send_our_ad(send, guild_id, **options):
    text = config(guild_id)[4].replace("\\n", "\n")
    style = run("SELECT title,colour,image FROM adstyle WHERE guild=?", guild_id)
    if style:
        await send(embed=ad_embed(text, *style[0]), **options)
        if style[0][2]:
            text = f"{text}\n{style[0][2]}"[:2000]
    await send(text, allowed_mentions=NO_PINGS, **options)

async def post_partner(guild, partner, name, ad):
    _, _, channel_id, _, _, _ = config(guild.id)
    role = guild.get_role(extra(guild.id)[1] or 0)
    await guild.get_channel(channel_id).send(ad, allowed_mentions=NO_PINGS)
    run("INSERT OR IGNORE INTO partners(guild,partner,name) VALUES(?,?,?)", guild.id, partner, name)
    if role:
        await guild.get_channel(channel_id).send(
            f"{role.mention} New partner!", allowed_mentions=discord.AllowedMentions(roles=[role]))

class Review(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def decide(self, i, approved):
        if not i.user.guild_permissions.manage_guild:
            return await i.response.send_message("You need Manage Server to do that.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        rows = run("SELECT partner,name,ad,user FROM pending WHERE message=?", i.message.id)
        if not rows:
            return await i.followup.send("Already handled.", ephemeral=True)
        partner, name, ad, user_id = rows[0]
        run("DELETE FROM pending WHERE message=?", i.message.id)
        if approved and run("SELECT 1 FROM blacklist WHERE guild=? AND partner=?", i.guild_id, partner):
            approved = False
        if approved:
            await post_partner(i.guild, partner, name, ad)
        await i.message.edit(content=f"{name}: {'approved' if approved else 'declined'}", view=None)
        try:
            user = await i.client.fetch_user(user_id)
            if approved:
                await user.send("Partnership approved! Here's our ad to post:")
                await send_our_ad(user.send, i.guild_id)
            else:
                await user.send("Your partnership request was declined.")
        except discord.HTTPException:
            await i.followup.send(f"Couldn't DM <@{user_id}>, please tell them.", ephemeral=True)
        await i.followup.send("Done.", ephemeral=True)

    @discord.ui.button(label="Approve", custom_id="approve", style=discord.ButtonStyle.success)
    async def approve(self, i, _):
        await self.decide(i, True)

    @discord.ui.button(label="Decline", custom_id="decline", style=discord.ButtonStyle.danger)
    async def decline(self, i, _):
        await self.decide(i, False)

class PartnerForm(discord.ui.Modal, title="Partnership"):
    invite = discord.ui.TextInput(label="Permanent invite link", max_length=100)
    ad = discord.ui.TextInput(label="Your server ad", style=discord.TextStyle.paragraph, max_length=1800)

    async def on_submit(self, i: discord.Interaction):
        await i.response.defer(ephemeral=True)
        _, _, channel_id, _, our_ad, minimum = config(i.guild_id)
        async def reply(text):
            await i.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)
        try:
            inv = await i.client.fetch_invite(self.invite.value.strip(), with_counts=True)
        except (discord.NotFound, discord.HTTPException):
            return await reply("That invite doesn't work.")
        if not inv.guild or inv.max_age:
            return await reply("Please use a server invite that never expires.")
        if (inv.approximate_member_count or 0) < minimum:
            return await reply(f"Your server needs at least {minimum} members.")
        if db.execute("SELECT 1 FROM partners WHERE guild=? AND partner=?", (i.guild_id, inv.guild.id)).fetchone():
            return await reply("We're already partnered with that server.")
        key = (i.guild_id, inv.guild.id)
        if run("SELECT 1 FROM blacklist WHERE guild=? AND partner=?", *key):
            return await reply("That server can't partner with us.")
        if run("SELECT 1 FROM pending WHERE guild=? AND partner=?", *key):
            return await reply("That server is already waiting for review.")
        ad = f"{self.ad.value}\n{inv.url}"
        review = i.guild.get_channel(extra(i.guild_id)[0] or 0)
        if extra(i.guild_id)[0]:
            if not review:
                return await reply("Partnerships are unavailable, please tell staff.")
            msg = await review.send(f"{ad}\nFrom {i.user.mention}", view=Review(), allowed_mentions=NO_PINGS)
            run("INSERT INTO pending VALUES(?,?,?,?,?,?)", msg.id, *key, inv.guild.name, ad, i.user.id)
            return await reply("Sent to staff for review. Keep your DMs open for the answer.")
        await post_partner(i.guild, inv.guild.id, inv.guild.name, ad)
        await reply("Your ad is posted! Here's ours to post in your server:")
        await send_our_ad(i.followup.send, i.guild_id, ephemeral=True)

class Panel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def open(self, i, form):
        if not config(i.guild_id):
            return await i.response.send_message("An admin needs to run /setup first.", ephemeral=True)
        await i.response.send_modal(form)

    @discord.ui.button(label="Open a ticket", custom_id="ticket", style=discord.ButtonStyle.primary)
    async def ticket(self, i, _):
        await self.open(i, TicketForm())

    @discord.ui.button(label="Partner with us", custom_id="partner")
    async def partner(self, i, _):
        await self.open(i, PartnerForm())

class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(Panel())
        self.add_view(Review())
        await self.tree.sync()

    async def on_raw_member_remove(self, event):  # frees their yume when they leave
        db.execute("DELETE FROM claims WHERE guild=? AND user=?", (event.guild_id, event.user.id))
        db.commit()

bot = Bot()

def admin(func):
    return app_commands.guild_only()(app_commands.default_permissions(administrator=True)(func))

@bot.tree.command(description="Set up the bot")
@admin
async def setup(i: discord.Interaction, staff_role: discord.Role, ticket_category: discord.CategoryChannel,
                partner_channel: discord.TextChannel, ping_same_yume: bool, our_ad: str, min_members: int = 0):
    db.execute("INSERT OR REPLACE INTO config VALUES(?,?,?,?,?,?,?)",
               (i.guild_id, staff_role.id, ticket_category.id, partner_channel.id, ping_same_yume, our_ad, min_members))
    db.commit()
    await i.response.send_message("Saved!", ephemeral=True)

Style = discord.ButtonStyle
STYLES = [app_commands.Choice(name=n, value=v) for n, v in
          [("Blue", 1), ("Grey", 2), ("Green", 3), ("Red", 4)]]

@bot.tree.command(description="Post a custom panel")
@admin
@app_commands.choices(ticket_colour=STYLES, partner_colour=STYLES)
async def panel(i: discord.Interaction, title: str = "Welcome!",
                description: str = "Choose an option:", colour: str = "#ffb6c1",
                channel: discord.TextChannel = None, image_url: str = None,
                thumbnail_url: str = None, footer: str = None,
                ticket_label: str = "Open a ticket", ticket_emoji: str = None,
                ticket_colour: int = 1, partner_label: str = "Partner with us",
                partner_emoji: str = None, partner_colour: int = 2,
                show_partner: bool = True):
    await i.response.defer(ephemeral=True)
    try:
        embed = discord.Embed(title=title, description=description.replace("\\n", "\n"),
                              colour=discord.Colour.from_str(colour))
        embed.set_image(url=image_url)
        embed.set_thumbnail(url=thumbnail_url)
        if footer:
            embed.set_footer(text=footer)
        view = Panel()
        view.ticket.label, view.ticket.emoji = ticket_label, ticket_emoji
        view.ticket.style = Style(ticket_colour)
        view.partner.label, view.partner.emoji = partner_label, partner_emoji
        view.partner.style = Style(partner_colour)
        if not show_partner:
            view.remove_item(view.partner)
        await (channel or i.channel).send(embed=embed, view=view)
    except (ValueError, discord.HTTPException):
        return await i.followup.send("Couldn't post it. Check the colour (like #ffb6c1), links, emojis, "
                                     "text length and my channel permissions.", ephemeral=True)
    await i.followup.send("Panel posted.", ephemeral=True)

@bot.tree.command(description="Delete someone's saved yume")
@admin
async def unclaim(i: discord.Interaction, member: discord.User):
    db.execute("DELETE FROM claims WHERE guild=? AND user=?", (i.guild_id, member.id))
    db.commit()
    await i.response.send_message("Removed.", ephemeral=True)

@bot.tree.command(description="Close this ticket")
@admin
async def close(i: discord.Interaction):
    if not i.channel.name.startswith("ticket-"):
        return await i.response.send_message("This isn't a ticket.", ephemeral=True)
    await i.channel.delete()

async def say(i, lines):
    text = "\n".join(lines) or "Nothing found."
    send = i.response.send_message
    while text:
        await send(text[:1900], ephemeral=True, allowed_mentions=NO_PINGS)
        text, send = text[1900:], i.followup.send

async def find_server(text):
    text = text.strip()
    if text.isdigit():
        return int(text)
    try:
        inv = await bot.fetch_invite(text)
        return inv.guild.id if inv.guild else None
    except discord.HTTPException:
        return None

@bot.tree.command(description="List claimed yumes")
@app_commands.guild_only()
async def yumes(i: discord.Interaction):
    rows = run("SELECT user,yume,source FROM claims WHERE guild=? ORDER BY yume", i.guild_id)
    await say(i, [f"{y} ({s}): <@{u}>" for u, y, s in rows])

@bot.tree.command(description="Check if a yume is taken")
@app_commands.guild_only()
async def checkyume(i: discord.Interaction, name: str):
    rows = run("SELECT user,yume,source FROM claims WHERE guild=?", i.guild_id)
    await say(i, [f"{y} ({s}): <@{u}>" for u, y, s in rows if similar(y, name)])

@bot.tree.command(description="Add a member's yume")
@admin
async def addyume(i: discord.Interaction, member: discord.User, name: str, source: str):
    run("INSERT INTO claims VALUES(?,?,?,?)", i.guild_id, member.id, name, source)
    await say(i, ["Added."])

@bot.tree.command(description="Change our partnership ad and its embed")
@admin
async def editad(i: discord.Interaction, ad: app_commands.Range[str, 1, 1800],
                 title: app_commands.Range[str, 1, 256] = "Our server",
                 colour: str = "#ffb6c1", image_url: str = None):
    if not config(i.guild_id):
        return await say(i, ["Run /setup first."])
    try:
        embed = ad_embed(ad.replace("\\n", "\n"), title, colour, image_url)
        await i.response.send_message("Saved! Preview:", embed=embed, ephemeral=True)
    except (ValueError, discord.HTTPException):
        return await say(i, ["Check the colour (like #ffb6c1) and image link."])
    run("UPDATE config SET ad=? WHERE guild=?", ad, i.guild_id)
    run("INSERT OR REPLACE INTO adstyle VALUES(?,?,?,?)", i.guild_id, title, colour, image_url)

@bot.tree.command(description="List partners")
@admin
async def partners(i: discord.Interaction):
    rows = run("SELECT partner,name FROM partners WHERE guild=?", i.guild_id)
    await say(i, [f"{n or 'Unknown'}: {p}" for p, n in rows])

@bot.tree.command(description="End a partnership (server ID or invite)")
@admin
async def unpartner(i: discord.Interaction, server: str):
    partner = await find_server(server)
    if not run("SELECT 1 FROM partners WHERE guild=? AND partner=?", i.guild_id, partner):
        return await say(i, ["No partner found."])
    run("DELETE FROM partners WHERE guild=? AND partner=?", i.guild_id, partner)
    await say(i, ["Removed. Delete their old ad message yourself."])

@bot.tree.command(description="Change partnership settings")
@admin
async def partnersettings(i: discord.Interaction, channel: discord.TextChannel = None,
                          min_members: int = None, ping_role: discord.Role = None):
    if not config(i.guild_id):
        return await say(i, ["Run /setup first."])
    if channel:
        run("UPDATE config SET partner_channel=? WHERE guild=?", channel.id, i.guild_id)
    if min_members is not None:
        run("UPDATE config SET min_members=? WHERE guild=?", min_members, i.guild_id)
    if ping_role:
        run("INSERT INTO extra(guild,role) VALUES(?,?) ON CONFLICT(guild) DO UPDATE SET role=excluded.role",
            i.guild_id, ping_role.id)
    await say(i, ["Saved."])

@bot.tree.command(description="Block or unblock a server (ID or invite)")
@admin
async def blacklist(i: discord.Interaction, server: str, blocked: bool = True):
    partner = await find_server(server)
    if not partner:
        return await say(i, ["Couldn't find that server."])
    sql = "INSERT OR IGNORE INTO blacklist VALUES(?,?)" if blocked else "DELETE FROM blacklist WHERE guild=? AND partner=?"
    run(sql, i.guild_id, partner)
    await say(i, ["Blocked." if blocked else "Unblocked."])

@bot.tree.command(description="Turn staff approval on or off")
@admin
async def partnerapproval(i: discord.Interaction, enabled: bool, review_channel: discord.TextChannel = None):
    if enabled and not review_channel:
        return await say(i, ["Pick a private review_channel."])
    run("INSERT INTO extra(guild,review) VALUES(?,?) ON CONFLICT(guild) DO UPDATE SET review=excluded.review",
        i.guild_id, review_channel.id if enabled else None)
    await say(i, ["Approval on." if enabled else "Approval off."])

bot.run(os.environ["DISCORD_TOKEN"])
