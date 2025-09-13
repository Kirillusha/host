# 🌐 ПОЛНЫЙ КОД: TELEGRAM ХОСТИНГ БОТОВ С ЗАГРУЗКОЙ ФАЙЛОВ, ИЗОЛЯЦИЕЙ ДИРЕКТОРИЙ И /ping

import logging
import asyncio
import subprocess
import os
import uuid
import re
import shlex
import unicodedata
from pathlib import Path
from typing import Dict, Optional, Any
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup,
    KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.fsm.storage.memory import MemoryStorage
import sqlite3

# === CONFIG.PY ===
class Config:
    BOT_TOKEN = os.getenv("BOT_TOKEN", "")
    ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "123456789").split(",")]
    SECRET_KEY = os.getenv("SECRET_KEY", "your-secret-key-change-in-production")
    
    BASE_DIR = Path(__file__).parent
    BOTS_DIR = BASE_DIR / "bots"
    USERS_DIR = BASE_DIR / "user_files"
    DB_PATH = BASE_DIR / "bot_host.db"
    
    PRICING = {
        'basic': 100,
        'pro': 250,
        'enterprise': 500
    }
    
    @property
    def is_configured(self) -> bool:
        return bool(self.BOT_TOKEN and self.BOT_TOKEN != "your_telegram_bot_token_here")

config = Config()

# === DATABASE.PY ===
def get_db_connection():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_database():
    with get_db_connection() as conn:
        c = conn.cursor()
        
        c.execute('''CREATE TABLE IF NOT EXISTS users
                     (id INTEGER PRIMARY KEY, username TEXT UNIQUE, 
                      is_admin BOOLEAN DEFAULT FALSE, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)''')
        
        c.execute('''CREATE TABLE IF NOT EXISTS bots
                     (id INTEGER PRIMARY KEY, user_id INTEGER, bot_token TEXT, 
                      instance_id TEXT UNIQUE, status TEXT DEFAULT 'stopped',
                      created_at DATETIME DEFAULT CURRENT_TIMESTAMP)''')
        
        c.execute('''CREATE TABLE IF NOT EXISTS commands
                     (id INTEGER PRIMARY KEY, user_id INTEGER, command TEXT,
                      output TEXT, executed_at DATETIME DEFAULT CURRENT_TIMESTAMP)''')
        
        if not c.execute("SELECT COUNT(*) FROM users WHERE username = 'admin'").fetchone()[0]:
            c.execute("INSERT INTO users (username, is_admin) VALUES (?, ?)", ("admin", True))
        
        conn.commit()

def get_user(user_id: int) -> Optional[dict]:
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = c.fetchone()
        return dict(row) if row else None

def create_user(user_id: int, username: str):
    with get_db_connection() as conn:
        c = conn.cursor()
        try:
            c.execute("INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)", (user_id, username))
            conn.commit()
            return True
        except:
            return False

def create_bot(user_id: int, bot_token: str, instance_id: str):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("INSERT INTO bots (user_id, bot_token, instance_id, status) VALUES (?, ?, ?, ?)",
                 (user_id, bot_token, instance_id, "running"))
        conn.commit()
        return c.lastrowid

def get_user_bots(user_id: int):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM bots WHERE user_id = ?", (user_id,))
        return [dict(row) for row in c.fetchall()]

def update_bot_status(instance_id: str, status: str):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("UPDATE bots SET status = ? WHERE instance_id = ?", (status, instance_id))
        conn.commit()
        return c.rowcount > 0

def save_command(user_id: int, command: str, output: str):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("INSERT INTO commands (user_id, command, output) VALUES (?, ?, ?)",
                 (user_id, command, output))
        conn.commit()
        return c.lastrowid

def get_all_bots():
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM bots")
        return [dict(row) for row in c.fetchall()]

# === SECURITY UTILS ===
def secure_filename(filename: str) -> str:
    filename = unicodedata.normalize('NFKD', filename)
    filename = filename.encode('ascii', 'ignore').decode('ascii')
    filename = re.sub(r'[^\w\.\-]', '_', filename)
    return filename[:255]

def is_safe_command(command: str) -> bool:
    dangerous_patterns = [
        r'rm\s+-rf', r'shred', r'dd', r'>', r'>>', r'\|', r'\&',
        r'sudo', r'passwd', r'chmod', r'chown', r'/etc/passwd'
    ]
    return not any(re.search(pattern, command, re.IGNORECASE) for pattern in dangerous_patterns)

# === MAIN BOT ===
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

bot = Bot(token=config.BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# Create directories
config.BOTS_DIR.mkdir(exist_ok=True, parents=True)
config.USERS_DIR.mkdir(exist_ok=True, parents=True)

# States
class PurchaseStates(StatesGroup):
    waiting_for_bot_token = State()
    waiting_for_files = State()

class UserStates(StatesGroup):
    waiting_command = State()

class BotManagementStates(StatesGroup):
    selected_bot = State()

# Active processes
active_bots: Dict[str, subprocess.Popen] = {}

# Keyboards
def main_keyboard(is_admin: bool = False):
    buttons = [
        [KeyboardButton(text="🤖 Мои боты"), KeyboardButton(text="⚡ Командная строка")],
        [KeyboardButton(text="📁 Файловый менеджер"), KeyboardButton(text="🆘 Помощь")]
    ]
    if is_admin:
        buttons.append([KeyboardButton(text="👑 Режим админа"), KeyboardButton(text="👤 Режим пользователя")])
    else:
        buttons.extend([
            [KeyboardButton(text="🛒 Купить хостинг"), KeyboardButton(text="💳 Цены")]
        ])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def bot_management_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="▶️ Запустить"), KeyboardButton(text="⏹️ Остановить")],
            [KeyboardButton(text="📋 Логи"), KeyboardButton(text="🗑️ Удалить")],
            [KeyboardButton(text="🔙 Назад")]
        ],
        resize_keyboard=True
    )

def file_manager_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📤 Загрузить файлы бота")],
            [KeyboardButton(text="📥 Скачать мои файлы"), KeyboardButton(text="📋 Список файлов")],
            [KeyboardButton(text="🔙 Назад")]
        ],
        resize_keyboard=True
    )

# Helper functions
async def execute_command(command: str, user_id: int):
    if not is_safe_command(command):
        return "❌ Команда содержит опасные операции"
    
    try:
        cmd_parts = shlex.split(command)
        safe_env = os.environ.copy()
        safe_env["PATH"] = "/usr/bin:/bin:/usr/local/bin"
        
        # Изоляция в своей директории
        user_dir = get_user_dir(user_id)
        result = subprocess.run(
            cmd_parts,
            capture_output=True,
            text=True,
            timeout=30,
            env=safe_env,
            cwd=user_dir,
            check=False
        )
        output = result.stdout or result.stderr
        
        save_command(user_id, command, output[:1000])
        return output[:4000]
        
    except subprocess.TimeoutExpired:
        return "❌ Таймаут выполнения команды"
    except Exception as e:
        return f"❌ Ошибка: {str(e)}"

def get_user_dir(user_id: int):
    user_dir = config.USERS_DIR / str(user_id)
    user_dir.mkdir(exist_ok=True)
    return user_dir

def get_bot_dir(instance_id: str):
    bot_dir = config.BOTS_DIR / instance_id
    bot_dir.mkdir(exist_ok=True)
    return bot_dir

async def start_bot(instance_id: str, bot_token: str):
    try:
        bot_dir = get_bot_dir(instance_id)
        
        # Проверяем наличие main.py
        main_file = bot_dir / "main.py"
        if not main_file.exists():
            return False
            
        process = subprocess.Popen(
            [sys.executable, str(main_file)],
            cwd=str(bot_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        
        active_bots[instance_id] = process
        update_bot_status(instance_id, "running")
        return True
        
    except Exception as e:
        logger.error(f"Failed to start bot: {e}")
        return False

async def stop_bot(instance_id: str):
    if instance_id in active_bots:
        process = active_bots[instance_id]
        process.terminate()
        try:
            process.wait(timeout=10)
        except:
            process.kill()
        del active_bots[instance_id]
    
    update_bot_status(instance_id, "stopped")
    return True

# Handlers
@dp.message(Command("start"))
async def cmd_start(message: Message):
    if not config.is_configured:
        await message.answer("❗️ Ошибка конфигурации: BOT_TOKEN не установлен")
        return
        
    user_id = message.from_user.id
    username = message.from_user.username or str(user_id)
    
    user_data = get_user(user_id)
    if not user_data:
        create_user(user_id, username)
        user_data = get_user(user_id)
    
    is_admin = user_data.get('is_admin', False)
    await message.answer("🎉 Добро пожаловать в BotHost!", reply_markup=main_keyboard(is_admin))

@dp.message(Command("ping"))
async def ping_handler(message: Message):
    """Системная команда ping"""
    start_time = time.time()
    sent_message = await message.answer("🏓 Pong!")
    end_time = time.time()
    
    latency = int((end_time - start_time) * 1000)
    await sent_message.edit_text(f"🏓 Pong! {latency}ms")

@dp.message(F.text == "👑 Режим админа")
async def admin_mode(message: Message):
    user_data = get_user(message.from_user.id)
    if not user_data or not user_data.get('is_admin', False):
        await message.answer("❌ Недостаточно прав")
        return
    
    await message.answer("👑 Режим администратора активирован", reply_markup=admin_panel_keyboard())

@dp.message(F.text == "👤 Режим пользователя")
async def user_mode(message: Message):
    user_data = get_user(message.from_user.id)
    is_admin = user_data.get('is_admin', False) if user_data else False
    await message.answer("👤 Режим пользователя", reply_markup=main_keyboard(is_admin))

@dp.message(F.text == "🤖 Мои боты")
async def my_bots_handler(message: Message, state: FSMContext):
    user_id = message.from_user.id
    bots = get_user_bots(user_id)
    
    if not bots:
        await message.answer("🤷 У вас пока нет ботов")
        return
    
    keyboard = InlineKeyboardMarkup(inline_keyboard=[])
    for bot in bots:
        status_icon = "🟢" if bot['status'] == 'running' else "🔴"
        keyboard.inline_keyboard.append([
            InlineKeyboardButton(
                text=f"{status_icon} Бот {bot['id']}",
                callback_data=f"bot_{bot['instance_id']}"
            )
        ])
    
    await message.answer("🤖 Ваши боты:", reply_markup=keyboard)

@dp.callback_query(F.data.startswith("bot_"))
async def bot_selected(callback: CallbackQuery, state: FSMContext):
    instance_id = callback.data[4:]
    await state.update_data(selected_bot=instance_id)
    
    bot_data = next((b for b in get_user_bots(callback.from_user.id) if b['instance_id'] == instance_id), None)
    if not bot_data:
        await callback.message.answer("❌ Бот не найден")
        return
    
    status_icon = "🟢" if bot_data['status'] == 'running' else "🔴"
    info_text = f"""
🤖 Информация о боте:

ID: {bot_data['instance_id']}
Статус: {status_icon} {bot_data['status']}
Создан: {bot_data['created_at']}

Выберите действие:"""
    
    await callback.message.answer(info_text, reply_markup=bot_management_keyboard())
    await callback.answer()

@dp.message(F.text == "▶️ Запустить")
async def start_bot_handler(message: Message, state: FSMContext):
    data = await state.get_data()
    instance_id = data.get('selected_bot')
    
    if not instance_id:
        await message.answer("❌ Сначала выберите бота")
        return
    
    bot_data = next((b for b in get_user_bots(message.from_user.id) if b['instance_id'] == instance_id), None)
    if not bot_data:
        await message.answer("❌ Бот не найден")
        return
    
    await message.answer("🔄 Запускаем бота...")
    
    if await start_bot(instance_id, bot_data['bot_token']):
        await message.answer("✅ Бот успешно запущен")
    else:
        await message.answer("❌ Не удалось запустить бот. Проверьте файлы.")
    
    await state.clear()

@dp.message(F.text == "⏹️ Остановить")
async def stop_bot_handler(message: Message, state: FSMContext):
    data = await state.get_data()
    instance_id = data.get('selected_bot')
    
    if not instance_id:
        await message.answer("❌ Сначала выберите бота")
        return
    
    await message.answer("🔄 Останавливаем бота...")
    
    if await stop_bot(instance_id):
        await message.answer("✅ Бот остановлен")
    else:
        await message.answer("❌ Не удалось остановить бот")

@dp.message(F.text == "📋 Логи")
async def show_logs(message: Message, state: FSMContext):
    data = await state.get_data()
    instance_id = data.get('selected_bot')
    
    if not instance_id:
        await message.answer("❌ Сначала выберите бота")
        return
    
    bot_dir = get_bot_dir(instance_id)
    log_file = bot_dir / "bot.log"
    
    if log_file.exists():
        try:
            with open(log_file, 'r') as f:
                logs = f.read()[-4000:]
            await message.answer(f"📋 Логи бота:\n\n{logs}")
        except:
            await message.answer("❌ Не удалось прочитать логи")
    else:
        await message.answer("📋 Логи отсутствуют")

@dp.message(F.text == "🛒 Купить хостинг")
async def buy_hosting(message: Message, state: FSMContext):
    text = """
💎 Тарифы BotHost:

🔹 Basic - 100 руб/месяц
• 1 бот • 24/7 работа • Базовая поддержка

Для покупки пришлите токен вашего бота:"""
    
    await message.answer(text)
    await state.set_state(PurchaseStates.waiting_for_bot_token)

@dp.message(PurchaseStates.waiting_for_bot_token)
async def process_bot_token(message: Message, state: FSMContext):
    if not message.text or ':' not in message.text:
        await message.answer("❌ Неверный формат токена. Пример: 123456789:ABCdefGHIjkL")
        return
    
    bot_token = message.text.strip()
    user_id = message.from_user.id
    
    instance_id = str(uuid.uuid4())
    create_bot(user_id, bot_token, instance_id)
    
    await message.answer("📤 Теперь отправьте ZIP-архив с файлами вашего бота (main.py обязательно):")
    await state.update_data(bot_token=bot_token, instance_id=instance_id)
    await state.set_state(PurchaseStates.waiting_for_files)

@dp.message(PurchaseStates.waiting_for_files, F.document.mime_type == "application/zip")
async def handle_bot_files(message: Message, state: FSMContext):
    data = await state.get_data()
    instance_id = data["instance_id"]
    
    bot_dir = get_bot_dir(instance_id)
    
    try:
        file_info = await bot.get_file(message.document.file_id)
        zip_path = bot_dir / "bot.zip"
        
        downloaded = await bot.download_file(file_info.file_path)
        with open(zip_path, 'wb') as f:
            f.write(downloaded.read())
        
        # Распаковка в изолированную директорию
        shutil.unpack_archive(str(zip_path), str(bot_dir), 'zip')
        zip_path.unlink()  # Удаляем архив
        
        # Проверяем наличие main.py
        if not (bot_dir / "main.py").exists():
            await message.answer("❌ Архив должен содержать файл main.py")
            return
        
        await message.answer("🔄 Создаем и запускаем вашего бота...")
        
        if await start_bot(instance_id, data["bot_token"]):
            success_text = f"""
🎉 Ваш бот запущен!

ID: {instance_id}
Статус: 🟢 запущен
Тариф: Basic (100 руб/месяц)"""
            await message.answer(success_text)
        else:
            await message.answer("❌ Не удалось запустить бота. Проверьте код.")
            
    except Exception as e:
        await message.answer(f"❌ Ошибка обработки архива: {str(e)}")
    
    await state.clear()

@dp.message(F.text == "⚡ Командная строка")
async def command_line(message: Message, state: FSMContext):
    await message.answer("💻 Введите команду для выполнения:")
    await state.set_state(UserStates.waiting_command)

@dp.message(UserStates.waiting_command)
async def execute_user_command(message: Message, state: FSMContext):
    result = await execute_command(message.text, message.from_user.id)
    await message.answer(f"💻 Результат:\n\n{result}")
    await state.clear()

@dp.message(F.text == "📤 Загрузить файлы бота")
async def upload_bot_files(message: Message):
    await message.answer("📤 Отправьте ZIP-архив с файлами вашего бота:")

@dp.message(F.document.mime_type == "application/zip")
async def handle_any_zip(message: Message):
    user_dir = get_user_dir(message.from_user.id)
    
    try:
        file_info = await bot.get_file(message.document.file_id)
        zip_path = user_dir / "uploaded.zip"
        
        downloaded = await bot.download_file(file_info.file_path)
        with open(zip_path, 'wb') as f:
            f.write(downloaded.read())
        
        shutil.unpack_archive(str(zip_path), str(user_dir), 'zip')
        zip_path.unlink()
        
        await message.answer("✅ Файлы распакованы в вашу директорию")
        
    except Exception as e:
        await message.answer(f"❌ Ошибка: {str(e)}")

@dp.message(F.text == "📋 Список файлов")
async def list_files(message: Message):
    user_dir = get_user_dir(message.from_user.id)
    files = []
    
    for item in user_dir.iterdir():
        if item.is_file():
            size_kb = item.stat().st_size / 1024
            files.append(f"📄 {item.name} ({size_kb:.1f} KB)")
        else:
            files.append(f"📁 {item.name}/")
    
    if not files:
        await message.answer("📁 Папка пуста")
        return
    
    response = "📁 Ваши файлы:\n\n" + "\n".join(files[:20])
    await message.answer(response)

# Start bot
async def main():
    if not config.is_configured:
        logger.critical("❗️ BOT_TOKEN не настроен")
        return
        
    init_database()
    logger.info("Starting Telegram bot...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    import sys
    import time
    asyncio.run(main())
