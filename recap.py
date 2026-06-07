import os
import logging
import asyncio
import sqlite3
from datetime import datetime, timedelta
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters
from moviepy import VideoFileClip, AudioFileClip
from pydub import AudioSegment
import whisper
from deep_translator import GoogleTranslator
import edge_tts
from openai import OpenAI
import google.generativeai as genai
from google import genai as google_genai
import tempfile
import requests
import random
import string

# Load environment variables
load_dotenv()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8197583369:AAHhQuBMJopXeKUVIJETRxTKPsy3W_vffmc")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")

openai_client = OpenAI(api_key=OPENAI_API_KEY)

# Initialize Legacy Gemini SDK
if GOOGLE_API_KEY:
    genai.configure(api_key=GOOGLE_API_KEY)

# Initialize New Gemini SDK
gemini_client = None
if GOOGLE_API_KEY:
    gemini_client = google_genai.Client(api_key=GOOGLE_API_KEY)

BOT_OWNER_ID = 5939415253

# Enable logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Whisper model (load on demand)
WHISPER_MODEL = None

# Database Setup
DB_PATH = "bot_database.db"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS users
                 (user_id INTEGER PRIMARY KEY, username TEXT, credits INTEGER DEFAULT 0, last_checkin TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS payments
                 (payment_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount INTEGER, status TEXT DEFAULT 'pending', timestamp TEXT)''')
    conn.commit()
    conn.close()

def get_user(user_id, username=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT credits, last_checkin, username FROM users WHERE user_id = ?", (user_id,))
    user = c.fetchone()
    if not user:
        initial_credits = 5
        if user_id == BOT_OWNER_ID:
            initial_credits = 999999
        c.execute("INSERT INTO users (user_id, username, credits) VALUES (?, ?, ?)", (user_id, username, initial_credits))
        conn.commit()
        user = (initial_credits, None, username)
    elif username and user[2] != username:
        c.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        conn.commit()
    conn.close()
    return user

def update_credits(user_id, amount):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE users SET credits = credits + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()

def set_checkin(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    now = datetime.now().isoformat()
    c.execute("UPDATE users SET last_checkin = ? WHERE user_id = ?", (now, user_id))
    conn.commit()
    conn.close()

def add_payment(user_id, amount):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    now = datetime.now().isoformat()
    c.execute("INSERT INTO payments (user_id, amount, timestamp) VALUES (?, ?, ?)", (user_id, amount, now))
    payment_id = c.lastrowid
    conn.commit()
    conn.close()
    return payment_id

def update_payment_status(payment_id, status):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE payments SET status = ? WHERE payment_id = ?", (status, payment_id))
    c.execute("SELECT user_id, amount FROM payments WHERE payment_id = ?", (payment_id,))
    payment = c.fetchone()
    conn.commit()
    conn.close()
    return payment

init_db()

async def start(update: Update, context) -> None:
    user_id = update.effective_user.id
    username = update.effective_user.username or "Unknown"
    user_data = get_user(user_id, username)
    credits = user_data[0]
    
    status_text = "∞ Infinity" if user_id == BOT_OWNER_ID else str(credits)
    
    welcome_msg = (
        f"👤 Username: @{username}\n"
        f"🆔 User ID: {user_id}\n"
        f"💎 Creative Balance: {status_text}\n\n"
        f"Creative Infinity အတွက် အင်္ဂလိပ်စကားပြောပါဝင်သော MP4 Video ကို တိုက်ရိုက် ပေးပို့နိုင်ပါသည်။\n\n"
        f"လိုအပ်သော Menu ကို ရွေးချယ်ပါ။"
    )

    keyboard = [
        [
            InlineKeyboardButton("📖 အလိုအလျောက် Recap (5 Credit)", callback_data='auto_recap'),
            InlineKeyboardButton("📝 အလိုအလျောက် ဘာသာပြန် (5 Credit)", callback_data='auto_translate')
        ],
        [InlineKeyboardButton("📧 TempMail ဖန်တီးမည်။ (2 Credit)", callback_data='tempmail')],
        [InlineKeyboardButton("🖼️ ဓာတ်ပုံဖန်တီးမည်။ (Premium) - 3 Credit", callback_data='photo_create')],
        [InlineKeyboardButton("📝 အသံမှစာသားထုတ်မည်။ (Premium) - 1 Credit", callback_data='stt')],
        [InlineKeyboardButton("🌐 SRT ဘာသာပြန်မည် (Premium) - 1 Credit", callback_data='srt_translate')],
        [InlineKeyboardButton("🎙️ စာသားမှအသံ - 1 Credit", callback_data='tts_menu')],
        [InlineKeyboardButton("🎁 နေ့စဉ်လက်ဆောင် +3 Credit", callback_data='daily_checkin')],
        [InlineKeyboardButton("💳 Creative ဝယ်ယူမည်", callback_data='topup')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    if update.message:
        await update.message.reply_text(welcome_msg, reply_markup=reply_markup, parse_mode='HTML')
    elif update.callback_query:
        await update.callback_query.message.edit_text(welcome_msg, reply_markup=reply_markup, parse_mode='HTML')

async def button(update: Update, context) -> None:
    query = update.callback_query
    user_id = query.from_user.id
    await query.answer()

    if query.data == 'daily_checkin':
        credits, last_checkin, _ = get_user(user_id)
        can_checkin = True
        if last_checkin:
            last_time = datetime.fromisoformat(last_checkin)
            if datetime.now() - last_time < timedelta(hours=24):
                can_checkin = False
                remaining = timedelta(hours=24) - (datetime.now() - last_time)
                hours, remainder = divmod(remaining.seconds, 3600)
                minutes, _ = divmod(remainder, 60)
                await query.message.reply_text(f"❌ ၂၄ နာရီ မပြည့်သေးပါ။ ပြန်လည်ရယူရန် {hours} နာရီ {minutes} မိနစ် စောင့်ဆိုင်းပေးပါ။")
        
        if can_checkin:
            update_credits(user_id, 3)
            set_checkin(user_id)
            await query.message.reply_text("✅ နေ့စဉ်လက်ဆောင် 3 Credits ရရှိပါသည်။")
            await start(update, context)
    elif query.data == 'auto_translate':
        user_credits, _, _ = get_user(user_id)
        if user_id != BOT_OWNER_ID and user_credits < 5:
            await query.answer("❌ Creative မလုံလောက်ပါ။ အလိုအလျောက် ဘာသာပြန်ရန် 5 Credits လိုအပ်ပါသည်။", show_alert=True)
            return
            
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📹 Video ပို့မည်", callback_data='at_send_video')],
            [InlineKeyboardButton("🔙 Back", callback_data='back_to_start')]
        ])
        await query.message.edit_text(
            "🎬 Video ဘာသာပြန်\n\n"
            "ဘာသာပြန်လိုသော Video ကို ပို့ပါ။\n\n"
            "Bot မှ Video ထဲရှိ အသံကို စာသားအဖြစ် ထုတ်ယူပြီး အလိုအလျောက် ဘာသာပြန်ပေးပါမည်။",
            reply_markup=keyboard
        )
    elif query.data == 'at_send_video':
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Back", callback_data='auto_translate')]
        ])
        await query.message.edit_text(
            "📹 Video ပို့မည်\n\n"
            "ဘာသာပြန်လိုသော Video ကို ယခုပို့ပါ။",
            reply_markup=keyboard
        )
        context.user_data['state'] = 'waiting_for_translate_video'
    elif query.data == 'tempmail':
        user_credits, _, _ = get_user(user_id)
        if user_id != BOT_OWNER_ID and user_credits < 2:
            await query.answer("❌ Creative မလုံလောက်ပါ။ TempMail အသုံးပြုရန် 2 Credits လိုအပ်ပါသည်။", show_alert=True)
            return
            
        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton("📨 Email ဖန်တီးမည်")],
                [KeyboardButton("🔙 Back")]
            ],
            resize_keyboard=True
        )
        await query.message.reply_text(
            "📧 Temp Mail ဖန်တီးမည်\n\n"
            "ယာယီ Email လိပ်စာတစ်ခု ဖန်တီးရန် "
            "အောက်ပါ Button ကို နှိပ်ပါ။\n\n"
            "💰 ဝန်ဆောင်ခ: 2 Credits",
            reply_markup=keyboard
        )
    elif query.data == 'photo_create':
        keyboard = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton("✍️ Prompt ရေးပါ")],
                [KeyboardButton("🔙 Back")]
            ],
            resize_keyboard=True
        )
        await query.message.reply_text(
            "🖼️ ဓာတ်ပုံဖန်တီးမည်\n\n"
            "Prompt ပို့ရန် နည်းလမ်းကို ရွေးချယ်ပါ။\n\n"
            "✍️ Prompt ရေးပါ\n"
            "AI ဖြင့် ဖန်တီးလိုသော ပုံအကြောင်းကို ရေးပို့ပါ။",
            reply_markup=keyboard
        )
    elif query.data == 'topup':
        package_msg = (
            "Creative Infinity Packages\n\n"
            "💎 50 Creative = 5,000 Ks\n"
            "💎 100 Creative = 10,000 Ks\n"
            "💎 500 Creative = 50,000 Ks\n"
            "💎 1000 Creative = 100,000 Ks\n\n"
            "ဝယ်ယူလိုသော Package ကို ရွေးချယ်ပါ။"
        )
        keyboard = [
            [InlineKeyboardButton("💎 50 Creative", callback_data='buy_50')],
            [InlineKeyboardButton("💎 100 Creative", callback_data='buy_100')],
            [InlineKeyboardButton("💎 500 Creative", callback_data='buy_500')],
            [InlineKeyboardButton("💎 1000 Creative", callback_data='buy_1000')],
            [InlineKeyboardButton("🔙 Back", callback_data='back_to_start')]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.message.edit_text(package_msg, reply_markup=reply_markup)
    elif query.data.startswith('buy_'):
        amount = int(query.data.split('_')[1])
        context.user_data['pending_package'] = amount
        await query.message.edit_text(
            f"✅ {amount} Creative Package ကို ရွေးချယ်ထားပါသည်။\n\n"
            "📩 ငွေလွှဲပြီး Screenshot ပို့ပေးပါ။",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data='topup')]])
        )
    elif query.data == 'tts_menu':
        await show_tts_input_menu(update, context)
    elif query.data == 'tts_select_input_file':
        context.user_data['tts_input_method'] = 'file'
        await show_tts_voice_selection_menu(update, context)
    elif query.data == 'tts_select_input_direct':
        context.user_data['tts_input_method'] = 'direct'
        await show_tts_voice_selection_menu(update, context)
    elif query.data.startswith('select_voice_'):
        voice_id = query.data.replace('select_voice_', '')
        context.user_data['tts_selected_voice'] = voice_id
        if voice_id in ['my-MM-ThihaNeural', 'my-MM-NilarNeural']:
            await query.answer(f"Selected Free Voice: {voice_id}")
            await show_tts_speed_selection_menu(update, context)
            context.user_data['tts_state'] = 'waiting_for_speed'
        else:
            user_credits, _, _ = get_user(user_id)
            if user_credits >= 1:
                await query.answer(f"Selected Premium Voice: {voice_id}. 1 Credit will be deducted.")
                await show_tts_speed_selection_menu(update, context)
                context.user_data['tts_state'] = 'waiting_for_speed'
            else:
                await query.answer("❌ Creative မလုံလောက်ပါ။ Premium Voice အသုံးပြုရန် Premium ဝယ်ယူပါ။", show_alert=True)
                await query.message.edit_text(
                    "❌ Creative မလုံလောက်ပါ။\n\nPremium Voice အသုံးပြုရန် Premium ဝယ်ယူပါ။",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("💳 Premium ဝယ်ယူမည်။", callback_data='topup')],
                        [InlineKeyboardButton("🔙 နောက်သို့", callback_data='tts_select_voice')]
                    ])
                )
    elif query.data == 'tts_select_input_method':
        await show_tts_input_menu(update, context)
    elif query.data == 'tts_select_voice':
        await show_tts_voice_selection_menu(update, context)
    elif query.data.startswith('select_speed_'):
        speed_str = query.data.replace('select_speed_', '')
        speed_map = {'slow': 0.75, 'normal': 1.0, 'fast': 1.25}
        context.user_data['tts_selected_speed'] = speed_map.get(speed_str, 1.0)
        await query.answer(f"Selected Speed: {speed_str}")
        await query.message.edit_text(
            f"🎙 Voice: {context.user_data.get('tts_selected_voice', 'Nilar')}\n" +
            f"⚡ Speed: {speed_str}\n\n" +
            ("📄 စာသားပါဝင်သော .txt File ကို ပို့ပေးပါ။" if context.user_data['tts_input_method'] == 'file' else "📝 အသံပြောင်းလိုသော စာသားကို ပို့ပေးပါ။"),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 နောက်သို့", callback_data='tts_select_speed')]])
        )
        context.user_data['tts_state'] = 'waiting_for_input'
    elif query.data == 'tts_select_speed':
        await show_tts_speed_selection_menu(update, context)
    elif query.data == 'back_to_start':
        await start(update, context)
    elif query.data.startswith('approve_'):
        if user_id != BOT_OWNER_ID:
            await query.answer("Only Admin can perform this action.", show_alert=True)
            return
        payment_id = int(query.data.split('_')[1])
        user_id_pay, amount = update_payment_status(payment_id, 'approved')
        update_credits(user_id_pay, amount)
        user_data = get_user(user_id_pay)
        new_balance = user_data[0]
        await query.message.edit_caption(caption=f"✅ Approved: {amount} Creative Added to User {user_id_pay}")
        try:
            success_msg = (f"🎉 Payment Approved\n\n💎 Creative Successfully Added\n\nCurrent Balance:\n💎 {new_balance}\n\n━━━━━━━━━━━━━━━")
            await context.bot.send_message(user_id_pay, success_msg)
        except Exception as e:
            logger.error(f"Could not notify user: {e}")
    elif query.data.startswith('reject_'):
        if user_id != BOT_OWNER_ID:
            await query.answer("Only Admin can perform this action.", show_alert=True)
            return
        payment_id = int(query.data.split('_')[1])
        user_id_pay, amount = update_payment_status(payment_id, 'rejected')
        await query.message.edit_caption(caption=f"❌ Rejected: Payment {payment_id} for User {user_id_pay}")
        try:
            reject_msg = ("❌ Payment Rejected\n\nငွေလွှဲပြေစာကို ပြန်လည်စစ်ဆေးပြီး Screenshot အသစ် ပို့ပေးပါ။")
            await context.bot.send_message(user_id_pay, reject_msg)
        except Exception as e:
            logger.error(f"Could not notify user: {e}")
    else:
        await query.message.reply_text(f"'{query.data}' ဝန်ဆောင်မှုကို မကြာမီ ထည့်သွင်းပေးပါမည်။")

async def handle_video_translation(update: Update, context) -> None:
    global WHISPER_MODEL
    user_id = update.effective_user.id
    credits, _, _ = get_user(user_id)

    if user_id != BOT_OWNER_ID and credits < 5:
        await update.message.reply_text("❌ သင့်တွင် Credit မလုံလောက်ပါ။ အလိုအလျောက် ဘာသာပြန်ရန် 5 Credits လိုအပ်ပါသည်။")
        return

    if update.message.video and update.message.video.mime_type == 'video/mp4':
        status_msg = await update.message.reply_text(
            "🎬 Video ဘာသာပြန်\n\nVideo ကို လက်ခံရရှိပါပြီ။\n\n"
            "⏳ Video ကို စစ်ဆေးနေပါသည်...",
            reply_markup=ReplyKeyboardRemove()
        )
        
        try:
            if WHISPER_MODEL is None:
                await status_msg.edit_text(
                    "🎬 Video ဘာသာပြန်\n\nVideo ကို လက်ခံရရှိပါပြီ။\n\n"
                    "⏳ Loading AI Model..."
                )
                WHISPER_MODEL = whisper.load_model("base")
            
            video_file = await context.bot.get_file(update.message.video.file_id)

            with tempfile.TemporaryDirectory() as tmpdir:
                video_path = os.path.join(tmpdir, "input_video.mp4")
                audio_path = os.path.join(tmpdir, "extracted_audio.mp3")

                await video_file.download_to_drive(video_path)
                
                await status_msg.edit_text(
                    "🎬 Video ဘာသာပြန်\n\nVideo ကို လက်ခံရရှိပါပြီ။\n\n"
                    "✅ Video ကို စစ်ဆေးနေပါသည်...\n"
                    "⏳ အသံထုတ်ယူနေပါသည်..."
                )
                
                video_clip = VideoFileClip(video_path)
                video_clip.audio.write_audiofile(audio_path, logger=None)
                
                await status_msg.edit_text(
                    "🎬 Video ဘာသာပြန်\n\nVideo ကို လက်ခံရရှိပါပြီ။\n\n"
                    "✅ Video ကို စစ်ဆေးနေပါသည်...\n"
                    "✅ အသံထုတ်ယူနေပါသည်...\n"
                    "⏳ စာသားပြောင်းနေပါသည်..."
                )
                
                result = WHISPER_MODEL.transcribe(audio_path)
                english_text = result['text']
                
                await status_msg.edit_text(
                    "🎬 Video ဘာသာပြန်\n\nVideo ကို လက်ခံရရှိပါပြီ။\n\n"
                    "✅ Video ကို စစ်ဆေးနေပါသည်...\n"
                    "✅ အသံထုတ်ယူနေပါသည်...\n"
                    "✅ စာသားပြောင်းနေပါသည်...\n"
                    "⏳ ဘာသာပြန်နေပါသည်...\n\n"
                    "ကျေးဇူးပြု၍ စောင့်ဆိုင်းပေးပါ။"
                )
                
                translator = GoogleTranslator(source='auto', target='my')
                burmese_text = translator.translate(english_text)
                
                await status_msg.edit_text(
                    "✅ ဘာသာပြန်ပြီးပါပြီ\n\n"
                    "မူရင်းဘာသာ: Auto Detect\n"
                    "ဘာသာပြန်ထားသော စာသား:\n\n"
                    f"{burmese_text}\n\n"
                    "━━━━━━━━━━━━━━━",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data='auto_translate')]])
                )
                
                if user_id != BOT_OWNER_ID:
                    update_credits(user_id, -5)
                    
                video_clip.close()
                
        except Exception as e:
            logger.error(f"Error in video translation: {e}")
            await status_msg.edit_text(f"❌ ဘာသာပြန်ရာတွင် အမှားအယွင်း ရှိနေပါသည်။\nError: {str(e)}")
    else:
        await update.message.reply_text("❌ ကျေးဇူးပြု၍ MP4 Video ဖိုင်ကိုသာ ပေးပို့ပါ။")

async def handle_photo(update: Update, context) -> None:
    user_id = update.effective_user.id
    if 'pending_package' in context.user_data:
        amount = context.user_data.pop('pending_package')
        payment_id = add_payment(user_id, amount)
        await update.message.reply_text("📨 Payment proof received.")
        admin_msg = (f"🔔 New Payment Proof!\nUser: @{update.effective_user.username} ({user_id})\nPackage: {amount} Creative\nPayment ID: {payment_id}")
        keyboard = [[InlineKeyboardButton("✅ Credit ထည့်ပေးမည်", callback_data=f'approve_{payment_id}'),
                     InlineKeyboardButton("❌ Credit မထည့်ပေးပါ", callback_data=f'reject_{payment_id}')]]
        await context.bot.send_photo(chat_id=BOT_OWNER_ID, photo=update.message.photo[-1].file_id, caption=admin_msg, reply_markup=InlineKeyboardMarkup(keyboard))
        await update.message.reply_text("⏳ ငွေလွှဲပြေစာကို Admin ထံ ပို့ဆောင်ပြီးပါပြီ။ ခေတ္တစောင့်ဆိုင်းပေးပါ။")
    else:
        await update.message.reply_text("Please select a package first before sending payment proof.")

async def handle_message(update: Update, context) -> None:
    text = update.message.text
    user_id = update.effective_user.id
    
    if text == "🔙 Back":
        context.user_data.pop('state', None)
        context.user_data.pop('tts_state', None)
        await update.message.reply_text("Main Menu သို့ ပြန်သွားနေပါသည်...", reply_markup=ReplyKeyboardRemove())
        await start(update, context)
        return

    if text == "📧 TempMail ဖန်တီးမည်။":
        keyboard = ReplyKeyboardMarkup(keyboard=[[KeyboardButton("📨 Email ဖန်တီးမည်")], [KeyboardButton("🔙 Back")]], resize_keyboard=True)
        await update.message.reply_text("📧 Temp Mail ဖန်တီးမည်\n\nယာယီ Email လိပ်စာတစ်ခု ဖန်တီးရန် အောက်ပါ Button ကို နှိပ်ပါ။\n\n💰 ဝန်ဆောင်ခ: 2 Credits", reply_markup=keyboard)
    elif text == "📨 Email ဖန်တီးမည်":
        await handle_gen_email(update, context)
    elif text == "📥 Inbox":
        await handle_check_inbox(update, context)
    elif text == "🔄 Refresh":
        await handle_check_inbox(update, context, is_refresh=True)
    elif text == "🗑️ Delete":
        context.user_data.pop('temp_email', None)
        await update.message.reply_text("🗑️ Temp Mail ကို ဖျက်ပြီးပါပြီ။", reply_markup=ReplyKeyboardRemove())
        await start(update, context)
    elif text == "🖼️ ဓာတ်ပုံဖန်တီးမည်":
        keyboard = ReplyKeyboardMarkup(keyboard=[[KeyboardButton("✍️ Prompt ရေးပါ")], [KeyboardButton("🔙 Back")]], resize_keyboard=True)
        await update.message.reply_text("🖼️ ဓာတ်ပုံဖန်တီးမည်\n\nPrompt ပို့ရန် နည်းလမ်းကို ရွေးချယ်ပါ။\n\n✍️ Prompt ရေးပါ\nAI ဖြင့် ဖန်တီးလိုသော ပုံအကြောင်းကို ရေးပို့ပါ။", reply_markup=keyboard)
    elif text == "✍️ Prompt ရေးပါ":
        context.user_data['state'] = 'waiting_for_photo_prompt'
        keyboard = ReplyKeyboardMarkup(keyboard=[[KeyboardButton("🔙 Back")]], resize_keyboard=True)
        await update.message.reply_text("🖼️ ဓာတ်ပုံဖန်တီးမည်\n\nဖန်တီးလိုသော ပုံအကြောင်းကို ရေးပို့ပါ။\n\nဥပမာ:\nA cute white cat wearing sunglasses, cartoon style", reply_markup=keyboard)
    elif context.user_data.get('state') == 'waiting_for_photo_prompt':
        await handle_photo_prompt(update, context)
        context.user_data.pop('state', None)
    elif context.user_data.get("tts_state") == "waiting_for_input" and context.user_data.get("tts_input_method") == "direct":
        await process_tts_request(update, context, text)
        context.user_data.pop("tts_state", None)

async def handle_gen_email(update: Update, context) -> None:
    user_id = update.effective_user.id
    user_credits, _, _ = get_user(user_id)
    if user_id != BOT_OWNER_ID and user_credits < 2:
        await update.message.reply_text("❌ Creative မလုံလောက်ပါ။")
        return
    domains = ["1secmail.com", "1secmail.org", "1secmail.net"]
    domain = random.choice(domains)
    username = ''.join(random.choices(string.ascii_lowercase + string.digits, k=10))
    temp_email = f"{username}@{domain}"
    context.user_data['temp_email'] = temp_email
    if user_id != BOT_OWNER_ID:
        update_credits(user_id, -2)
    keyboard = ReplyKeyboardMarkup(keyboard=[[KeyboardButton("📥 Inbox"), KeyboardButton("🔄 Refresh")], [KeyboardButton("🗑️ Delete")], [KeyboardButton("🔙 Back")]], resize_keyboard=True)
    await update.message.reply_text(f"📧 Temp Mail\n\nသင့် ယာယီ Email လိပ်စာ:\n\n`{temp_email}`\n\n💰 2 Credits deducted.", parse_mode="Markdown", reply_markup=keyboard)

async def handle_check_inbox(update: Update, context, is_refresh=False) -> None:
    temp_email = context.user_data.get('temp_email')
    if not temp_email:
        await update.message.reply_text("❌ အရင်ဦးစွာ Email ဖန်တီးပါ။")
        return
    if is_refresh:
        msg = await update.message.reply_text("🔄 Inbox ကို Refresh လုပ်ပြီး စစ်ဆေးနေပါသည်...")
    try:
        username, domain = temp_email.split('@')
        url = f"https://www.1secmail.com/api/v1/?action=getMessages&login={username}&domain={domain}"
        response = requests.get(url).json()
        if not response:
            inbox_text = "📥 Inbox\n\nလက်ရှိ Email မရှိသေးပါ။"
            if is_refresh: await msg.edit_text(inbox_text)
            else: await update.message.reply_text(inbox_text)
        else:
            inbox_text = f"📥 Inbox ({len(response)} messages)\n\n"
            for m in response[:5]:
                inbox_text += f"📧 From: {m['from']}\n📝 Subject: {m['subject']}\n📅 Date: {m['date']}\nID: `{m['id']}`\n\n"
            inbox_text += "စာသားအပြည့်အစုံဖတ်ရန် ID ကို ပို့ပေးပါ။ (မကြာမီ ထည့်သွင်းပေးပါမည်)"
            if is_refresh: await msg.edit_text(inbox_text, parse_mode="Markdown")
            else: await update.message.reply_text(inbox_text, parse_mode="Markdown")
    except Exception as e:
        logger.error(f"Error checking inbox: {e}")
        error_msg = "❌ Inbox စစ်ဆေးရာတွင် အမှားအယွင်း ရှိနေပါသည်။"
        if is_refresh: await msg.edit_text(error_msg)
        else: await update.message.reply_text(error_msg)

async def handle_photo_prompt(update: Update, context) -> None:
    user_id = update.effective_user.id
    prompt = update.message.text
    user_data = get_user(user_id)
    credits = user_data[0]
    if user_id != BOT_OWNER_ID and credits < 3:
        await update.message.reply_text("❌ သင့်တွင် Credit မလုံလောက်ပါ။ ဓာတ်ပုံဖန်တီးရန် 3 Credits လိုအပ်ပါသည်။", reply_markup=ReplyKeyboardRemove())
        await start(update, context)
        return
    progress_msg = await update.message.reply_text("🖼️ ဓာတ်ပုံဖန်တီးနေပါသည်...\n\n░░░░░░░░░░ 0%", reply_markup=ReplyKeyboardRemove())
    try:
        steps = [(10, "█░░░░░░░░░"), (20, "██░░░░░░░░"), (30, "███░░░░░░░"), (40, "████░░░░░░"), (50, "█████░░░░░")]
        for percent, bar in steps:
            await asyncio.sleep(0.8)
            try: await progress_msg.edit_text(f"🖼️ ဓာတ်ပုံဖန်တီးနေပါသည်...\n\n{bar} {percent}%")
            except: pass
        if not gemini_client: raise Exception("Gemini Client not initialized.")
        response = gemini_client.models.generate_images(model='imagen-3', prompt=prompt, config={'number_of_images': 1})
        if not response.generated_images: raise Exception("No images generated.")
        image_path = f"temp_gemini_{user_id}.png"
        with open(image_path, "wb") as f: f.write(response.generated_images[0].image.image_bytes)
        steps_remaining = [(60, "██████░░░░"), (70, "███████░░░"), (80, "████████░░"), (90, "█████████░"), (99, "██████████")]
        for percent, bar in steps_remaining:
            await asyncio.sleep(0.5)
            try: await progress_msg.edit_text(f"🖼️ ဓာတ်ပုံဖန်တီးနေပါသည်...\n\n{bar} {percent}%")
            except: pass
        await progress_msg.edit_text("✅ ဓာတ်ပုံဖန်တီးပြီးပါပြီ!\n\n██████████ 100%")
        await update.message.reply_photo(photo=open(image_path, 'rb'), caption=f"✨ Prompt: {prompt}\n\n💎 3 Credits deducted.\n🖼️ Generated by Gemini AI (Imagen 3)", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Main Menu", callback_data='back_to_start')]]))
        await progress_msg.delete()
        if os.path.exists(image_path): os.remove(image_path)
        if user_id != BOT_OWNER_ID: update_credits(user_id, -3)
    except Exception as e:
        logger.error(f"Error generating image: {e}")
        try: await progress_msg.edit_text(f"❌ ဓာတ်ပုံဖန်တီးရာတွင် အမှားအယွင်း ရှိနေပါသည်။\nError: {str(e)}")
        except: await update.message.reply_text(f"❌ ဓာတ်ပုံဖန်တီးရာတွင် အမှားအယွင်း ရှိနေပါသည်။\nError: {str(e)}")
        await start(update, context)

async def handle_tts_document(update: Update, context) -> None:
    user_id = update.effective_user.id
    if context.user_data.get("tts_state") == "waiting_for_input" and context.user_data.get("tts_input_method") == "file":
        if update.message.document and update.message.document.mime_type == "text/plain":
            message = await update.message.reply_text("⏳ Text Processing...")
            file_id = update.message.document.file_id
            new_file = await context.bot.get_file(file_id)
            with tempfile.TemporaryDirectory() as tmpdir:
                file_path = os.path.join(tmpdir, "input.txt")
                await new_file.download_to_drive(file_path)
                with open(file_path, "r", encoding="utf-8") as f: text_to_convert = f.read()
            await process_tts_request(update, context, text_to_convert, message)
            context.user_data.pop("tts_state", None)
        else: await update.message.reply_text("❌ ကျေးဇူးပြု၍ .txt ဖိုင်ကိုသာ ပေးပို့ပါ။")

async def show_tts_voice_selection_menu(update: Update, context) -> None:
    text = "🎙 အသံကို ရွေးချယ်ပါ\n\n🆓 Free Voices:\n• Nilar (Burmese Female)\n• Thiha (Burmese Male)\n\n💎 Premium Voices (1 Credit):\n• Alloy, Echo, Fable, Onyx, Nova, Shimmer"
    keyboard = [[InlineKeyboardButton("🚺 Nilar (Free)", callback_data='select_voice_my-MM-NilarNeural')],
                [InlineKeyboardButton("🚹 Thiha (Free)", callback_data='select_voice_my-MM-ThihaNeural')],
                [InlineKeyboardButton("Alloy", callback_data='select_voice_alloy'), InlineKeyboardButton("Echo", callback_data='select_voice_echo')],
                [InlineKeyboardButton("Fable", callback_data='select_voice_fable'), InlineKeyboardButton("Onyx", callback_data='select_voice_onyx')],
                [InlineKeyboardButton("Nova", callback_data='select_voice_nova'), InlineKeyboardButton("Shimmer", callback_data='select_voice_shimmer')],
                [InlineKeyboardButton("🔙 နောက်သို့", callback_data='tts_menu')]]
    if update.callback_query: await update.callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else: await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))

async def show_tts_input_menu(update: Update, context) -> None:
    text = "🎙 စာသားမှအသံပြောင်းမည်\n\nအောက်ပါတို့မှ တစ်ခုကို ရွေးချယ်ပါ။\n\n💰 ဝန်ဆောင်ခ: 1 Credit (Premium Voice များအတွက်သာ)"
    keyboard = [[InlineKeyboardButton("📄 .txt File ပေးပို့မည်", callback_data='tts_select_input_file')],
                [InlineKeyboardButton("📝 စာသားတိုက်ရိုက်ရေးမည်", callback_data='tts_select_input_direct')],
                [InlineKeyboardButton("🔙 Main Menu", callback_data='back_to_start')]]
    if update.callback_query: await update.callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else: await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))

async def show_tts_speed_selection_menu(update: Update, context) -> None:
    current_speed = context.user_data.get("tts_selected_speed", 1.0)
    speed_text = "Normal" if current_speed == 1.0 else ("Slow" if current_speed == 0.75 else "Fast")
    text = f"⚡ Voice Speed ကို ရွေးချယ်ပါ\n\nရွေးချယ်ထားသော အမြန်နှုန်း: {speed_text}"
    keyboard = [[InlineKeyboardButton("🐢 Slow (0.75x)", callback_data='select_speed_slow')],
                [InlineKeyboardButton("⚖️ Normal (1.0x)", callback_data='select_speed_normal')],
                [InlineKeyboardButton("🚀 Fast (1.25x)", callback_data='select_speed_fast')],
                [InlineKeyboardButton("🔙 နောက်သို့", callback_data='tts_select_voice')]]
    if update.callback_query: await update.callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else: await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))

async def process_tts_request(update: Update, context, text_to_convert: str, message_to_edit = None) -> None:
    user_id = update.effective_user.id
    credits, _, _ = get_user(user_id)
    if user_id != BOT_OWNER_ID and credits < 1:
        await (message_to_edit or update.message).reply_text("❌ သင့်တွင် Credit မလုံလောက်ပါ။")
        return
    msg = message_to_edit or await update.message.reply_text("🎙 Generating Voice...")
    try:
        selected_voice = context.user_data.get("tts_selected_voice", "my-MM-NilarNeural")
        with tempfile.TemporaryDirectory() as tmpdir:
            audio_path = os.path.join(tmpdir, "output.mp3")
            if selected_voice in ["my-MM-ThihaNeural", "my-MM-NilarNeural"]:
                await edge_tts.Communicate(text_to_convert, selected_voice).save(audio_path)
            else:
                response = openai_client.audio.speech.create(model="tts-1", voice=selected_voice, input=text_to_convert)
                response.stream_to_file(audio_path)
                if user_id != BOT_OWNER_ID: update_credits(user_id, -1)
            await msg.edit_text("✅ Completed! Sending your audio...")
            await update.message.reply_audio(audio=open(audio_path, 'rb'), caption="🎧 MP3 Audio File")
    except Exception as e:
        logger.error(f"Error generating TTS: {e}")
        await msg.edit_text(f"❌ အသံဖိုင် ထုတ်လုပ်ရာတွင် အမှားအယွင်း ရှိနေပါသည်။\nError: {str(e)}")

async def handle_video_input(update: Update, context) -> None:
    if context.user_data.get('state') == 'waiting_for_translate_video':
        await handle_video_translation(update, context)
        context.user_data.pop('state', None)
    else:
        # Fallback to existing handle_video if needed or show error
        await update.message.reply_text("❌ ကျေးဇူးပြု၍ Menu မှ တစ်ဆင့် Video ပို့ပေးပါ။")

def main() -> None:
    from telegram.request import HTTPXRequest
    request = HTTPXRequest(connect_timeout=20, read_timeout=20)
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).request(request).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(button))
    application.add_handler(MessageHandler(filters.VIDEO & ~filters.COMMAND, handle_video_input))
    application.add_handler(MessageHandler(filters.PHOTO & ~filters.COMMAND, handle_photo))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(MessageHandler(filters.Document.MimeType('text/plain') & ~filters.COMMAND, handle_tts_document))
    print("Bot started...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
