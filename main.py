import asyncio
from datetime import datetime, timedelta
import io
import json
import os
import aiohttp
import discord
from discord.ext import commands, tasks
from PIL import Image, ImageDraw

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.voice_states = True
intents.message_content = True

bot = commands.Bot(command_prefix="-", intents=intents)

ASSETS_DIR = "assets"
BANNER_PATH = os.path.join(ASSETS_DIR, "control_banner.png.jpg")
PROFILE_BOX_PATH = os.path.join(ASSETS_DIR, "profile_box.png.jpg")
GUIDE_PANEL_PATH = os.path.join(ASSETS_DIR, "guide_panel.png.jpg")

CREATE_ROOM_CHANNEL_IDS = {
    1579726582522847302,
    1535364183800160267,
}
env_create_id = os.getenv("CREATE_ROOM_CHANNEL_ID", "").strip()
if env_create_id.isdigit():
    CREATE_ROOM_CHANNEL_IDS.add(int(env_create_id))

CREATE_ROOM_NAMES = {"create room", "join to create", "كريت روم", "انشاء روم"}


HIGH_STAFF_ROLE_NAMES = {"high staff", "high-staff", "high_staff", "هاي ستاف"}


def _is_high_staff(member: discord.abc.User | discord.Member | None) -> bool:
    if not isinstance(member, discord.Member) or member.bot:
        return False
    for r in member.roles:
        normalized = " ".join(r.name.strip().lower().replace("_", " ").replace("-", " ").split())
        if normalized in HIGH_STAFF_ROLE_NAMES:
            return True
    return False


# guild_id -> bool (True = متوقف عن إرسال البنر واللوحة، False = شغال)
control_panel_paused: dict[int, bool] = {}

# (guild_id, channel_id) -> bool (True = وضع -سكوت مفعّل على هذا الروم فقط)
silence_active_rooms: dict[tuple[int, int], bool] = {}

# (guild_id, channel_id) -> set of muted user_ids by -سكوت
silenced_room_members: dict[tuple[int, int], set[int]] = {}

# guild_id -> log_channel_id (يتم ضبطه بأمر -كنترول)
alert_channels: dict[int, int] = {}

# room_id -> بيانات الروم المؤقت
temp_rooms: dict[int, dict] = {}

INFO_EMBED_DESCRIPTION = (
    "مرحبا بك يا عضو sudanship انرتنا دار ديارك🤍\n"
    "الروم خاص بك  والادارة ليس لديها شأن او دخل بي اعتراض الاخرين وتحمل كل مسؤلية خاصه بك في الروم نرجو الاحترام منك \n"
    "وسوف يكون شكر الجزيل اذا انك ستكون اداري مع الاخرين برومك الخاص وتعامل كما تريد ولكن اهمها الاخلاق الاداري يكون إن احترام النفس أول دلائل الحياة والاحترام ليس مجرد حلية، بل حارس للفضيلة\n"
    "وشاركنا اي عطل في البوت في اشعار اداري وشكرا لك \n\n"
    "نمتني لك التوفيق\n\n"
    "ادارة:sudanship"
)

SLEEP_ROOM_NAME = "🌙s"

# 19 زر موزعة على 4 صفوف فقط (5 + 5 + 5 + 4 = 19 زر) ليتناسق عرض الأزرار مع عرض الصورة
BUTTON_LAYOUT: list[tuple[str, list[str], str, int]] = [
    # الصف 0 (5 أزرار): تعديل اسم الروم | عدد الأعضاء | قفل الروم | فتح الروم | مرئي
    ("rename", ["rename"], "تعديل اسم الروم", 0),
    ("limit", ["limit"], "عدد الأعضاء", 0),
    ("lock", ["lock"], "قفل الروم", 0),
    ("unlock", ["unlock"], "فتح الروم", 0),
    ("show", ["show"], "مرئي", 0),
    # الصف 1 (5 أزرار): غير مرئي | فتح دردشة | قفل دردشة | سكون | ثقة
    ("hide", ["hide"], "غير مرئي", 1),
    ("unlock_chat", ["unlock_chat"], "فتح دردشة", 1),
    ("lock_chat", ["lock_chat"], "قفل دردشة", 1),
    ("sleep", ["sleep"], "سكون", 1),
    ("trust", ["trust"], "ثقة", 1),
    # الصف 2 (5 أزرار): عدم الثقة | حظر عضو | رفع الحظر | دعوة عضو | حذف الدردشة
    ("untrust", ["untrust"], "عدم الثقة", 2),
    ("ban", ["ban"], "حظر عضو", 2),
    ("unban", ["unban"], "رفع الحظر", 2),
    ("invite", ["invite"], "دعوة عضو", 2),
    ("clear_chat", ["clear_chat"], "حذف الدردشة", 2),
    # الصف 3 (4 أزرار): ميوت عام | فك ميوت عام | إشعار إداري | معلومات
    ("mute_all", ["mute_all"], "ميوت عام", 3),
    ("unmute_all", ["unmute_all"], "فك ميوت عام", 3),
    ("staff_alert", ["label", "staff_alert"], "إشعار إداري", 3),
    ("info", ["None", "info"], "معلومات", 3),
]


def resolve_guild_emoji(guild: discord.Guild | None, candidates: list[str]) -> discord.Emoji | None:
    if not guild:
        return None
    for cand in candidates:
        for em in guild.emojis:
            if em.name == cand:
                return em
    lower_cands = {c.lower() for c in candidates}
    for em in guild.emojis:
        if em.name.lower() in lower_cands:
            return em
    return None


def exact_member_name(name: str) -> str:
    """إرجاع اسم العضو كما هو بدون زيادة حروف أو تعديل غير ضروري"""
    trimmed = name.strip()
    return trimmed[:100] if trimmed else name[:100]


def is_sleep_name(name: str) -> bool:
    return name.strip() in {SLEEP_ROOM_NAME, "🌙"}


def strip_sleep_name(name: str) -> str:
    cleaned = name.replace(SLEEP_ROOM_NAME, "").replace("🌙", "").strip()
    return cleaned or "Room"


def make_circle_avatar(avatar_bytes: bytes, size: int) -> Image.Image:
    with Image.open(io.BytesIO(avatar_bytes)).convert("RGBA") as img:
        img = img.resize((size, size), Image.Resampling.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(mask)
        draw.ellipse((0, 0, size, size), fill=255)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(img, (0, 0), mask)
        return out


async def fetch_avatar(session: aiohttp.ClientSession, member: discord.Member) -> bytes | None:
    try:
        url = member.display_avatar.with_size(256).url
        async with session.get(url) as resp:
            if resp.status == 200:
                return await resp.read()
    except Exception:
        pass
    return None


async def render_profile_box(owner: discord.Member, members: list[discord.Member]) -> io.BytesIO:
    if os.path.exists(PROFILE_BOX_PATH):
        base = Image.open(PROFILE_BOX_PATH).convert("RGBA")
    else:
        base = Image.new("RGBA", (900, 320), (24, 26, 32, 255))
    w, h = base.size

    ordered: list[discord.Member] = [owner]
    for m in members:
        if not m.bot and m.id != owner.id and len(ordered) < 11:
            ordered.append(m)

    owner_size = max(70, min(140, int(h * 0.34)))
    member_size = max(48, min(95, int(h * 0.22)))
    gap = max(12, int(member_size * 0.22))

    owner_x = max(24, int(w * 0.05))
    owner_y = (h - owner_size) // 2

    grid_x = owner_x + owner_size + gap * 2
    cols, rows = 5, 2
    grid_y = (h - (rows * member_size + (rows - 1) * gap)) // 2

    async with aiohttp.ClientSession() as session:
        for idx, person in enumerate(ordered):
            raw = await fetch_avatar(session, person)
            if not raw:
                continue
            if idx == 0:
                circle = make_circle_avatar(raw, owner_size)
                base.paste(circle, (owner_x, owner_y), circle)
            else:
                m_idx = idx - 1
                r = m_idx // cols
                c = m_idx % cols
                x = grid_x + c * (member_size + gap)
                y = grid_y + r * (member_size + gap)
                if x + member_size <= w and y + member_size <= h:
                    circle = make_circle_avatar(raw, member_size)
                    base.paste(circle, (x, y), circle)

    buf = io.BytesIO()
    base.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def apply_member_access_overwrites(channel: discord.VoiceChannel, info: dict):
    guild = channel.guild
    default_role = guild.default_role
    sleeping = info.get("sleeping", False)
    locked = info.get("locked", False)
    hidden = info.get("hidden", False)
    chat_locked = info.get("chat_locked", False)

    humans_count = len([m for m in channel.members if not m.bot])
    limit_full = bool(channel.user_limit and channel.user_limit > 0 and humans_count >= channel.user_limit)

    # القاعدة المطلوبة:
    # - لو الروم مخفي أو الليمت مليان أو وضع السكون مفعّل: اللي بره بره (لا يشوف الشات والأزرار ولا يدخل).
    # - لو الروم مفتوح وغير مخفي وغير ممتلئ وغير نائم: اللي بره يشوف الصور والأزرار والشات (ما لم يتم قفل الدردشة).
    outside_can_view = not (hidden or sleeping or limit_full)
    outside_can_connect = not (hidden or sleeping or locked or limit_full)
    outside_can_send = outside_can_view and not chat_locked

    base_ow = channel.overwrites_for(default_role)
    base_ow.view_channel = outside_can_view
    base_ow.connect = outside_can_connect
    base_ow.send_messages = outside_can_send
    base_ow.read_message_history = outside_can_view
    await channel.set_permissions(default_role, overwrite=base_ow)

    # ضمان بقاء صلاحيات صاحب الروم كاملة داخل رومه
    owner = guild.get_member(info.get("owner_id", 0))
    if owner:
        owner_ow = channel.overwrites_for(owner)
        owner_ow.view_channel = True
        owner_ow.connect = True
        owner_ow.send_messages = True
        owner_ow.read_message_history = True
        owner_ow.manage_channels = True
        owner_ow.move_members = True
        owner_ow.mute_members = True
        owner_ow.deafen_members = True
        await channel.set_permissions(owner, overwrite=owner_ow)

    for uid in info.get("banned_ids", set()):
        member = guild.get_member(uid)
        if member:
            ow = channel.overwrites_for(member)
            ow.connect = False
            ow.view_channel = False
            ow.send_messages = False
            await channel.set_permissions(member, overwrite=ow)

    for uid in info.get("untrusted_ids", set()):
        member = guild.get_member(uid)
        if member:
            ow = channel.overwrites_for(member)
            ow.connect = False
            await channel.set_permissions(member, overwrite=ow)

    for uid in info.get("trusted_ids", set()):
        if uid in info.get("banned_ids", set()) or uid in info.get("untrusted_ids", set()):
            continue
        member = guild.get_member(uid)
        if member:
            ow = channel.overwrites_for(member)
            ow.connect = True if not sleeping else False
            ow.view_channel = True if not sleeping else False
            await channel.set_permissions(member, overwrite=ow)


class DismissView(discord.ui.View):
    def __init__(self, owner_id: int):
        super().__init__(timeout=300)
        self.owner_id = owner_id

    @discord.ui.button(label="Dismiss message", style=discord.ButtonStyle.secondary)
    async def dismiss_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("هذه الرسالة خاصة بصاحب الروم فقط.", ephemeral=True)
            return
        await interaction.response.edit_message(content="تم إغلاق الرسالة.", embed=None, view=None)


class StaffLogDecisionView(discord.ui.View):
    def __init__(self, guild_id: int, channel_id: int, requester_id: int, reason: str):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.requester_id = requester_id
        self.reason = reason

    async def _send_status_to_owner(self, interaction: discord.Interaction, status_text: str):
        guild = bot.get_guild(self.guild_id)
        if not guild:
            return
        room_ch = guild.get_channel(self.channel_id)
        owner = guild.get_member(self.requester_id)
        if isinstance(room_ch, discord.VoiceChannel) and owner:
            try:
                await room_ch.send(
                    f"{owner.mention} {status_text}",
                    view=DismissView(owner.id),
                    delete_after=120,
                )
            except Exception:
                pass

    @discord.ui.button(label="تأكيد الإشعار", style=discord.ButtonStyle.success)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed = interaction.message.embeds[0] if interaction.message and interaction.message.embeds else None
        if embed:
            embed.color = discord.Color.green()
            embed.add_field(name="الحالة", value=f"تم التأكيد بواسطة {interaction.user.mention}", inline=False)
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(embed=embed, view=self)
        await self._send_status_to_owner(interaction, "تمت موافقة طلبك انتظر إداري")

    @discord.ui.button(label="إلغاء الإشعار", style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed = interaction.message.embeds[0] if interaction.message and interaction.message.embeds else None
        if embed:
            embed.color = discord.Color.red()
            embed.add_field(name="الحالة", value=f"تم الإلغاء بواسطة {interaction.user.mention}", inline=False)
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(embed=embed, view=self)
        await self._send_status_to_owner(interaction, "طلبك تم إلغاؤه")


class StaffAlertModal(discord.ui.Modal, title="إشعار إداري"):
    reason_input = discord.ui.TextInput(
        label="اكتب السبب",
        placeholder="اشرح سبب طلب الدعم الإداري باختصار...",
        style=discord.TextStyle.paragraph,
        min_length=2,
        max_length=1000,
        required=True,
    )

    def __init__(self, channel: discord.VoiceChannel, owner: discord.Member, log_channel: discord.TextChannel):
        super().__init__()
        self.channel = channel
        self.owner = owner
        self.log_channel = log_channel

    async def on_submit(self, interaction: discord.Interaction):
        now_str = datetime.now().strftime("%I:%M:%S %p")
        reason_text = self.reason_input.value.strip()

        log_embed = discord.Embed(title="تفاصيل الإشعار الإداري", color=discord.Color.gold())
        log_embed.add_field(name="السبب", value=reason_text, inline=False)
        log_embed.add_field(name="الساعة", value=now_str, inline=True)
        log_embed.add_field(name="الروم", value=f"{self.channel.name} (`{self.channel.id}`)", inline=True)

        decision_view = StaffLogDecisionView(
            guild_id=self.channel.guild.id,
            channel_id=self.channel.id,
            requester_id=self.owner.id,
            reason=reason_text,
        )

        await self.log_channel.send(
            content=f"أرسل العضو في رومه الخاص {self.owner.mention}",
            embed=log_embed,
            view=decision_view,
        )

        await interaction.response.send_message(
            f"{self.owner.mention} انتظر إداري سوف يكون معك خلال دقائق إذا وافقوا لطلبك.",
            view=DismissView(self.owner.id),
            ephemeral=True,
        )


class RenameModal(discord.ui.Modal, title="تغيير اسم الروم"):
    new_name = discord.ui.TextInput(
        label="الاسم الجديد للروم",
        placeholder="اكتب الاسم الجديد...",
        min_length=1,
        max_length=100,
        required=True,
    )

    def __init__(self, channel: discord.VoiceChannel, owner_id: int):
        super().__init__()
        self.channel = channel
        self.owner_id = owner_id

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("هذا الخيار لصاحب الروم فقط.", ephemeral=True)
            return
        info = temp_rooms.get(self.channel.id, {})
        clean = exact_member_name(self.new_name.value)
        if info.get("sleeping"):
            info["base_name"] = strip_sleep_name(clean)
            temp_rooms[self.channel.id] = info
            await self.channel.edit(name=SLEEP_ROOM_NAME)
            await interaction.response.send_message("تم حفظ الاسم الجديد، وسيظهر عند فك وضع السكون.", ephemeral=True)
            return
        await self.channel.edit(name=clean)
        info["base_name"] = strip_sleep_name(clean)
        temp_rooms[self.channel.id] = info
        await interaction.response.send_message(f"تم تحديث اسم الروم إلى: **{clean}**", ephemeral=True)


class LimitModal(discord.ui.Modal, title="تحديد عدد الأعضاء"):
    limit_input = discord.ui.TextInput(
        label="اكتب العدد المطلوب (من 1 إلى 4000)",
        placeholder="مثال: 10",
        min_length=1,
        max_length=4,
        required=True,
    )

    def __init__(self, channel: discord.VoiceChannel, owner_id: int):
        super().__init__()
        self.channel = channel
        self.owner_id = owner_id

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("هذا الخيار لصاحب الروم فقط.", ephemeral=True)
            return
        raw = self.limit_input.value.strip()
        if not raw.isdigit():
            await interaction.response.send_message("يرجى إدخال رقم صحيح.", ephemeral=True)
            return
        num = int(raw)
        if num < 1:
            await interaction.response.send_message("الحد الأدنى هو 1.", ephemeral=True)
            return
        discord_limit = min(99, num)
        await self.channel.edit(user_limit=discord_limit)
        info = temp_rooms.get(self.channel.id, {})
        info["saved_limit"] = discord_limit
        info["locked"] = False
        temp_rooms[self.channel.id] = info
        await apply_member_access_overwrites(self.channel, info)
        note = " (تم ضبطه على 99 كحد أقصى في ديسكورد)" if num > 99 else ""
        await interaction.response.send_message(f"تم ضبط حد الأعضاء على **{discord_limit}**{note}.", ephemeral=True)


class TrustSelectView(discord.ui.View):
    def __init__(self, channel: discord.VoiceChannel, owner_id: int):
        super().__init__(timeout=120)
        self.channel = channel
        self.owner_id = owner_id

        select = discord.ui.UserSelect(
            placeholder="ابحث واختر عضواً لإعطائه ثقة لدخول الروم...",
            min_values=1,
            max_values=1,
        )
        select.callback = self.on_select
        self.add_item(select)

    async def on_select(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("لصاحب الروم فقط.", ephemeral=True)
            return
        uid = int(interaction.data["values"][0])
        info = temp_rooms.get(self.channel.id)
        if not info:
            return
        info["trusted_ids"].add(uid)
        info["untrusted_ids"].discard(uid)
        await apply_member_access_overwrites(self.channel, info)
        await interaction.response.send_message(f"تم إعطاء الثقة للعضو <@{uid}>.", ephemeral=True)


class UntrustSelectView(discord.ui.View):
    def __init__(self, channel: discord.VoiceChannel, owner_id: int):
        super().__init__(timeout=120)
        self.channel = channel
        self.owner_id = owner_id

        select = discord.ui.UserSelect(
            placeholder="اختر عضواً لمنعه من الدخول (عدم ثقة)...",
            min_values=1,
            max_values=1,
        )
        select.callback = self.on_select
        self.add_item(select)

    async def on_select(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("لصاحب الروم فقط.", ephemeral=True)
            return
        uid = int(interaction.data["values"][0])
        if uid == self.owner_id:
            await interaction.response.send_message("لا يمكن تطبيق عدم الثقة على صاحب الروم.", ephemeral=True)
            return
        info = temp_rooms.get(self.channel.id)
        if not info:
            return
        info["untrusted_ids"].add(uid)
        info["trusted_ids"].discard(uid)
        member = self.channel.guild.get_member(uid)
        if member and member.voice and member.voice.channel and member.voice.channel.id == self.channel.id:
            try:
                await member.move_to(None)
            except Exception:
                pass
        await apply_member_access_overwrites(self.channel, info)
        await interaction.response.send_message(f"تم تطبيق عدم الثقة على <@{uid}> ومنعه من الدخول.", ephemeral=True)


class BanRoomSelectView(discord.ui.View):
    def __init__(self, channel: discord.VoiceChannel, owner_id: int):
        super().__init__(timeout=120)
        self.channel = channel
        self.owner_id = owner_id
        self.selected_uid: int | None = None

        options = []
        for m in channel.members:
            if not m.bot and m.id != owner_id:
                options.append(discord.SelectOption(label=exact_member_name(m.display_name), value=str(m.id)))

        if not options:
            options.append(discord.SelectOption(label="لا يوجد أعضاء آخرون في الروم", value="none"))

        self.select = discord.ui.Select(placeholder="اختر عضواً من الموجودين في الروم...", options=options[:25])
        self.select.callback = self.on_choose
        self.add_item(self.select)

    async def on_choose(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("لصاحب الروم فقط.", ephemeral=True)
            return
        val = self.select.values[0]
        if val == "none":
            await interaction.response.send_message("لا يوجد عضو محدد.", ephemeral=True)
            return
        self.selected_uid = int(val)
        confirm_btn = discord.ui.Button(label="تأكيد الحظر والطرد", style=discord.ButtonStyle.danger)
        confirm_btn.callback = self.on_confirm
        view = discord.ui.View(timeout=60)
        view.add_item(confirm_btn)
        await interaction.response.send_message(
            f"هل أنت متأكد من طرد وحظر <@{self.selected_uid}> من الروم؟",
            view=view,
            ephemeral=True,
        )

    async def on_confirm(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id or not self.selected_uid:
            return
        uid = self.selected_uid
        info = temp_rooms.get(self.channel.id)
        if not info:
            return
        info["banned_ids"].add(uid)
        info["trusted_ids"].discard(uid)
        member = self.channel.guild.get_member(uid)
        if member and member.voice and member.voice.channel and member.voice.channel.id == self.channel.id:
            try:
                await member.move_to(None)
            except Exception:
                pass
        await apply_member_access_overwrites(self.channel, info)
        await interaction.response.send_message(f"تم فصل وحظر <@{uid}> من الروم.", ephemeral=True)


class UnbanRoomSelectView(discord.ui.View):
    def __init__(self, channel: discord.VoiceChannel, owner_id: int, banned_ids: set[int]):
        super().__init__(timeout=120)
        self.channel = channel
        self.owner_id = owner_id

        options = []
        for uid in banned_ids:
            m = channel.guild.get_member(uid)
            label = exact_member_name(m.display_name) if m else f"User {uid}"
            options.append(discord.SelectOption(label=label, value=str(uid)))

        if not options:
            options.append(discord.SelectOption(label="قائمة المحظورين فارغة", value="none"))

        select = discord.ui.Select(placeholder="اختر عضواً لرفع الحظر عنه...", options=options[:25])
        select.callback = self.on_unban
        self.add_item(select)

    async def on_unban(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("لصاحب الروم فقط.", ephemeral=True)
            return
        val = interaction.data["values"][0]
        if val == "none":
            await interaction.response.send_message("لا يوجد أعضاء محظورون.", ephemeral=True)
            return
        uid = int(val)
        info = temp_rooms.get(self.channel.id)
        if not info:
            return
        info["banned_ids"].discard(uid)
        member = self.channel.guild.get_member(uid)
        if member:
            try:
                await self.channel.set_permissions(member, overwrite=None)
            except Exception:
                pass
        await apply_member_access_overwrites(self.channel, info)
        await interaction.response.send_message(f"تم رفع الحظر عن <@{uid}>.", ephemeral=True)


class InviteSelectView(discord.ui.View):
    def __init__(self, channel: discord.VoiceChannel, owner: discord.Member):
        super().__init__(timeout=120)
        self.channel = channel
        self.owner = owner

        select = discord.ui.UserSelect(
            placeholder="ابحث واختر عضواً لدعوته إلى الروم...",
            min_values=1,
            max_values=1,
        )
        select.callback = self.on_invite
        self.add_item(select)

    async def on_invite(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner.id:
            await interaction.response.send_message("لصاحب الروم فقط.", ephemeral=True)
            return
        uid = int(interaction.data["values"][0])
        target = self.channel.guild.get_member(uid)
        if not target:
            await interaction.response.send_message("العضو غير موجود في السيرفر.", ephemeral=True)
            return

        invite_text = (
            f"العضو {self.owner.mention} يدعوك في روم {self.channel.name} "
            f"انضم له في سيرفر sudanship"
        )
        try:
            await target.send(invite_text)
            await interaction.response.send_message(f"تم إرسال الدعوة في الخاص إلى {target.mention}.", ephemeral=True)
        except Exception:
            await interaction.response.send_message(
                f"{self.owner.mention} هذا العضو حسابه مغلق ({target.mention}).",
                view=DismissView(self.owner.id),
                ephemeral=True,
            )


class ControlActionButton(discord.ui.Button):
    def __init__(self, action_key: str, emoji_obj: discord.Emoji | None, fallback_title: str, row: int):
        super().__init__(
            label=None if emoji_obj else fallback_title,
            emoji=emoji_obj,
            style=discord.ButtonStyle.secondary,
            row=row,
            custom_id=f"ctrl_{action_key}",
        )
        self.action_key = action_key

    async def callback(self, interaction: discord.Interaction):
        parent_view: RoomControlView = self.view  # type: ignore
        ch, info = await parent_view._get_room_and_owner(interaction)
        if not ch or not info:
            return

        act = self.action_key

        if act == "rename":
            await interaction.response.send_modal(RenameModal(ch, interaction.user.id))

        elif act == "limit":
            await interaction.response.send_modal(LimitModal(ch, interaction.user.id))

        elif act == "lock":
            if not info.get("locked") and ch.user_limit:
                info["saved_limit"] = ch.user_limit
            current_count = max(1, min(99, len([m for m in ch.members if not m.bot])))
            info["locked"] = True
            await ch.edit(user_limit=current_count)
            await apply_member_access_overwrites(ch, info)
            await interaction.response.send_message(f"تم قفل الروم وتحديد العدد الحالي ({current_count}).", ephemeral=True)

        elif act == "unlock":
            restored = info.get("saved_limit", 0)
            info["locked"] = False
            await ch.edit(user_limit=restored)
            await apply_member_access_overwrites(ch, info)
            await interaction.response.send_message(
                f"تم فتح الروم وإرجاع الحد إلى: **{'غير محدد' if restored == 0 else restored}**.", ephemeral=True
            )

        elif act == "show":
            info["hidden"] = False
            await apply_member_access_overwrites(ch, info)
            await interaction.response.send_message("تم إظهار الروم.", ephemeral=True)

        elif act == "hide":
            info["hidden"] = True
            await apply_member_access_overwrites(ch, info)
            await interaction.response.send_message("تم إخفاء الروم.", ephemeral=True)

        elif act == "unlock_chat":
            info["chat_locked"] = False
            await apply_member_access_overwrites(ch, info)
            await interaction.response.send_message("تم فتح دردشة الروم.", ephemeral=True)

        elif act == "lock_chat":
            info["chat_locked"] = True
            await apply_member_access_overwrites(ch, info)
            await interaction.response.send_message("تم قفل دردشة الروم.", ephemeral=True)

        elif act == "sleep":
            owner_member = ch.guild.get_member(info["owner_id"]) or interaction.user

            if not info.get("sleeping", False):
                if not is_sleep_name(ch.name):
                    info["base_name"] = strip_sleep_name(ch.name)
                elif not info.get("base_name"):
                    info["base_name"] = exact_member_name(owner_member.display_name)
                info["sleeping"] = True
                if isinstance(owner_member, discord.Member) and owner_member.voice:
                    try:
                        await owner_member.edit(deafen=True, mute=True)
                    except Exception:
                        pass
                await ch.edit(name=SLEEP_ROOM_NAME)
                await apply_member_access_overwrites(ch, info)
                await interaction.response.send_message(f"تم تفعيل وضع السكون ({SLEEP_ROOM_NAME}) وتفعيل الديفن.", ephemeral=True)
            else:
                info["sleeping"] = False
                restored_name = info.get("base_name") or exact_member_name(owner_member.display_name)
                if isinstance(owner_member, discord.Member) and owner_member.voice:
                    try:
                        await owner_member.edit(deafen=False, mute=False)
                    except Exception:
                        pass
                await ch.edit(name=restored_name)
                await apply_member_access_overwrites(ch, info)
                await interaction.response.send_message(f"تم فك وضع السكون وإرجاع اسم الروم إلى: **{restored_name}**", ephemeral=True)

        elif act == "trust":
            await interaction.response.send_message(
                "اختر العضو لمنحه الثقة:",
                view=TrustSelectView(ch, interaction.user.id),
                ephemeral=True,
            )

        elif act == "untrust":
            await interaction.response.send_message(
                "اختر العضو لتطبيق عدم الثقة:",
                view=UntrustSelectView(ch, interaction.user.id),
                ephemeral=True,
            )

        elif act == "ban":
            await interaction.response.send_message(
                "اختر العضو لحظر وطرده من الروم:",
                view=BanRoomSelectView(ch, interaction.user.id),
                ephemeral=True,
            )

        elif act == "unban":
            await interaction.response.send_message(
                "اختر العضو لرفع الحظر عنه:",
                view=UnbanRoomSelectView(ch, interaction.user.id, info.get("banned_ids", set())),
                ephemeral=True,
            )

        elif act == "invite":
            await interaction.response.send_message(
                "اختر العضو لإرسال الدعوة له:",
                view=InviteSelectView(ch, interaction.user),
                ephemeral=True,
            )

        elif act == "clear_chat":
            await interaction.response.defer(ephemeral=True)
            try:
                await ch.purge(limit=100)
            except Exception:
                pass
            info["panel_message_ids"] = []
            await send_control_panel(ch, interaction.user, delete_previous=False)
            await interaction.followup.send("تم حذف الدردشة وإعادة إرسال اللوحة.", ephemeral=True)

        elif act == "mute_all":
            muted_now = set()
            for m in ch.members:
                if not m.bot and m.id != info["owner_id"]:
                    try:
                        await m.edit(mute=True)
                        muted_now.add(m.id)
                    except Exception:
                        pass
            info["muted_ids"] = muted_now
            await interaction.response.send_message("تم تطبيق الميوت العام على الأعضاء في الروم.", ephemeral=True)

        elif act == "unmute_all":
            for m in ch.members:
                if not m.bot and m.id != info["owner_id"]:
                    try:
                        await m.edit(mute=False)
                    except Exception:
                        pass
            info["muted_ids"].clear()
            await interaction.response.send_message("تم فك الميوت عن الأعضاء في الروم.", ephemeral=True)

        elif act == "info":
            info_embed = discord.Embed(
                title="معلومات روم sudanship",
                description=INFO_EMBED_DESCRIPTION,
                color=discord.Color.blurple(),
            )
            await interaction.response.send_message(embed=info_embed, ephemeral=True)

        elif act == "staff_alert":
            if not interaction.guild:
                return
            log_channel_id = alert_channels.get(interaction.guild.id)
            if not log_channel_id:
                await interaction.response.send_message(
                    "لم يتم تحديد قناة الإشعارات الإدارية بعد. استخدم الأمر `-كنترول #الروم`.",
                    ephemeral=True,
                )
                return
            log_ch = interaction.guild.get_channel(log_channel_id)
            if not isinstance(log_ch, discord.TextChannel):
                await interaction.response.send_message("قناة الإشعارات الإدارية غير صالحة.", ephemeral=True)
                return
            await interaction.response.send_modal(StaffAlertModal(ch, interaction.user, log_ch))


class RoomControlView(discord.ui.View):
    def __init__(self, guild: discord.Guild | None, channel_id: int, owner_id: int):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        self.owner_id = owner_id
        for action_key, emoji_cands, fallback_title, row in BUTTON_LAYOUT:
            emoji_obj = resolve_guild_emoji(guild, emoji_cands)
            self.add_item(ControlActionButton(action_key, emoji_obj, fallback_title, row))

    async def _get_room_and_owner(self, interaction: discord.Interaction) -> tuple[discord.VoiceChannel | None, dict | None]:
        info = temp_rooms.get(self.channel_id)
        current_owner = info["owner_id"] if info else self.owner_id
        if interaction.user.id != current_owner:
            await interaction.response.send_message("هذا التحكم خاص بصاحب الروم فقط.", ephemeral=True)
            return None, None
        ch = interaction.guild.get_channel(self.channel_id) if interaction.guild else None
        if not isinstance(ch, discord.VoiceChannel) or not info:
            await interaction.response.send_message("الروم غير متاح حالياً.", ephemeral=True)
            return None, None
        return ch, info


async def send_control_panel(channel: discord.VoiceChannel, owner: discord.Member, delete_previous: bool = True):
    info = temp_rooms.get(channel.id)
    if not info:
        return
    if control_panel_paused.get(channel.guild.id, False):
        return

    if delete_previous:
        for msg_id in info.get("panel_message_ids", []):
            try:
                old_msg = await channel.fetch_message(msg_id)
                await old_msg.delete()
            except Exception:
                pass
        info["panel_message_ids"] = []

    humans = [m for m in channel.members if not m.bot]
    profile_buf = await render_profile_box(owner, humans)

    # إرسال الصور مرتبة تحت بعض في رسائل منفصلة
    sent_ids: list[int] = []
    if os.path.exists(BANNER_PATH):
        m1 = await channel.send(file=discord.File(BANNER_PATH, filename="control_banner.png"))
        sent_ids.append(m1.id)

    m2 = await channel.send(file=discord.File(profile_buf, filename="profile_box_live.png"))
    sent_ids.append(m2.id)

    view = RoomControlView(channel.guild, channel.id, owner.id)

    if os.path.exists(GUIDE_PANEL_PATH):
        # إرفاق الأزرار مباشرة مع نهاية صورة الشرح/الأزرار لتكون متناسقة مع عرض الصورة
        m3 = await channel.send(
            file=discord.File(GUIDE_PANEL_PATH, filename="guide_panel.png"),
            view=view,
        )
        sent_ids.append(m3.id)
    else:
        msg_view = await channel.send(view=view)
        sent_ids.append(msg_view.id)

    info["panel_message_ids"] = sent_ids
    temp_rooms[channel.id] = info


async def room_refresh_loop(channel_id: int):
    await asyncio.sleep(3.5)
    while channel_id in temp_rooms:
        try:
            info = temp_rooms.get(channel_id)
            if not info:
                break
            guild = bot.get_guild(info["guild_id"])
            if not guild:
                break
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.VoiceChannel):
                temp_rooms.pop(channel_id, None)
                break

            humans = [m for m in channel.members if not m.bot]
            if len(humans) == 0:
                temp_rooms.pop(channel_id, None)
                try:
                    await channel.delete(reason="Voice room empty")
                except Exception:
                    pass
                break

            owner = guild.get_member(info["owner_id"]) or humans[0]
            if info.get("dirty", False):
                info["dirty"] = False
                await send_control_panel(channel, owner, delete_previous=True)
        except Exception:
            pass
        await asyncio.sleep(4.0)


def is_create_room_channel(channel: discord.abc.GuildChannel | None) -> bool:
    if not isinstance(channel, discord.VoiceChannel):
        return False
    if channel.id in CREATE_ROOM_CHANNEL_IDS:
        return True
    return channel.name.strip().lower() in CREATE_ROOM_NAMES


@bot.command(name="كنترول")
@commands.has_permissions(administrator=True)
async def set_control_log(ctx: commands.Context, channel: discord.TextChannel | None = None):
    target_ch = channel or ctx.channel
    alert_channels[ctx.guild.id] = target_ch.id
    await ctx.send(f"تم تعيين قناة الإشعارات الإدارية إلى {target_ch.mention}.")


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if member.bot:
        return

    if before.channel and before.channel.id in temp_rooms and (not after.channel or after.channel.id != before.channel.id):
        b_info = temp_rooms.get(before.channel.id)
        if b_info and member.id in b_info.get("muted_ids", set()):
            b_info["muted_ids"].discard(member.id)
            try:
                await member.edit(mute=False)
            except Exception:
                pass

    if after.channel and is_create_room_channel(after.channel):
        guild = member.guild
        exact_name = exact_member_name(member.display_name)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=True, send_messages=True),
            member: discord.PermissionOverwrite(
                view_channel=True,
                connect=True,
                send_messages=True,
                manage_channels=True,
                move_members=True,
                mute_members=True,
                deafen_members=True,
            ),
        }
        new_channel = await guild.create_voice_channel(
            name=exact_name,
            category=after.channel.category,
            overwrites=overwrites,
            reason=f"Created by {member}",
        )
        temp_rooms[new_channel.id] = {
            "guild_id": guild.id,
            "owner_id": member.id,
            "base_name": exact_name,
            "saved_limit": 0,
            "locked": False,
            "sleeping": False,
            "hidden": False,
            "chat_locked": False,
            "trusted_ids": set(),
            "untrusted_ids": set(),
            "banned_ids": set(),
            "muted_ids": set(),
            "dirty": False,
            "panel_message_ids": [],
        }
        await member.move_to(new_channel)
        await send_control_panel(new_channel, member, delete_previous=False)
        bot.loop.create_task(room_refresh_loop(new_channel.id))

    affected = []
    if before.channel and before.channel.id in temp_rooms:
        affected.append(before.channel)
    if after.channel and after.channel.id in temp_rooms and after.channel not in affected:
        affected.append(after.channel)

    # معالجة وضع -سكوت للروم المعني فقط (خروج عضو، تفريغ الروم، أو دخول عضو جديد)
    if before.channel and isinstance(before.channel, discord.VoiceChannel) and (
        not after.channel or after.channel.id != before.channel.id
    ):
        key_b = (before.channel.guild.id, before.channel.id)
        muted_set_b = silenced_room_members.get(key_b, set())
        if member.id in muted_set_b:
            muted_set_b.discard(member.id)
            if member.voice and member.voice.channel and member.voice.channel.id != before.channel.id:
                asyncio.create_task(member.edit(mute=False))
        rem_humans = [m for m in before.channel.members if not m.bot]
        if len(rem_humans) == 0:
            silence_active_rooms.pop(key_b, None)
            if muted_set_b:
                unmute_coros = []
                for uid_m in list(muted_set_b):
                    mem_m = before.channel.guild.get_member(uid_m)
                    if mem_m and mem_m.voice and mem_m.voice.mute:
                        unmute_coros.append(mem_m.edit(mute=False))
                muted_set_b.clear()
                silenced_room_members.pop(key_b, None)
                if unmute_coros:
                    asyncio.create_task(asyncio.gather(*unmute_coros, return_exceptions=True))

    if after.channel and isinstance(after.channel, discord.VoiceChannel) and (
        not before.channel or before.channel.id != after.channel.id
    ):
        key_a = (after.channel.guild.id, after.channel.id)
        if silence_active_rooms.get(key_a, False) and not _is_high_staff(member):
            muted_set_a = silenced_room_members.setdefault(key_a, set())
            muted_set_a.add(member.id)
            asyncio.create_task(member.edit(mute=True))

    for ch in affected:
        info = temp_rooms.get(ch.id)
        if not info:
            continue
        humans = [m for m in ch.members if not m.bot]
        if len(humans) == 0:
            temp_rooms.pop(ch.id, None)
            try:
                await ch.delete(reason="Temporary room empty")
            except Exception:
                pass
        else:
            if info["owner_id"] not in [m.id for m in humans]:
                info["owner_id"] = humans[0].id
                info["trusted_ids"].clear()
            await apply_member_access_overwrites(ch, info)
            info["dirty"] = True


# ==============================================================================
# نظام تتبع رياكتات الإدارة (-q) والتصفير التلقائي كل يوم سبت
# ==============================================================================

MANAGEMENT_ROLE_NAMES = {"management", "managment", "إدارة", "الادارة"}
TRACKED_REACTION_CHANNELS = {
    "locket",
    "feelings",
    "azkar",
    "ajr",
    "news",
    "events",
    "boost",
    "art",
    "confessions",
}
TRACKED_CHANNEL_ORDER = [
    "locket",
    "feelings",
    "azkar",
    "ajr",
    "news",
    "events",
    "boost",
    "art",
    "confessions",
]
REACTIONS_PER_POINT = 10
REACTION_STATS_FILE = "reaction_stats.json"

# guild_id -> { user_id_str: { "total_reactions": int, "channels": { ch_name: { "reactions": int, "messages": set/list } } } }
reaction_stats: dict[str, dict[str, dict]] = {}


def _load_reaction_stats():
    global reaction_stats
    if not os.path.exists(REACTION_STATS_FILE):
        reaction_stats = {}
        return
    try:
        with open(REACTION_STATS_FILE, "r", encoding="utf-8") as fp:
            raw = json.load(fp)
        if isinstance(raw, dict):
            reaction_stats = raw
        else:
            reaction_stats = {}
    except Exception:
        reaction_stats = {}


def _save_reaction_stats():
    try:
        serializable = {}
        for gid, users in reaction_stats.items():
            serializable[gid] = {}
            for uid, udata in users.items():
                chs_out = {}
                for ch_name, cdata in udata.get("channels", {}).items():
                    msgs = cdata.get("messages", [])
                    if isinstance(msgs, set):
                        msgs = list(msgs)
                    chs_out[ch_name] = {
                        "reactions": int(cdata.get("reactions", 0)),
                        "messages": msgs,
                    }
                serializable[gid][uid] = {
                    "total_reactions": int(udata.get("total_reactions", 0)),
                    "channels": chs_out,
                }
        with open(REACTION_STATS_FILE, "w", encoding="utf-8") as fp:
            json.dump(serializable, fp, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _is_management_member(member: discord.abc.User | discord.Member | None) -> bool:
    if not isinstance(member, discord.Member) or member.bot:
        return False
    for r in member.roles:
        if r.name.strip().lower() in MANAGEMENT_ROLE_NAMES:
            return True
    return False


def _normalize_tracked_channel_name(channel: discord.abc.GuildChannel | discord.Thread | None) -> str | None:
    if channel is None:
        return None
    raw_name = getattr(channel, "name", "") or ""
    low = raw_name.strip().lower().lstrip("#")
    if low in TRACKED_REACTION_CHANNELS:
        return low
    # دعم الأسماء المركبة مثل locket-1 أو confessions-chat
    for base in TRACKED_CHANNEL_ORDER:
        if low == base or low.startswith(f"{base}-") or low.startswith(f"{base}_"):
            return base
    return None


def _ensure_user_stat(guild_id: int, user_id: int) -> dict:
    gkey = str(guild_id)
    ukey = str(user_id)
    if gkey not in reaction_stats:
        reaction_stats[gkey] = {}
    if ukey not in reaction_stats[gkey]:
        reaction_stats[gkey][ukey] = {
            "total_reactions": 0,
            "channels": {},
        }
    return reaction_stats[gkey][ukey]


def _record_reaction_delta(guild_id: int, user_id: int, ch_key: str, message_id: int, delta: int):
    udata = _ensure_user_stat(guild_id, user_id)
    chs = udata.setdefault("channels", {})
    cdata = chs.setdefault(ch_key, {"reactions": 0, "messages": []})
    msgs = cdata.get("messages", [])
    if not isinstance(msgs, list):
        msgs = list(msgs)

    new_ch_reacts = max(0, int(cdata.get("reactions", 0)) + delta)
    cdata["reactions"] = new_ch_reacts

    if delta > 0 and message_id not in msgs:
        msgs.append(message_id)
    elif delta < 0 and new_ch_reacts == 0 and message_id in msgs:
        msgs.remove(message_id)

    cdata["messages"] = msgs

    total = sum(int(item.get("reactions", 0)) for item in chs.values())
    udata["total_reactions"] = total
    _save_reaction_stats()
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_refresh_active_q_embeds(guild_id, user_id))
    except RuntimeError:
        pass


def _reset_guild_reaction_stats(guild_id: int):
    gkey = str(guild_id)
    if gkey in reaction_stats:
        reaction_stats[gkey] = {}
        _save_reaction_stats()


def _next_saturday_midnight() -> datetime:
    now = datetime.now()
    # في Python: Monday=0 .. Friday=4, Saturday=5, Sunday=6
    days_ahead = (5 - now.weekday()) % 7
    target_date = (now + timedelta(days=days_ahead)).date()
    next_sat = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0)
    if next_sat <= now:
        next_sat += timedelta(days=7)
    return next_sat


def _build_q_embed(guild: discord.Guild, target_member: discord.Member) -> discord.Embed:
    udata = _ensure_user_stat(guild.id, target_member.id)
    total_reactions = int(udata.get("total_reactions", 0))
    earned_points = total_reactions // REACTIONS_PER_POINT
    remainder_reactions = total_reactions % REACTIONS_PER_POINT
    next_reset = _next_saturday_midnight().strftime("%Y-%m-%d %I:%M %p")

    chs_data = udata.get("channels", {})
    lines = []
    for ch_name in TRACKED_CHANNEL_ORDER:
        c_info = chs_data.get(ch_name, {})
        r_cnt = int(c_info.get("reactions", 0))
        m_cnt = len(c_info.get("messages", []))
        lines.append(f"**#{ch_name}** — `{r_cnt:,}` reactions (`{m_cnt}` messages)")

    embed = discord.Embed(
        title="Staff Reaction Statistics",
        description=(
            f"**Admin:** {target_member.mention} (`{exact_member_name(target_member.display_name)}`)" + chr(10) +
            f"**Total Reactions:** `{total_reactions:,}`" + chr(10) +
            f"**Reaction Points:** `{earned_points}` pts (`{REACTIONS_PER_POINT}` reactions = `1` point • `{remainder_reactions}/{REACTIONS_PER_POINT}` to next point)"
        ),
        color=discord.Color.from_rgb(185, 28, 28),
        timestamp=datetime.now(),
    )
    embed.set_author(
        name=f"{exact_member_name(target_member.display_name)} • management",
        icon_url=target_member.display_avatar.url,
    )
    embed.set_thumbnail(url=target_member.display_avatar.url)
    embed.add_field(
        name="Reactions by Channel",
        value=chr(10).join(lines),
        inline=False,
    )
    embed.set_footer(text=f"sudanship • Auto-reset every Saturday ({next_reset})")
    return embed


class ReactionStatsView(discord.ui.View):
    def __init__(self, guild_id: int, target_user_id: int, requester_id: int):
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.target_user_id = target_user_id
        self.requester_id = requester_id

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary)
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        if not guild:
            return
        member = guild.get_member(self.target_user_id)
        if not member:
            try:
                member = await guild.fetch_member(self.target_user_id)
            except Exception:
                member = None
        if not member:
            await interaction.response.send_message("العضو غير موجود في السيرفر.", ephemeral=True)
            return
        embed = _build_q_embed(guild, member)
        await interaction.response.edit_message(embed=embed, view=self)


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if not payload.guild_id or not payload.user_id:
        return
    if bot.user and payload.user_id == bot.user.id:
        return

    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return

    member = payload.member or guild.get_member(payload.user_id)
    if not member:
        try:
            member = await guild.fetch_member(payload.user_id)
        except Exception:
            member = None

    if not _is_management_member(member):
        return

    channel = guild.get_channel(payload.channel_id)
    ch_key = _normalize_tracked_channel_name(channel)
    if not ch_key:
        return

    _record_reaction_delta(payload.guild_id, payload.user_id, ch_key, payload.message_id, +1)


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    if not payload.guild_id or not payload.user_id:
        return
    if bot.user and payload.user_id == bot.user.id:
        return

    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return

    member = guild.get_member(payload.user_id)
    if not member:
        try:
            member = await guild.fetch_member(payload.user_id)
        except Exception:
            member = None

    if member is not None and not _is_management_member(member):
        return

    channel = guild.get_channel(payload.channel_id)
    ch_key = _normalize_tracked_channel_name(channel)
    if not ch_key:
        return

    _record_reaction_delta(payload.guild_id, payload.user_id, ch_key, payload.message_id, -1)


# تتبع رسائل أمر -q المفتوحة لكل إداري لتحديثها تلقائياً عند إضافة أو إزالة رياكت
# key: (guild_id, target_user_id) -> list of (channel_id, message_id)
active_q_messages: dict[tuple[int, int], list[tuple[int, int]]] = {}


async def _refresh_active_q_embeds(guild_id: int, target_user_id: int):
    key = (guild_id, target_user_id)
    entries = active_q_messages.get(key, [])
    if not entries:
        return
    guild = bot.get_guild(guild_id)
    if not guild:
        return
    member = guild.get_member(target_user_id)
    if not member:
        try:
            member = await guild.fetch_member(target_user_id)
        except Exception:
            member = None
    if not member:
        return

    new_embed = _build_q_embed(guild, member)
    remaining: list[tuple[int, int]] = []
    for ch_id, msg_id in entries:
        ch = guild.get_channel(ch_id)
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            continue
        try:
            msg = await ch.fetch_message(msg_id)
            await msg.edit(embed=new_embed)
            remaining.append((ch_id, msg_id))
        except discord.NotFound:
            pass
        except Exception:
            remaining.append((ch_id, msg_id))
    active_q_messages[key] = remaining[-5:]


@bot.command(name="q")
async def reaction_points_cmd(ctx: commands.Context, member: discord.Member | None = None):
    if not ctx.guild:
        return
    target = member or (ctx.author if isinstance(ctx.author, discord.Member) else None)
    if not target:
        return
    if not _is_management_member(target):
        await ctx.send("هذا الأمر مخصص لأصحاب رول `management` فقط.", delete_after=10)
        return

    embed = _build_q_embed(ctx.guild, target)
    view = ReactionStatsView(ctx.guild.id, target.id, ctx.author.id)
    sent_msg = await ctx.send(embed=embed, view=view)
    key = (ctx.guild.id, target.id)
    bucket = active_q_messages.setdefault(key, [])
    bucket.append((ctx.channel.id, sent_msg.id))
    active_q_messages[key] = bucket[-5:]


@tasks.loop(minutes=1)
async def weekly_saturday_reset_task():
    now = datetime.now()
    # تصفير تلقائي بداية كل يوم سبت (Saturday == 5 عند 00:00)
    if now.weekday() == 5 and now.hour == 0 and now.minute == 0:
        for gid in list(reaction_stats.keys()):
            if gid.isdigit():
                _reset_guild_reaction_stats(int(gid))
        for guild in bot.guilds:
            _reset_guild_reaction_stats(guild.id)
        await asyncio.sleep(65)


@weekly_saturday_reset_task.before_loop
async def before_weekly_saturday_reset_task():
    await bot.wait_until_ready()


_load_reaction_stats()

@bot.event
async def on_ready():
    if not weekly_saturday_reset_task.is_running():
        weekly_saturday_reset_task.start()
    print(f"Bot ready: {bot.user} ({bot.user.id})")




# ==============================================================================
# أوامر high staff: -ايقاف ، -تشغيل ، -سكوت ، -فك
# ==============================================================================


def _resolve_target_voice_room(ctx: commands.Context) -> discord.VoiceChannel | None:
    if isinstance(ctx.author, discord.Member) and ctx.author.voice and isinstance(ctx.author.voice.channel, discord.VoiceChannel):
        return ctx.author.voice.channel
    if isinstance(ctx.channel, discord.VoiceChannel):
        return ctx.channel
    return None


async def _unmute_room_fast(guild: discord.Guild, room: discord.VoiceChannel | None):
    if room is not None:
        key = (guild.id, room.id)
        silence_active_rooms.pop(key, None)
        tracked_ids = silenced_room_members.pop(key, set())
        coros = []
        seen = set()
        for m in room.members:
            if not m.bot and m.id not in seen and m.voice and m.voice.mute:
                seen.add(m.id)
                coros.append(m.edit(mute=False))
        for uid in tracked_ids:
            if uid not in seen:
                m = guild.get_member(uid)
                if m and m.voice and m.voice.mute:
                    seen.add(uid)
                    coros.append(m.edit(mute=False))
        if coros:
            await asyncio.gather(*coros, return_exceptions=True)
        return

    # إذا لم يكن هناك روم محدد، فك الميوت عن الرومات المفعّل فيها السكوت فقط وبسرعة
    silence_active_rooms.clear()
    coros = []
    seen = set()
    for (gid, ch_id), uids in list(silenced_room_members.items()):
        if gid != guild.id:
            continue
        silenced_room_members.pop((gid, ch_id), None)
        ch = guild.get_channel(ch_id)
        if isinstance(ch, discord.VoiceChannel):
            for m in ch.members:
                if not m.bot and m.id not in seen and m.voice and m.voice.mute:
                    seen.add(m.id)
                    coros.append(m.edit(mute=False))
        for uid in uids:
            if uid not in seen:
                m = guild.get_member(uid)
                if m and m.voice and m.voice.mute:
                    seen.add(uid)
                    coros.append(m.edit(mute=False))
    if coros:
        await asyncio.gather(*coros, return_exceptions=True)


@bot.command(name="ايقاف")
async def pause_control_cmd(ctx: commands.Context):
    if not ctx.guild or not isinstance(ctx.author, discord.Member):
        return
    if not _is_high_staff(ctx.author):
        return
    control_panel_paused[ctx.guild.id] = True
    await ctx.send("☑️")


@bot.command(name="تشغيل")
async def resume_control_cmd(ctx: commands.Context):
    if not ctx.guild or not isinstance(ctx.author, discord.Member):
        return
    if not _is_high_staff(ctx.author):
        return
    control_panel_paused[ctx.guild.id] = False
    for ch_id, info in list(temp_rooms.items()):
        ch = ctx.guild.get_channel(ch_id)
        if isinstance(ch, discord.VoiceChannel):
            humans = [m for m in ch.members if not m.bot]
            if humans:
                owner = ctx.guild.get_member(info.get("owner_id", 0)) or humans[0]
                asyncio.create_task(send_control_panel(ch, owner, delete_previous=True))
    await ctx.send("☑️")


@bot.command(name="سكوت")
async def silence_voice_cmd(ctx: commands.Context):
    if not ctx.guild or not isinstance(ctx.author, discord.Member):
        return
    if not _is_high_staff(ctx.author):
        return
    room = _resolve_target_voice_room(ctx)
    if not room:
        return
    key = (ctx.guild.id, room.id)
    silence_active_rooms[key] = True
    muted_set = silenced_room_members.setdefault(key, set())
    coros = []
    for m in room.members:
        if not m.bot and not _is_high_staff(m):
            muted_set.add(m.id)
            coros.append(m.edit(mute=True))
    if coros:
        await asyncio.gather(*coros, return_exceptions=True)
    await ctx.send("☑️")


@bot.command(name="فك")
async def unmute_all_cmd(ctx: commands.Context):
    if not ctx.guild or not isinstance(ctx.author, discord.Member):
        return
    if not _is_high_staff(ctx.author):
        return
    room = _resolve_target_voice_room(ctx)
    await _unmute_room_fast(ctx.guild, room)
    await ctx.send("☑️")


TOKEN = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN")
if TOKEN:
    bot.run(TOKEN)
