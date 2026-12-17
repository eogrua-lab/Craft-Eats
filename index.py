import csv
import logging
import asyncio
import os
import json
from datetime import datetime
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiohttp import web
from dotenv import load_dotenv
load_dotenv()

API_TOKEN = os.getenv("API_TOKEN")
MANAGER_CHAT_ID = int(os.getenv("MANAGER_CHAT_ID"))

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
os.makedirs(PROJECT_DIR, exist_ok=True)
os.makedirs(os.path.join(PROJECT_DIR, "logs"), exist_ok=True)

COURIERS_FILE = os.path.join(PROJECT_DIR, "couriers.json")
CLIENTS_FILE = os.path.join(PROJECT_DIR, "clients.json")
REPORT_FILE = os.path.join(PROJECT_DIR, "report.csv")

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

class OrderFSM(StatesGroup):
    waiting_for_comment = State()

def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

registered_couriers = load_json(COURIERS_FILE, {})  
# Захист: якщо завантажився старий формат (список), скидаємо його у словник
if isinstance(registered_couriers, list):
    registered_couriers = {}

ORDERS_DB = []
# Тепер зберігаємо не просто ID замовлення, а словник: {"order_id": 1, "loc_msg_id": 12345}
ACTIVE_COURIER_ORDERS = {}  
MESSAGE_TRACKER = {}  

def save_couriers():
    save_json(COURIERS_FILE, registered_couriers)

def get_client_stats(phone):
    clients = load_json(CLIENTS_FILE, {})
    if phone in clients:
        c = clients[phone]
        if c.get("orders_count", 0) > 0:
            avg = round(c["total_rating"] / c["orders_count"], 1)
            return f"⭐ {avg} (Замовлень: {c['orders_count']})"
    return "🆕 Новий клієнт"

def get_main_keyboard(user_id):
    is_courier = str(user_id) in registered_couriers
    if is_courier:
        status = registered_couriers[str(user_id)].get("status", "offline")
        shift_btn = "🔴 Піти зі зміни" if status == "online" else "🟢 Вийти на зміну"
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text=shift_btn), KeyboardButton(text="📋 Активні замовлення")],
                [KeyboardButton(text="🚪 Звільнитися")]
            ], resize_keyboard=True
        )
    else:
        return ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="🚗 Влаштуватися кур'єром")]], resize_keyboard=True
        )

def get_admin_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📊 Статистика дня"), KeyboardButton(text="👥 Список кур'єрів")]],
        resize_keyboard=True
    )

def get_order_action_keyboard(step, order_id):
    if step == "to_pickup":
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📦 Забрав замовлення", callback_data=f"pickup_{order_id}")]])
    elif step == "to_client":
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Доставлено", callback_data=f"deliver_{order_id}")]])
    return None

def get_rating_keyboard(order_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"⭐ {i}", callback_data=f"rate_{order_id}_{i}") for i in range(1, 6)]
    ])

@dp.message(F.text == "📊 Статистика дня")
async def admin_daily_stats(message: types.Message):
    if message.from_user.id != MANAGER_CHAT_ID:
        return

    if not ORDERS_DB:
        return await message.answer("📭 Замовлень поки немає, нічого вивантажувати.")

    # Зберігаємо таблицю в CSV (з роздільником ";", щоб Excel нормально відкрив колонки)
    with open(REPORT_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["ID", "Статус", "Деталі", "Звідки", "Куди", "Телефон"])
        for o in ORDERS_DB:
            writer.writerow([
                o.get("id"),
                o.get("status"),
                o.get("details"),
                o.get("pickup_address"),
                o.get("client_address"),
                o.get("client_phone")
            ])

    # Надсилаємо готовий файл прямо в Telegram
    doc = types.FSInputFile(REPORT_FILE)
    await message.answer_document(doc, caption=f"📊 Звіт сформовано! Усього замовлень: {len(ORDERS_DB)}")

@dp.message(Command("admin"))
async def cmd_admin(message: types.Message):
    if message.from_user.id != MANAGER_CHAT_ID:
        return await message.answer("⛔ У вас немає доступу до панелі адміністратора.")
    await message.answer("👑 <b>Режим Адміністратора активовано.</b>", reply_markup=get_admin_keyboard(), parse_mode="HTML")

@dp.message(F.text == "👥 Список кур'єрів")
async def admin_couriers_list(message: types.Message):
    # Перевірка на адміна
    if message.from_user.id != MANAGER_CHAT_ID: 
        return
        
    if not registered_couriers:
        return await message.answer("🤷‍♂️ У базі поки немає жодного кур'єра.")
        
    text = "👥 <b>Список кур'єрів:</b>\n\n"
    for uid, info in registered_couriers.items():
        # Визначаємо кружечок статусу
        status_emoji = "🟢" if info.get("status") == "online" else "🔴"
        name = info.get("name", "Без імені")
        
        text += f"{status_emoji} <b>{name}</b> (ID: <code>{uid}</code>)\n"
        
    await message.answer(text, parse_mode="HTML")

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer("👋 Система доставки", reply_markup=get_main_keyboard(message.from_user.id))

@dp.message(F.text == "🚗 Влаштуватися кур'єром")
async def become_courier(message: types.Message):
    registered_couriers[str(message.from_user.id)] = {"status": "offline", "name": message.from_user.full_name}
    save_couriers()
    await message.answer("✅ Ласкаво просимо до команди! Натисніть 'Вийти на зміну', щоб отримувати замовлення.", reply_markup=get_main_keyboard(message.from_user.id))

@dp.message(F.text.in_(["🟢 Вийти на зміну", "🔴 Піти зі зміни"]))
async def toggle_shift(message: types.Message):
    uid = str(message.from_user.id)
    if uid not in registered_couriers: return
    
    current_status = registered_couriers[uid].get("status", "offline")
    new_status = "online" if current_status == "offline" else "offline"
    registered_couriers[uid]["status"] = new_status
    save_couriers()
    
    text = "🟢 Ви на лінії! Очікуйте на замовлення." if new_status == "online" else "🔴 Ви пішли зі зміни. Сповіщення вимкнено."
    await message.answer(text, reply_markup=get_main_keyboard(message.from_user.id))

@dp.message(F.text == "🚪 Звільнитися")
async def quit_courier(message: types.Message):
    uid = str(message.from_user.id)
    if uid in registered_couriers:
        del registered_couriers[uid]
        save_couriers()
    if message.from_user.id in ACTIVE_COURIER_ORDERS:
        del ACTIVE_COURIER_ORDERS[message.from_user.id]
    await message.answer(
        "👋 Ви звільнилися з команди кур'єрів. Якщо захочете повернутися - просто натисніть кнопку нижче.",
        reply_markup=get_main_keyboard(message.from_user.id)
    )

@dp.message(F.text == "📋 Активні замовлення")
async def show_active_orders(message: types.Message):
    user_id = message.from_user.id
    active_data = ACTIVE_COURIER_ORDERS.get(user_id)
    
    if active_data:
        order_id = active_data["order_id"]
        order = next((o for o in ORDERS_DB if o["id"] == order_id), None)
        if not order: return
        
        # Видаляємо стару карту, якщо кур'єр запросив меню заново
        if active_data.get("loc_msg_id"):
            try: await bot.delete_message(user_id, active_data["loc_msg_id"])
            except Exception: pass
            
        if order["step"] == "to_pickup":
            await message.answer(
                f"📌 <b>ВАШЕ ПОТОЧНЕ ЗАМОВЛЕННЯ #{order['id']}</b>\n\n"
                f"📍 <b>Де забрати:</b> <code>{order['pickup_address']}</code>",
                reply_markup=get_order_action_keyboard("to_pickup", order['id']), parse_mode="HTML"
            )
            if "pickup_lat" in order and "pickup_lon" in order:
                loc_msg = await bot.send_location(chat_id=user_id, latitude=order["pickup_lat"], longitude=order["pickup_lon"])
                active_data["loc_msg_id"] = loc_msg.message_id
                
        elif order["step"] == "to_client":
            await message.answer(
                f"📌 <b>ВАШЕ ПОТОЧНЕ ЗАМОВЛЕННЯ #{order['id']}</b>\n\n"
                f"📍 <b>Куди доставити:</b> <code>{order['client_address']}</code>",
                reply_markup=get_order_action_keyboard("to_client", order['id']), parse_mode="HTML"
            )
            if "client_lat" in order and "client_lon" in order:
                loc_msg = await bot.send_location(chat_id=user_id, latitude=order["client_lat"], longitude=order["client_lon"])
                active_data["loc_msg_id"] = loc_msg.message_id
        return

    available_orders = [o for o in ORDERS_DB if o["status"] == "new"]
    if not available_orders:
        return await message.answer("🌴 <b>Поки немає нових замовлень.</b>\nВідпочивайте, ми надішлемо сповіщення!", parse_mode="HTML")

    available_orders.sort(key=lambda x: x["id"])
    await message.answer("🔥 <b>Доступні замовлення:</b>", parse_mode="HTML")
    for order in available_orders[:5]:
        text = f"🚨 <b>ЗАМОВЛЕННЯ #{order['id']}</b>\n🛍 {order['details']}\n🏪 <b>Звідки:</b> {order['pickup_address']}\n🏠 <b>Куди:</b> {order['client_address']}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🚗 Взяти замовлення", callback_data=f"take_{order['id']}")]])
        await message.answer(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data.startswith("take_"))
async def take_order_handler(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    order_id = int(callback.data.split("_")[1])
    
    if str(user_id) not in registered_couriers:
        return await callback.answer("Ви не кур'єр!", show_alert=True)
    if user_id in ACTIVE_COURIER_ORDERS:
        return await callback.answer("У вас уже є замовлення!", show_alert=True)

    order = next((o for o in ORDERS_DB if o["id"] == order_id), None)
    if not order or order["status"] != "new":
        return await callback.answer("Замовлення вже забрали! ❌", show_alert=True)
    
    order["status"] = "in_progress"
    order["step"] = "to_pickup"
    ACTIVE_COURIER_ORDERS[user_id] = {"order_id": order_id, "loc_msg_id": None}

    for msg_data in MESSAGE_TRACKER.get(order_id, []):
        if msg_data["chat_id"] != user_id:
            try: await bot.delete_message(msg_data["chat_id"], msg_data["msg_id"])
            except Exception: pass

    await callback.message.edit_text(
        f"🚀 <b>Замовлення #{order_id} ВАШЕ!</b>\n\n📍 <b>Заберіть товар:</b>\n<code>{order['pickup_address']}</code>",
        reply_markup=get_order_action_keyboard("to_pickup", order_id), parse_mode="HTML"
    )
    
    if "pickup_lat" in order and "pickup_lon" in order:
        loc_msg = await bot.send_location(chat_id=user_id, latitude=order["pickup_lat"], longitude=order["pickup_lon"])
        ACTIVE_COURIER_ORDERS[user_id]["loc_msg_id"] = loc_msg.message_id

@dp.callback_query(F.data.startswith("pickup_"))
async def pickup_order_handler(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    order_id = int(callback.data.split("_")[1])
    order = next((o for o in ORDERS_DB if o["id"] == order_id), None)
    order["step"] = "to_client"
    
    # Видаляємо карту ресторану
    active_data = ACTIVE_COURIER_ORDERS.get(user_id)
    if active_data and active_data.get("loc_msg_id"):
        try: await bot.delete_message(user_id, active_data["loc_msg_id"])
        except Exception: pass
        active_data["loc_msg_id"] = None

    await callback.message.edit_text(
        f"✅ <b>Товар у вас.</b>\n\n📍 <b>Везіть клієнту:</b>\n<code>{order['client_address']}</code>",
        reply_markup=get_order_action_keyboard("to_client", order_id), parse_mode="HTML"
    )
    
    # Надсилаємо карту клієнта
    if "client_lat" in order and "client_lon" in order:
        loc_msg = await bot.send_location(chat_id=user_id, latitude=order["client_lat"], longitude=order["client_lon"])
        if active_data:
            active_data["loc_msg_id"] = loc_msg.message_id

@dp.callback_query(F.data.startswith("deliver_"))
async def deliver_order_handler(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    order_id = int(callback.data.split("_")[1])
    
    # Видаляємо карту клієнта (чат тепер чистий!)
    active_data = ACTIVE_COURIER_ORDERS.get(user_id)
    if active_data and active_data.get("loc_msg_id"):
        try: await bot.delete_message(user_id, active_data["loc_msg_id"])
        except Exception: pass
        active_data["loc_msg_id"] = None

    await callback.message.edit_text(
        f"💰 <b>Замовлення доставлено!</b>\nОцініть клієнта:",
        reply_markup=get_rating_keyboard(order_id), parse_mode="HTML"
    )

@dp.callback_query(F.data.startswith("rate_"))
async def rate_client_handler(callback: types.CallbackQuery, state: FSMContext):
    _, order_id, rating = callback.data.split("_")
    
    await state.update_data(order_id=int(order_id), rating=int(rating))
    await state.set_state(OrderFSM.waiting_for_comment)
    
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⏭ Пропустити", callback_data="skip_comment")]])
    await callback.message.edit_text("✍️ <b>Напишіть коментар про клієнта</b> (відправиться в базу):", reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data == "skip_comment", OrderFSM.waiting_for_comment)
async def skip_comment_handler(callback: types.CallbackQuery, state: FSMContext):
    await finish_order(callback.message, callback.from_user.id, state, comment="Без коментаря")
    await callback.answer()

@dp.message(OrderFSM.waiting_for_comment)
async def process_comment(message: types.Message, state: FSMContext):
    await finish_order(message, message.from_user.id, state, comment=message.text)

async def finish_order(message, user_id, state: FSMContext, comment: str):
    data = await state.get_data()
    order_id = data["order_id"]
    rating = data["rating"]
    
    order = next((o for o in ORDERS_DB if o["id"] == order_id), None)
    if order:
        order["status"] = "completed"
        phone = order.get("client_phone", "unknown")
        clients = load_json(CLIENTS_FILE, {})
        if phone not in clients:
            clients[phone] = {"orders_count": 0, "total_rating": 0, "comments": []}
        
        clients[phone]["orders_count"] += 1
        clients[phone]["total_rating"] += rating
        clients[phone]["comments"].append(f"[{datetime.now().strftime('%d.%m')}] {comment}")
        save_json(CLIENTS_FILE, clients)
        
    if user_id in ACTIVE_COURIER_ORDERS:
        del ACTIVE_COURIER_ORDERS[user_id]
        
    await state.clear()
    
    finish_text = f"🎉 <b>Замовлення #{order_id} закрито!</b> Ви вільні.\n<i>Натисніть «📋 Активні замовлення» для пошуку нових.</i>"
    if isinstance(message, types.Message):
        await message.answer(finish_text, parse_mode="HTML")
    else:
        await message.edit_text(finish_text, parse_mode="HTML")

async def handle_site_order(request):
    if request.method == 'OPTIONS':
        return web.Response(headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST, OPTIONS", "Access-Control-Allow-Headers": "Content-Type"})

    data = await request.json()
    client_phone = data.get("client_phone", "+380000000000") 
    client_stats = get_client_stats(client_phone)
    
    order_id = len(ORDERS_DB) + 1
    order_data = {
        "id": order_id, "details": data.get("details", "Нове замовлення"),
        "pickup_address": data.get("pickup_address", "вул. Центральна, 1"),
        "client_address": data.get("client_address", "вул. Шевченка, 10"),
        "pickup_lat": data.get("pickup_lat", 50.9077), "pickup_lon": data.get("pickup_lon", 34.7981),
        "client_lat": data.get("client_lat", 50.9100), "client_lon": data.get("client_lon", 34.8000),
        "client_phone": client_phone, "status": "new"
    }
    ORDERS_DB.append(order_data)
    MESSAGE_TRACKER[order_id] = []
    
    text = (
        f"🚨 <b>НОВЕ ЗАМОВЛЕННЯ #{order_id}</b>\n\n"
        f"👤 <b>Клієнт:</b> {client_stats}\n"
        f"🛍 <b>Товар:</b> {order_data['details']}\n"
        f"🏪 <b>Звідки:</b> {order_data['pickup_address']}\n"
        f"🏠 <b>Куди:</b> {order_data['client_address']}"
    )
    
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🚗 Взяти замовлення", callback_data=f"take_{order_id}")]])
    
    for uid, info in registered_couriers.items():
        if info.get("status") == "online":
            try:
                msg = await bot.send_message(chat_id=uid, text=text, reply_markup=kb, parse_mode="HTML")
                MESSAGE_TRACKER[order_id].append({"chat_id": int(uid), "msg_id": msg.message_id})
            except Exception: pass

    return web.json_response({"status": "ok"}, headers={"Access-Control-Allow-Origin": "*"})

async def main():
    app = web.Application()
    app.router.add_post('/webhook/order', handle_site_order)
    app.router.add_options('/webhook/order', handle_site_order)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, 'localhost', 8080)
    await site.start()
    print("🚀 Сервер і Бот запущені!")
    await dp.start_polling(bot)

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())