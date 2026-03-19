import discord
from discord.ext import commands
from discord import app_commands
import json
import os
from datetime import datetime, timedelta
import asyncio
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

# ============================================================
# AYARLAR - Kendi sunucuna göre düzenle
# ============================================================
BOT_TOKEN = os.getenv("TOKEN")

# Rol isimleri (sunucuna göre düzenle)
YONETICI_ROL_ISMI  = "Yönetici"   # /panel, /logs, /izin, /cooldown-sıfırla kullanabilecek rol
TESTER_ROL_ISMI    = "Tester"     # ticket'a eklenecek ve /sonuç kullanabilecek rol
AAC_ROL_ISMI       = "AAC"        # /hilelist kullanabilecek rol
HILELIST_ROL_ISMI  = "Hilelist"   # /hilelist ile verilecek rol (Test Ol'u engeller)

# Kategori ismi (ticket'ların açılacağı kategori)
TICKET_KATEGORI_ISMI = "Ticket"

# Cooldown süresi (gün)
COOLDOWN_GUN = 5

# Özel emoji ID (Test Ol butonu için)
OZEL_EMOJI_ID = 1449761115709116416

# Guard: kaç silme işleminde ceza verilsin
GUARD_LIMIT = 3

# Veri dosyaları
COOLDOWN_DOSYA = "cooldowns.json"
GUARD_DOSYA    = "guard.json"
# ============================================================

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree


# ════════════════════════════════════════════════════════════
# KEEP ALIVE — http.server (Flask gerektirmez)
# ════════════════════════════════════════════════════════════

class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot calisıyor!")

    def log_message(self, format, *args):
        pass  # Konsol kirliliğini önler

def keep_alive():
    server = HTTPServer(("0.0.0.0", 8080), _Handler)
    t = threading.Thread(target=server.serve_forever)
    t.daemon = True
    t.start()


# ════════════════════════════════════════════════════════════
# YARDIMCI FONKSİYONLAR — Cooldown
# ════════════════════════════════════════════════════════════

def cooldown_yukle():
    if os.path.exists(COOLDOWN_DOSYA):
        with open(COOLDOWN_DOSYA, "r") as f:
            return json.load(f)
    return {}

def cooldown_kaydet(data):
    with open(COOLDOWN_DOSYA, "w") as f:
        json.dump(data, f)

def kullanici_cooldown_kontrol(user_id: int):
    data = cooldown_yukle()
    key = str(user_id)
    if key not in data:
        return True, None
    son_kullanim = datetime.fromisoformat(data[key])
    fark = datetime.utcnow() - son_kullanim
    if fark >= timedelta(days=COOLDOWN_GUN):
        return True, None
    kalan = timedelta(days=COOLDOWN_GUN) - fark
    return False, kalan

def cooldown_guncelle(user_id: int):
    data = cooldown_yukle()
    data[str(user_id)] = datetime.utcnow().isoformat()
    cooldown_kaydet(data)

def sure_formatla(td: timedelta) -> str:
    total  = int(td.total_seconds())
    gun    = total // 86400
    saat   = (total % 86400) // 3600
    dakika = (total % 3600) // 60
    parts  = []
    if gun:    parts.append(f"{gun} gün")
    if saat:   parts.append(f"{saat} saat")
    if dakika: parts.append(f"{dakika} dakika")
    return " ".join(parts) if parts else "az bir süre"


# ════════════════════════════════════════════════════════════
# YARDIMCI FONKSİYONLAR — Guard
# ════════════════════════════════════════════════════════════

def guard_yukle() -> dict:
    if os.path.exists(GUARD_DOSYA):
        with open(GUARD_DOSYA, "r") as f:
            return json.load(f)
    return {}

def guard_kaydet(data: dict):
    with open(GUARD_DOSYA, "w") as f:
        json.dump(data, f, indent=2)

def guard_log_kanal_id(guild_id: int):
    data = guard_yukle()
    val = data.get("logs_kanal", {}).get(str(guild_id))
    return int(val) if val else None

def guard_izinli_mi(guild_id: int, user_id: int) -> bool:
    data = guard_yukle()
    izinliler = data.get("izinliler", {}).get(str(guild_id), [])
    return str(user_id) in izinliler

def guard_sayac_artir(guild_id: int, user_id: int, tip: str) -> int:
    data = guard_yukle()
    uye_sayac = (
        data.setdefault("sayaclar", {})
            .setdefault(str(guild_id), {})
            .setdefault(str(user_id), {"kanal": 0, "rol": 0})
    )
    uye_sayac[tip] += 1
    guard_kaydet(data)
    return uye_sayac[tip]

def guard_sayac_sifirla(guild_id: int, user_id: int):
    data = guard_yukle()
    try:
        data["sayaclar"][str(guild_id)][str(user_id)] = {"kanal": 0, "rol": 0}
        guard_kaydet(data)
    except KeyError:
        pass

async def guard_logs_gonder(guild: discord.Guild, embed: discord.Embed):
    kanal_id = guard_log_kanal_id(guild.id)
    if not kanal_id:
        return
    kanal = guild.get_channel(kanal_id)
    if kanal:
        try:
            await kanal.send(embed=embed)
        except Exception:
            pass


# ════════════════════════════════════════════════════════════
# GUARD — Ortak işleyici
# ════════════════════════════════════════════════════════════

async def _guard_isle(guild: discord.Guild, silici, tip: str, isim: str, nesne_id: int):
    if silici is None or silici.bot:
        return

    izinli = guard_izinli_mi(guild.id, silici.id)

    renk   = 0xE74C3C if tip == "kanal" else 0xE67E22
    baslik = "Kanal Silindi" if tip == "kanal" else "Rol Silindi"
    alan   = "📌 Kanal" if tip == "kanal" else "🎭 Rol"

    log_embed = discord.Embed(title=f"🗑️ {baslik}", color=renk, timestamp=datetime.utcnow())
    log_embed.add_field(name=alan,            value=f"`{isim}`",                     inline=True)
    log_embed.add_field(name="👤 Silen",      value=silici.mention,                  inline=True)
    log_embed.add_field(name="🛡️ İzinli",     value="✅ Evet" if izinli else "❌ Hayır", inline=True)
    log_embed.set_footer(text=f"ID: {nesne_id}")
    await guard_logs_gonder(guild, log_embed)

    # İzinli üyeye ceza uygulanmaz
    if izinli:
        return

    sayi = guard_sayac_artir(guild.id, silici.id, tip)

    if sayi >= GUARD_LIMIT:
        guard_sayac_sifirla(guild.id, silici.id)

        member = guild.get_member(silici.id)
        kaldirilacak = []
        if member:
            try:
                kaldirilacak = [r for r in member.roles if not r.is_default() and r < guild.me.top_role]
                if kaldirilacak:
                    await member.remove_roles(*kaldirilacak, reason=f"Guard: {GUARD_LIMIT} {tip} sildi")
            except Exception:
                pass

        ceza_embed = discord.Embed(
            title="🚨 GUARD — Üye Cezalandırıldı",
            description=(
                f"{silici.mention} **{GUARD_LIMIT} {tip}** sildiği için "
                f"tüm rolleri otomatik olarak alındı!"
            ),
            color=0xFF0000, timestamp=datetime.utcnow()
        )
        ceza_embed.add_field(name="👤 Üye",   value=f"{silici} (`{silici.id}`)", inline=True)
        ceza_embed.add_field(name="🔢 Limit",  value=f"{GUARD_LIMIT} {tip} silme", inline=True)
        ceza_embed.add_field(
            name="📋 Alınan Roller",
            value=", ".join(r.mention for r in kaldirilacak) if kaldirilacak else "Yok",
            inline=False
        )
        await guard_logs_gonder(guild, ceza_embed)


# ════════════════════════════════════════════════════════════
# GUARD — Discord olayları
# ════════════════════════════════════════════════════════════

@bot.event
async def on_guild_channel_delete(channel):
    guild = channel.guild
    await asyncio.sleep(1)
    silici = None
    try:
        async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.channel_delete):
            if (datetime.utcnow() - entry.created_at.replace(tzinfo=None)).total_seconds() < 10:
                silici = entry.user
                break
    except Exception:
        pass
    await _guard_isle(guild, silici, "kanal", f"#{channel.name}", channel.id)


@bot.event
async def on_guild_role_delete(role):
    guild = role.guild
    await asyncio.sleep(1)
    silici = None
    try:
        async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.role_delete):
            if (datetime.utcnow() - entry.created_at.replace(tzinfo=None)).total_seconds() < 10:
                silici = entry.user
                break
    except Exception:
        pass
    await _guard_isle(guild, silici, "rol", f"@{role.name}", role.id)


# ════════════════════════════════════════════════════════════
# MODAL — Test formu
# ════════════════════════════════════════════════════════════

class TestFormuModal(discord.ui.Modal, title="📋 Test Başvurusu"):
    kullanici_adi = discord.ui.TextInput(
        label="Kullanıcı Adı",
        placeholder="Minecraft kullanıcı adını yaz...",
        required=True, max_length=50
    )
    server = discord.ui.TextInput(
        label="Server",
        placeholder="Sunucu adını yaz...",
        required=True, max_length=100
    )

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        cooldown_guncelle(interaction.user.id)

        kategori = discord.utils.get(guild.categories, name=TICKET_KATEGORI_ISMI)
        if kategori is None:
            kategori = await guild.create_category(TICKET_KATEGORI_ISMI)

        tester_rol = discord.utils.get(guild.roles, name=TESTER_ROL_ISMI)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            interaction.user:   discord.PermissionOverwrite(read_messages=True, send_messages=True),
        }
        if tester_rol:
            overwrites[tester_rol] = discord.PermissionOverwrite(
                read_messages=True, send_messages=True, manage_channels=True
            )

        kanal_ismi   = f"ticket-{interaction.user.name}".lower().replace(" ", "-")
        ticket_kanal = await guild.create_text_channel(kanal_ismi, category=kategori, overwrites=overwrites)

        tester_mention = tester_rol.mention if tester_rol else "@Tester"
        embed = discord.Embed(title="🎯 Yeni Test Başvurusu", color=0xF5A623, timestamp=datetime.utcnow())
        embed.set_author(name=interaction.user.display_name, icon_url=interaction.user.display_avatar.url)
        embed.add_field(name="👤 Discord",       value=interaction.user.mention, inline=True)
        embed.add_field(name="🎮 Kullanıcı Adı", value=self.kullanici_adi.value, inline=True)
        embed.add_field(name="🖥️ Server",         value=self.server.value,        inline=False)
        embed.set_footer(text=f"Ticket: {ticket_kanal.name}")

        await ticket_kanal.send(
            content=f"{tester_mention} | {interaction.user.mention}",
            embed=embed, view=TicketKapatView()
        )
        await interaction.response.send_message(
            f"✅ Ticket oluşturuldu: {ticket_kanal.mention}", ephemeral=True
        )


# ════════════════════════════════════════════════════════════
# VIEW — Ticket Kapat
# ════════════════════════════════════════════════════════════

class TicketKapatView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Ticketi Kapat", style=discord.ButtonStyle.danger,
                       emoji="🔒", custom_id="ticket_kapat")
    async def ticket_kapat(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("🔒 Ticket kapatılıyor...", ephemeral=True)
        await asyncio.sleep(2)
        await interaction.channel.delete(reason=f"Ticket kapatıldı - {interaction.user}")


# ════════════════════════════════════════════════════════════
# VIEW — Panel butonları
# ════════════════════════════════════════════════════════════

class PanelView(discord.ui.View):
    def __init__(self, ozel_emoji):
        super().__init__(timeout=None)
        self.add_item(TestOlButton(ozel_emoji if ozel_emoji else "⚔️"))
        self.add_item(CooldownKontrolButton())


class TestOlButton(discord.ui.Button):
    def __init__(self, emoji):
        super().__init__(
            label="Test Ol", style=discord.ButtonStyle.success,
            emoji=emoji, custom_id="test_ol"
        )

    async def callback(self, interaction: discord.Interaction):
        hilelist_rol = discord.utils.get(interaction.guild.roles, name=HILELIST_ROL_ISMI)
        if hilelist_rol and hilelist_rol in interaction.user.roles:
            await interaction.response.send_message(
                "🚫 **Hilelist'tesin!** Test başvurusu yapamazsın.", ephemeral=True
            )
            return

        bitti, kalan = kullanici_cooldown_kontrol(interaction.user.id)
        if not bitti:
            await interaction.response.send_message(
                f"⏳ **Cooldown süren dolmadı!**\n"
                f"Kalan süren: **{sure_formatla(kalan)}**\n"
                f"Süreni kontrol etmek için **Cooldown Kontrol** tuşuna basabilirsin.",
                ephemeral=True
            )
            return
        await interaction.response.send_modal(TestFormuModal())


class CooldownKontrolButton(discord.ui.Button):
    def __init__(self):
        super().__init__(
            label="Cooldown Kontrol", style=discord.ButtonStyle.secondary,
            emoji="⏳", custom_id="cooldown_kontrol"
        )

    async def callback(self, interaction: discord.Interaction):
        bitti, kalan = kullanici_cooldown_kontrol(interaction.user.id)
        if bitti:
            await interaction.response.send_message(
                "✅ **Cooldown süren dolmuş!** Test olmak için Test Ol butonuna basabilirsin.",
                ephemeral=True
            )
        else:
            await interaction.response.send_message(
                f"⏳ **Cooldown süren henüz dolmadı.**\nKalan süre: **{sure_formatla(kalan)}**",
                ephemeral=True
            )


# ════════════════════════════════════════════════════════════
# SLASH KOMUTLARI
# ════════════════════════════════════════════════════════════

# ── /panel ──────────────────────────────────────────────────

@tree.command(name="panel", description="1.9+ Nethpot Tierlist test panelini gönderir.")
@app_commands.default_permissions(administrator=True)
async def panel(interaction: discord.Interaction):
    yonetici_rol = discord.utils.get(interaction.guild.roles, name=YONETICI_ROL_ISMI)
    if yonetici_rol and yonetici_rol not in interaction.user.roles:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Bu komutu kullanmak için **Yönetici** rolüne sahip olman gerekiyor.", ephemeral=True
            )
            return

    ozel_emoji = bot.get_emoji(OZEL_EMOJI_ID)
    embed = discord.Embed(
        title="1.9+ Nethpot Tierlist 👑",
        description=(
            "Test olmak için **Test Ol** butonuna tıkla!\n\n"
            f"⏰ **Cooldown süresi {COOLDOWN_GUN} gündür**"
        ),
        color=0xF5A623
    )
    embed.set_footer(text="Minecraft PvP Tier List Sistemi")
    await interaction.response.send_message(embed=embed, view=PanelView(ozel_emoji))


# ── /cooldown-sıfırla ───────────────────────────────────────

@tree.command(name="cooldown-sıfırla", description="Seçilen üyenin cooldown süresini sıfırlar.")
@app_commands.describe(uye="Cooldown'u sıfırlanacak üye")
async def cooldown_sifirla(interaction: discord.Interaction, uye: discord.Member):
    yonetici_rol = discord.utils.get(interaction.guild.roles, name=YONETICI_ROL_ISMI)
    if yonetici_rol and yonetici_rol not in interaction.user.roles:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Bu komutu kullanmak için **Yönetici** rolüne sahip olman gerekiyor.", ephemeral=True
            )
            return

    data = cooldown_yukle()
    key  = str(uye.id)
    if key not in data:
        await interaction.response.send_message(
            f"ℹ️ {uye.mention} üyesinin zaten aktif bir cooldown'u yok.", ephemeral=True
        )
        return

    del data[key]
    cooldown_kaydet(data)

    embed = discord.Embed(
        title="✅ Cooldown Sıfırlandı",
        description=f"{uye.mention} üyesinin cooldown süresi **{interaction.user.mention}** tarafından sıfırlandı.",
        color=0x2ECC71, timestamp=datetime.utcnow()
    )
    embed.set_thumbnail(url=uye.display_avatar.url)
    embed.set_footer(text=f"Tierlist Yönetim | {interaction.guild.name}")
    await interaction.response.send_message(embed=embed)


# ── /hilelist ───────────────────────────────────────────────

@tree.command(name="hilelist", description="Oyuncuyu hilelist'e ekler.")
@app_commands.describe(oyuncu="Hilelist'e eklenecek üye", sebep="Hilelist sebebi", sure="Hilelist süresi")
async def hilelist(interaction: discord.Interaction, oyuncu: discord.Member, sebep: str, sure: str):
    aac_rol = discord.utils.get(interaction.guild.roles, name=AAC_ROL_ISMI)
    if aac_rol is None or aac_rol not in interaction.user.roles:
        await interaction.response.send_message(
            "❌ Bu komutu kullanmak için **AAC** rolüne sahip olman gerekiyor.", ephemeral=True
        )
        return

    hilelist_rol = discord.utils.get(interaction.guild.roles, name=HILELIST_ROL_ISMI)
    rol_mesaj = ""
    if hilelist_rol:
        try:
            await oyuncu.add_roles(hilelist_rol, reason=f"Hilelist - {sebep}")
            rol_mesaj = f"✅ **Hilelist** rolü {oyuncu.mention} üyesine verildi."
        except discord.Forbidden:
            rol_mesaj = "⚠️ Hilelist rolü verilemedi (yetki hatası)."
        except Exception as e:
            rol_mesaj = f"⚠️ Rol verilirken hata: {e}"
    else:
        rol_mesaj = f"⚠️ `{HILELIST_ROL_ISMI}` isimli rol bulunamadı."

    embed = discord.Embed(title="🚫 Hilelist", color=0xFF0000, timestamp=datetime.utcnow())
    embed.add_field(name="👤 Oyuncu",  value=oyuncu.mention,          inline=True)
    embed.add_field(name="🔨 Yetkili", value=interaction.user.mention, inline=True)
    embed.add_field(name="📋 Sebep",   value=sebep,                    inline=False)
    embed.add_field(name="⏰ Süre",    value=sure,                     inline=True)
    embed.set_thumbnail(url=oyuncu.display_avatar.url)
    embed.set_footer(text=f"Hilelist | {interaction.guild.name}")

    await interaction.response.send_message(embed=embed)
    await interaction.followup.send(rol_mesaj, ephemeral=True)


# ── /sonuç ──────────────────────────────────────────────────

@tree.command(name="sonuç", description="Test sonucunu bildirir ve tier günceller.")
@app_commands.describe(
    oyuncu="Test olan üye", kullanici_adi="Oyunun içi kullanıcı adı",
    eski_tier="Eski tier rolü", yeni_tier="Yeni tier rolü",
    sonuc="Sonuç (örn: 3-2)", kazanan="Kazanan üye"
)
async def sonuc_komutu(
    interaction: discord.Interaction,
    oyuncu: discord.Member, kullanici_adi: str,
    eski_tier: discord.Role, yeni_tier: discord.Role,
    sonuc: str, kazanan: discord.Member
):
    tester_rol = discord.utils.get(interaction.guild.roles, name=TESTER_ROL_ISMI)
    if tester_rol is None or tester_rol not in interaction.user.roles:
        await interaction.response.send_message(
            "❌ Bu komutu kullanmak için **Tester** rolüne sahip olman gerekiyor.", ephemeral=True
        )
        return

    embed = discord.Embed(
        title=f"🏆 {kullanici_adi} Test Sonuçları", color=0xF5A623, timestamp=datetime.utcnow()
    )
    embed.add_field(name="Discord",       value=oyuncu.mention,          inline=True)
    embed.add_field(name="Tester",        value=interaction.user.mention, inline=True)
    embed.add_field(name="Oyun içi isim", value=kullanici_adi,           inline=False)
    embed.add_field(name="Yeni Tier",     value=yeni_tier.mention,       inline=True)
    embed.add_field(name="Eski Tier",     value=eski_tier.mention,       inline=True)
    embed.add_field(name="Sonuçlar",      value=sonuc if sonuc else "–", inline=False)
    embed.add_field(name="Kazanan",       value=kazanan.mention,         inline=False)
    embed.set_footer(text=f"Test Sistemi | {interaction.guild.name}")

    try:
        await oyuncu.remove_roles(eski_tier, reason="Tier güncellendi")
        await oyuncu.add_roles(yeni_tier, reason="Tier güncellendi")
        tier_mesaj = f"✅ {oyuncu.mention} üyesinin tieri **{eski_tier.name}** → **{yeni_tier.name}** olarak güncellendi."
    except discord.Forbidden:
        tier_mesaj = "⚠️ Rol değiştirilemedi (yetki hatası). Lütfen bot rolünü kontrol edin."
    except Exception as e:
        tier_mesaj = f"⚠️ Rol güncellenirken hata: {e}"

    await interaction.response.send_message(embed=embed)
    await interaction.followup.send(tier_mesaj, ephemeral=True)


# ── /logs ───────────────────────────────────────────────────

@tree.command(name="logs", description="Guard log kanalını ayarlar.")
@app_commands.describe(kanal="Log mesajlarının gönderileceği kanal")
async def logs_komutu(interaction: discord.Interaction, kanal: discord.TextChannel):
    yonetici_rol = discord.utils.get(interaction.guild.roles, name=YONETICI_ROL_ISMI)
    if yonetici_rol and yonetici_rol not in interaction.user.roles:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Bu komutu kullanmak için **Yönetici** rolüne sahip olman gerekiyor.", ephemeral=True
            )
            return

    data = guard_yukle()
    data.setdefault("logs_kanal", {})[str(interaction.guild.id)] = str(kanal.id)
    guard_kaydet(data)

    embed = discord.Embed(
        title="✅ Log Kanalı Ayarlandı",
        description=(
            f"Guard logları artık {kanal.mention} kanalına gönderilecek.\n\n"
            f"📋 **Neler loglanır:**\n"
            f"• Her kanal silme işlemi\n"
            f"• Her rol silme işlemi\n"
            f"• {GUARD_LIMIT} silme limitini aşan üyelere verilen cezalar"
        ),
        color=0x2ECC71, timestamp=datetime.utcnow()
    )
    embed.set_footer(text=f"Guard Sistemi | {interaction.guild.name}")
    await interaction.response.send_message(embed=embed)


# ── /izin grubu ─────────────────────────────────────────────

izin_group = app_commands.Group(name="izin", description="Guard izin yönetimi")


@izin_group.command(name="ver", description="Üyeye sınırsız kanal/rol silme izni verir.")
@app_commands.describe(uye="İzin verilecek üye")
async def izin_ver(interaction: discord.Interaction, uye: discord.Member):
    yonetici_rol = discord.utils.get(interaction.guild.roles, name=YONETICI_ROL_ISMI)
    if yonetici_rol and yonetici_rol not in interaction.user.roles:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Bu komutu kullanmak için **Yönetici** rolüne sahip olman gerekiyor.", ephemeral=True
            )
            return

    data     = guard_yukle()
    izinliler = data.setdefault("izinliler", {}).setdefault(str(interaction.guild.id), [])
    if str(uye.id) in izinliler:
        await interaction.response.send_message(f"ℹ️ {uye.mention} zaten izin listesinde.", ephemeral=True)
        return
    izinliler.append(str(uye.id))
    guard_kaydet(data)

    embed = discord.Embed(
        title="✅ Guard İzni Verildi",
        description=f"{uye.mention} artık kanal ve rol silme limitinden **muaf**.\nİşlemleri loglanmaya devam eder ancak ceza almaz.",
        color=0x2ECC71, timestamp=datetime.utcnow()
    )
    embed.set_thumbnail(url=uye.display_avatar.url)
    embed.set_footer(text=f"Guard Sistemi | {interaction.guild.name}")
    await interaction.response.send_message(embed=embed)


@izin_group.command(name="sil", description="Üyenin guard iznini kaldırır.")
@app_commands.describe(uye="İzni kaldırılacak üye")
async def izin_sil(interaction: discord.Interaction, uye: discord.Member):
    yonetici_rol = discord.utils.get(interaction.guild.roles, name=YONETICI_ROL_ISMI)
    if yonetici_rol and yonetici_rol not in interaction.user.roles:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Bu komutu kullanmak için **Yönetici** rolüne sahip olman gerekiyor.", ephemeral=True
            )
            return

    data      = guard_yukle()
    izinliler = data.get("izinliler", {}).get(str(interaction.guild.id), [])
    if str(uye.id) not in izinliler:
        await interaction.response.send_message(f"ℹ️ {uye.mention} zaten izin listesinde değil.", ephemeral=True)
        return
    izinliler.remove(str(uye.id))
    guard_kaydet(data)

    embed = discord.Embed(
        title="🗑️ Guard İzni Kaldırıldı",
        description=f"{uye.mention} artık guard limitine **tabi**. {GUARD_LIMIT} silme işleminde ceza alacak.",
        color=0xE74C3C, timestamp=datetime.utcnow()
    )
    embed.set_thumbnail(url=uye.display_avatar.url)
    embed.set_footer(text=f"Guard Sistemi | {interaction.guild.name}")
    await interaction.response.send_message(embed=embed)


@izin_group.command(name="list", description="İzin verilen üyelerin listesini gösterir.")
async def izin_list(interaction: discord.Interaction):
    yonetici_rol = discord.utils.get(interaction.guild.roles, name=YONETICI_ROL_ISMI)
    if yonetici_rol and yonetici_rol not in interaction.user.roles:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "❌ Bu komutu kullanmak için **Yönetici** rolüne sahip olman gerekiyor.", ephemeral=True
            )
            return

    data      = guard_yukle()
    izinliler = data.get("izinliler", {}).get(str(interaction.guild.id), [])

    embed = discord.Embed(title="🛡️ Guard İzin Listesi", color=0x3498DB, timestamp=datetime.utcnow())
    if not izinliler:
        embed.description = "İzin listesi şu an boş."
    else:
        satirlar = []
        for i, uid in enumerate(izinliler, 1):
            uye = interaction.guild.get_member(int(uid))
            satirlar.append(
                f"`{i}.` {uye.mention} — {uye}" if uye else f"`{i}.` Bilinmeyen üye (`{uid}`)"
            )
        embed.description = "\n".join(satirlar)
        embed.set_footer(text=f"Toplam {len(izinliler)} izinli üye | Guard limiti: {GUARD_LIMIT}")

    await interaction.response.send_message(embed=embed)


tree.add_command(izin_group)


# ════════════════════════════════════════════════════════════
# BOT HAZIR
# ════════════════════════════════════════════════════════════

@bot.event
async def on_ready():
    ozel_emoji = bot.get_emoji(OZEL_EMOJI_ID)
    bot.add_view(PanelView(ozel_emoji))
    bot.add_view(TicketKapatView())

    try:
        synced = await tree.sync()
        print(f"✅ {len(synced)} slash komutu senkronize edildi.")
    except Exception as e:
        print(f"❌ Komut senkronizasyon hatası: {e}")

    print(f"✅ Bot hazır: {bot.user} ({bot.user.id})")


if __name__ == "__main__":
    keep_alive()
    bot.run(BOT_TOKEN)
