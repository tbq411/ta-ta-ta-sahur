# -*- coding: utf-8 -*-
import asyncio
import html
import logging
import re
import time
from typing import Dict, List

from openai import AsyncOpenAI

from telegram import Update
from telegram.constants import ChatAction, ChatType
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

# ===== CẤU HÌNH CỨNG =====
OWNER_ID = YOUR ID          # Chỉ chủ nhân mới dùng được
GROQ_API_KEY = "YOUR API KEY"
MISTRAL_API_KEY = "YOUR API KEY"
TELEGRAM_BOT_TOKEN = "YOUR BOT TOKEN"

GROQ_MODEL = "llama-3.3-70b-versatile"
MISTRAL_MODEL = "mistral-medium-latest"
MAX_HISTORY = 10
MAX_PROMPT_LENGTH = 4000
API_TIMEOUT = 30.0
MAX_CONCURRENT_API = 5
COOLDOWN_SECONDS = 5

logging.basicConfig(level=logging.INFO, format="%(asctime)s:%(levelname)s:%(name)s: %(message)s")
logger = logging.getLogger("SYBAU_BOT")

groq_client = AsyncOpenAI(api_key=GROQ_API_KEY, base_url="https://api.groq.com/openai/v1")
mistral_client = AsyncOpenAI(api_key=MISTRAL_API_KEY, base_url="https://api.mistral.ai/v1")

conversations: Dict[int, List[Dict[str, str]]] = {}
user_ai_settings: Dict[int, str] = {}
locks: Dict[int, asyncio.Lock] = {}
api_semaphore = asyncio.Semaphore(MAX_CONCURRENT_API)
cooldowns: Dict[int, float] = {}

def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID

def get_lock(user_id: int) -> asyncio.Lock:
    if user_id not in locks:
        locks[user_id] = asyncio.Lock()
    return locks[user_id]

def check_cooldown(user_id: int) -> int:
    now = time.time()
    last = cooldowns.get(user_id, 0)
    elapsed = now - last
    if elapsed < COOLDOWN_SECONDS:
        return int(COOLDOWN_SECONDS - elapsed)
    cooldowns[user_id] = now
    return 0

async def send_long(original_message, text: str, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gửi tin nhắn dài, tự động tách chunk."""
    chunks = [text[i : i + 4000] for i in range(0, len(text), 4000)]
    for i, chunk in enumerate(chunks):
        if i == 0:
            await original_message.reply_text(chunk, parse_mode="HTML")
        else:
            await context.bot.send_message(
                chat_id=original_message.chat.id,
                text=chunk,
                parse_mode="HTML"
            )

async def get_ai_response(prompt: str, user_id: int, ai_choice: str = "groq") -> str:
    lock = get_lock(user_id)
    async with lock:
        history = conversations.get(user_id, [])[-MAX_HISTORY * 2 :]
        for attempt in range(2):
            try:
                system_msg = {
                    "role": "system",
                    "content": (
                        "Bạn là trợ lý AI thân thiện, lịch sự, chuyên nghiệp. "
                        "Trả lời bằng tiếng Việt có dấu, sử dụng Markdown hoặc HTML để định dạng. "
                        "Không bịa đặt, nếu không biết thì nói không biết."
                    ),
                }
                messages = [system_msg] + history + [{"role": "user", "content": prompt}]

                if ai_choice == "groq":
                    client = groq_client
                    model = GROQ_MODEL
                else:
                    client = mistral_client
                    model = MISTRAL_MODEL

                async with api_semaphore:
                    response = await asyncio.wait_for(
                        client.chat.completions.create(
                            model=model,
                            messages=messages,
                            temperature=0.7,
                            max_completion_tokens=1000,
                        ),
                        timeout=API_TIMEOUT,
                    )
                reply = response.choices[0].message.content or "Không có phản hồi."

                history.append({"role": "user", "content": prompt})
                history.append({"role": "assistant", "content": reply})
                conversations[user_id] = history[-MAX_HISTORY * 2 :]
                return reply

            except asyncio.TimeoutError:
                logger.warning(f"Attempt {attempt+1}: Timeout khi gọi {ai_choice}")
                if attempt == 0:
                    await asyncio.sleep(2)
                    continue
                else:
                    return "⏳ Quá thời gian chờ, vui lòng thử lại."
            except Exception as e:
                logger.exception(e)
                return f"⚠️ Lỗi: {e}"

        return "⚠️ AI đang gặp sự cố, vui lòng thử lại sau."

def get_ai_prefix(ai_choice: str) -> str:
    """Trả về tên hiển thị và icon cho AI."""
    if ai_choice == "groq":
        return "🤖 <b>Groq</b> (Llama 3.3 70B)"
    return "🌪️ <b>Mistral</b> (Medium)"

# ===== HANDLERS =====
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update.effective_user.id):
        await update.message.reply_text("🚫 <b>Quyền truy cập bị từ chối.</b>", parse_mode="HTML")
        return
    await update.message.reply_text(
        "👋 <b>Xin chào Chủ nhân!</b>\n"
        "Tôi là trợ lý AI của bạn. Gõ /help để xem các lệnh.",
        parse_mode="HTML"
    )

async def chat_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("🚫 <b>Bạn không có quyền sử dụng bot này.</b>", parse_mode="HTML")
        return

    remaining = check_cooldown(user_id)
    if remaining:
        await update.message.reply_text(f"⏳ Vui lòng chờ {remaining} giây trước khi chat tiếp.")
        return
    if not context.args:
        await update.message.reply_text("📝 Vui lòng nhập nội dung. Ví dụ: /chat Xin chào")
        return
    message = " ".join(context.args)
    if len(message) > MAX_PROMPT_LENGTH:
        await update.message.reply_text(f"⚠️ Tin nhắn quá dài (tối đa {MAX_PROMPT_LENGTH} ký tự).")
        return

    await update.message.chat.send_action(ChatAction.TYPING)
    ai_choice = user_ai_settings.get(user_id, "groq")
    reply = await get_ai_response(message, user_id, ai_choice)

    # Định dạng tin nhắn trả về
    prefix = get_ai_prefix(ai_choice)
    full_text = (
        f"👤 <b>Bạn:</b> {html.escape(message)}\n\n"
        f"{prefix}\n"
        f"{reply}"
    )
    await send_long(update.message, full_text, context)

async def setai_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("🚫 <b>Bạn không có quyền.</b>", parse_mode="HTML")
        return
    if not context.args:
        await update.message.reply_text("⚙️ Hãy chọn `groq` hoặc `mistral`.")
        return
    ai = context.args[0].lower().strip()
    if ai == "groq":
        user_ai_settings[user_id] = "groq"
        await update.message.reply_text("✅ Đã chuyển sang <b>Groq</b>.", parse_mode="HTML")
    elif ai in ("mistral", "mis"):
        user_ai_settings[user_id] = "mistral"
        await update.message.reply_text("✅ Đã chuyển sang <b>Mistral</b>.", parse_mode="HTML")
    else:
        await update.message.reply_text("❌ Chỉ hỗ trợ `groq` hoặc `mistral`.")

async def clear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("🚫 <b>Bạn không có quyền.</b>", parse_mode="HTML")
        return
    async with get_lock(user_id):
        conversations.pop(user_id, None)
    await update.message.reply_text("🧹 Đã xoá lịch sử chat của bạn.")

async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("🏓 Pong!")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update.effective_user.id):
        await update.message.reply_text("🚫 <b>Bạn không có quyền.</b>", parse_mode="HTML")
        return
    help_text = (
        "📋 <b>Danh sách lệnh</b>\n\n"
        "/chat &lt;nội dung&gt; – Trò chuyện với AI\n"
        "/setai &lt;groq|mistral&gt; – Chọn AI mặc định\n"
        "/clear – Xoá lịch sử chat\n"
        "/ping – Kiểm tra bot\n"
        "/help – Hiển thị trợ giúp\n"
        "/info – Thông tin bot\n\n"
        "💡 Bạn cũng có thể nhắn trực tiếp với tôi trong chat riêng, hoặc @bot trong nhóm."
    )
    await update.message.reply_text(help_text, parse_mode="HTML")

async def info_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("🚫 <b>Bạn không có quyền.</b>", parse_mode="HTML")
        return
    ai_choice = user_ai_settings.get(user_id, "groq")
    model = GROQ_MODEL if ai_choice == "groq" else MISTRAL_MODEL
    me = await context.bot.get_me()
    info_text = (
        f"🤖 <b>Thông tin Bot</b>\n"
        f"📌 Tên bot: {html.escape(me.first_name)}\n"
        f"🧠 AI hiện tại: {'Groq' if ai_choice == 'groq' else 'Mistral'}\n"
        f"📦 Model: {model}\n"
        f"💬 Lịch sử tối đa: {MAX_HISTORY} cặp hội thoại"
    )
    await update.message.reply_text(info_text, parse_mode="HTML")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.message.text is None:
        return

    user = update.effective_user
    if user.is_bot:
        return

    if not is_owner(user.id):
        return  # Im lặng với người lạ

    message_text = update.message.text
    chat_type = update.effective_chat.type

    me = await context.bot.get_me()
    bot_username = me.username or ""

    if chat_type in (ChatType.GROUP, ChatType.SUPERGROUP):
        mentioned = False
        if update.message.entities:
            for ent in update.message.entities:
                if ent.type == "mention":
                    mention_text = message_text[ent.offset : ent.offset + ent.length]
                    if mention_text.lower() == f"@{bot_username.lower()}":
                        mentioned = True
                        break
        if not mentioned:
            return
        content = re.sub(rf"@{re.escape(bot_username)}\b", "", message_text, flags=re.IGNORECASE).strip()
    else:
        content = message_text

    if not content:
        await update.message.reply_text(
            f"😅 {user.mention_html()} gọi tôi mà không nói gì à?",
            parse_mode="HTML"
        )
        return

    remaining = check_cooldown(user.id)
    if remaining:
        await update.message.reply_text(f"⏳ Vui lòng chờ {remaining} giây.")
        return

    await update.message.chat.send_action(ChatAction.TYPING)
    ai_choice = user_ai_settings.get(user.id, "groq")
    reply = await get_ai_response(content, user.id, ai_choice)

    prefix = get_ai_prefix(ai_choice)
    full_text = (
        f"👤 <b>Bạn:</b> {html.escape(content)}\n\n"
        f"{prefix}\n"
        f"{reply}"
    )
    await send_long(update.message, full_text, context)

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error(msg="Exception:", exc_info=context.error)
    if update and hasattr(update, "message") and update.message:
        await update.message.reply_text("⚠️ <b>Có lỗi xảy ra, vui lòng thử lại.</b>", parse_mode="HTML")

def main() -> None:
    if not all([GROQ_API_KEY, MISTRAL_API_KEY, TELEGRAM_BOT_TOKEN]):
        logger.error("Thiếu API key!")
        exit(1)

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("chat", chat_command))
    app.add_handler(CommandHandler("setai", setai_command))
    app.add_handler(CommandHandler("clear", clear_command))
    app.add_handler(CommandHandler("ping", ping_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("info", info_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_error_handler(error_handler)

    logger.info("Khởi động bot Telegram...")
    app.run_polling()

if __name__ == "__main__":
    main()
