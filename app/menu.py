"""The keyboard that always stays under the message box (New post, Language, and History once there are
posts), and the bot's own short texts in the user's chosen language."""

from aiogram.types import BotCommand, KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove

TEXTS = {
    "English": {
        "new": "🆕 New post",
        "language": "🌐 Language",
        "history": "🕘 History",
        "language_set": "✅ Language: {language}",
        "ask_platform": "🆕 Where will you post it?",
        "ask_type": "What do you want to create?",
        "photo": "🖼 Photo",
        "video": "🎬 Video",
        "format": "Format",
        "history_title": "🕘 Your recent posts (newest first). Tap a number to open one again:",
        "history_empty": "You don't have any posts yet. Tell me what you'd like to post!",
        "reopened": "↩️ This post is open again. Tell me what to change, or ask for a video.",
        "file_gone": "(the photo file isn't on the computer anymore, only its details)",
        "video_check": "🎬 This is the first frame of your video ({size}). Is this how you see it?\n\n"
                       "If not, write what to change in the photo.",
        "video_ok": "✅ Yes, it looks good",
        "video_length": "⏱ How long should the video be?\n\n⚠️ A longer video takes longer to make: "
                        "about 3–4 min for 3 seconds, about 6–7 min for 5 seconds.",
        "video_size": "📐 Which size? ⭐ is the usual size for {platform}.\nThe photo is made in this size, so nothing is cut off.",
        "sizes_hint": "📐 Want another size? Tap it below: I'll make the photo again in that size.",
        "remaking": "making the photo again in the new size…",
        "upload_size": "📐 Which size? ⭐ is the closest to your photo, so the least is cut off.\nOther sizes crop the photo from the center.",
        "own_photo_size": "Your own photo can't be made again in another size. Send a photo of the shape you want.",
        "len_3": "3 seconds · faster",
        "len_5": "5 seconds · slower",
        "video_more": "🎬 Anything to add? For example, how it should move: «she waves and smiles».\n"
                      "Write it, or tap Create video.",
        "video_create": "🎬 Create video",
        "ask_action": "What do you want to do with this photo?",
        "act_edit": "✏️ Edit the photo",
        "act_video": "🎬 Make a video",
        "act_caption": "✍️ Write a caption",
        "write_edit": "✏️ Write what to change in the photo.\nFor example: «make the background a beach»",
        "writing_caption": "✍️ Writing a caption for your photo…",
        "no_caption": "⚠️ I couldn't write the caption right now. Please try again in a minute.",
        "photo_gone": "This photo isn't available anymore. Please send it again.",
        "only_photos": "⛔ Only photos are allowed (JPG, PNG or WebP, up to 20 MB). This file wasn't accepted.",
    },
    "Russian": {
        "new": "🆕 Новый пост",
        "language": "🌐 Язык",
        "history": "🕘 История",
        "language_set": "✅ Язык: {language}",
        "ask_platform": "🆕 Где вы опубликуете пост?",
        "ask_type": "Что хотите создать?",
        "photo": "🖼 Фото",
        "video": "🎬 Видео",
        "format": "Формат",
        "history_title": "🕘 Ваши последние посты (сначала новые). Нажмите номер, чтобы открыть пост снова:",
        "history_empty": "У вас пока нет постов. Напишите, какой пост вы хотите!",
        "reopened": "↩️ Этот пост снова открыт. Напишите, что изменить, или попросите видео.",
        "file_gone": "(файла фото уже нет на компьютере, остались только его данные)",
        "video_check": "🎬 Это первый кадр вашего видео ({size}). Вы так это себе представляете?\n\n"
                       "Если нет, напишите, что изменить на фото.",
        "video_ok": "✅ Да, всё так",
        "video_length": "⏱ Какой длины сделать видео?\n\n⚠️ Чем длиннее видео, тем дольше оно создаётся: "
                        "3 секунды — примерно 3–4 мин, 5 секунд — примерно 6–7 мин.",
        "video_size": "📐 Какой размер? ⭐ — обычный размер для {platform}.\nФото создаётся сразу в этом размере, ничего не обрезается.",
        "sizes_hint": "📐 Нужен другой размер? Нажмите его ниже: я заново сделаю фото в этом размере.",
        "remaking": "заново делаю фото в новом размере…",
        "upload_size": "📐 Какой размер? ⭐ — ближе всего к вашему фото, обрежется меньше всего.\nДругие размеры обрезают фото от центра.",
        "own_photo_size": "Ваше фото нельзя пересоздать в другом размере. Пришлите фото нужной формы.",
        "len_3": "3 секунды · быстрее",
        "len_5": "5 секунд · дольше",
        "video_more": "🎬 Хотите что-то добавить? Например, как всё должно двигаться: «она машет рукой и улыбается».\n"
                      "Напишите или нажмите «Создать видео».",
        "video_create": "🎬 Создать видео",
        "ask_action": "Что сделать с этим фото?",
        "act_edit": "✏️ Изменить фото",
        "act_video": "🎬 Сделать видео",
        "act_caption": "✍️ Написать подпись",
        "write_edit": "✏️ Напишите, что изменить на фото.\nНапример: «сделай фон пляжем»",
        "writing_caption": "✍️ Пишу подпись к вашему фото…",
        "no_caption": "⚠️ Сейчас не получилось написать подпись. Попробуйте через минуту.",
        "photo_gone": "Это фото больше недоступно. Пришлите его ещё раз.",
        "only_photos": "⛔ Можно отправлять только фото (JPG, PNG или WebP, до 20 МБ). Этот файл не принят.",
    },
    "Uzbek": {
        "new": "🆕 Yangi post",
        "language": "🌐 Til",
        "history": "🕘 Tarix",
        "language_set": "✅ Til: {language}",
        "ask_platform": "🆕 Postni qayerga joylaysiz?",
        "ask_type": "Nima yaratmoqchisiz?",
        "photo": "🖼 Rasm",
        "video": "🎬 Video",
        "format": "Format",
        "history_title": "🕘 So'nggi postlaringiz (avval yangilari). Qayta ochish uchun raqamni bosing:",
        "history_empty": "Sizda hali postlar yo'q. Qanday post kerakligini yozing!",
        "reopened": "↩️ Bu post qayta ochildi. Nimani o'zgartirish kerakligini yozing yoki video so'rang.",
        "file_gone": "(rasm fayli kompyuterda endi yo'q, faqat uning ma'lumotlari qoldi)",
        "video_check": "🎬 Bu videongizning birinchi kadri ({size}). Siz shunday tasavvur qilganmisiz?\n\n"
                       "Yo'q bo'lsa, rasmda nimani o'zgartirish kerakligini yozing.",
        "video_ok": "✅ Ha, shunday",
        "video_length": "⏱ Video qancha davom etsin?\n\n⚠️ Video qancha uzun bo'lsa, shuncha uzoq tayyorlanadi: "
                        "3 soniya — taxminan 3–4 daqiqa, 5 soniya — taxminan 6–7 daqiqa.",
        "video_size": "📐 Qaysi o'lcham? ⭐ — {platform} uchun odatiy o'lcham.\nRasm darhol shu o'lchamda yaratiladi, hech narsa kesilmaydi.",
        "sizes_hint": "📐 Boshqa o'lcham kerakmi? Pastda bosing: rasmni shu o'lchamda qaytadan yarataman.",
        "remaking": "rasmni yangi o'lchamda qaytadan yaratyapman…",
        "upload_size": "📐 Qaysi o'lcham? ⭐ — rasmingizga eng yaqin, eng kam qismi kesiladi.\nBoshqa o'lchamlar rasmni markazdan kesadi.",
        "own_photo_size": "O'z rasmingizni boshqa o'lchamda qayta yaratib bo'lmaydi. Kerakli shakldagi rasmni yuboring.",
        "len_3": "3 soniya · tezroq",
        "len_5": "5 soniya · sekinroq",
        "video_more": "🎬 Biror narsa qo'shasizmi? Masalan, qanday harakatlanishi: «u qo'l silkitib jilmayadi».\n"
                      "Yozing yoki «Video yaratish» tugmasini bosing.",
        "video_create": "🎬 Video yaratish",
        "ask_action": "Bu rasm bilan nima qilamiz?",
        "act_edit": "✏️ Rasmni o'zgartirish",
        "act_video": "🎬 Video yaratish",
        "act_caption": "✍️ Matn yozish",
        "write_edit": "✏️ Rasmda nimani o'zgartirish kerakligini yozing.\nMasalan: «fonni plyajga aylantir»",
        "writing_caption": "✍️ Rasmingiz uchun matn yozyapman…",
        "no_caption": "⚠️ Hozir matn yoza olmadim. Bir daqiqadan keyin qayta urinib ko'ring.",
        "photo_gone": "Bu rasm endi mavjud emas. Iltimos, uni qayta yuboring.",
        "only_photos": "⛔ Faqat rasm yuborish mumkin (JPG, PNG yoki WebP, 20 MB gacha). Bu fayl qabul qilinmadi.",
    },
}
BUTTONS = ("new", "language", "history")

# The New post questions asked with buttons only, without the AI: topic -> style -> mood -> confirm.
# The AI joins only when the user types something, or to write the post once they tap Create.
WIZARD_STEPS = ("subject", "style", "mood")
WIZARD = {
    "English": {
        "subject": ("Subject", "What should the photo show? Pick a topic or type your own.",
                    ["☕ Cozy café", "🌇 City at sunset", "🌿 Nature", "🍰 Food & desserts",
                     "👗 Fashion", "💼 Business", "✈️ Travel", "🎉 Celebration"]),
        "style": ("Style", "Which style?", ["📸 Realistic photo", "🎬 Cinematic", "🎨 Illustration", "✨ Minimalist"]),
        "mood": ("Mood", "What mood?", ["☀️ Bright", "🌙 Cozy", "⚡ Energetic", "😌 Calm"]),
        "video_note": "First I make the photo, then it comes to life.",
        "confirm": "Would you like to add something? Just write it.\nOr tap Create.",
        "create": "✅ Create",
        "change": "✏️ Change something",
        "write_change": "✏️ Write what to change or add.",
    },
    "Russian": {
        "subject": ("Тема", "Что должно быть на фото? Выберите тему или напишите свою.",
                    ["☕ Уютное кафе", "🌇 Город на закате", "🌿 Природа", "🍰 Еда и десерты",
                     "👗 Мода", "💼 Бизнес", "✈️ Путешествия", "🎉 Праздник"]),
        "style": ("Стиль", "Какой стиль?", ["📸 Реалистичное фото", "🎬 Кинематографично", "🎨 Иллюстрация", "✨ Минимализм"]),
        "mood": ("Настроение", "Какое настроение?", ["☀️ Яркое", "🌙 Уютное", "⚡ Энергичное", "😌 Спокойное"]),
        "video_note": "Сначала я сделаю фото, потом оно оживёт.",
        "confirm": "Хотите что-то добавить? Просто напишите.\nИли нажмите «Создать».",
        "create": "✅ Создать",
        "change": "✏️ Изменить",
        "write_change": "✏️ Напишите, что изменить или добавить.",
    },
    "Uzbek": {
        "subject": ("Mavzu", "Rasmda nima bo'lsin? Mavzu tanlang yoki o'zingiz yozing.",
                    ["☕ Shinam kafe", "🌇 Shom paytidagi shahar", "🌿 Tabiat", "🍰 Taom va desertlar",
                     "👗 Moda", "💼 Biznes", "✈️ Sayohat", "🎉 Bayram"]),
        "style": ("Uslub", "Qaysi uslub?", ["📸 Real rasm", "🎬 Kinematografik", "🎨 Illyustratsiya", "✨ Minimalizm"]),
        "mood": ("Kayfiyat", "Qanday kayfiyat?", ["☀️ Yorqin", "🌙 Shinam", "⚡ Energik", "😌 Sokin"]),
        "video_note": "Avval rasm yarataman, keyin u jonlanadi.",
        "confirm": "Yana biror narsa qo'shmoqchimisiz? Shunchaki yozing.\nYoki «Yaratish» tugmasini bosing.",
        "create": "✅ Yaratish",
        "change": "✏️ O'zgartirish",
        "write_change": "✏️ Nimani o'zgartirish yoki qo'shish kerakligini yozing.",
    },
}


def wizard(language: str | None) -> dict:
    """The New post questions in the chosen language (English for languages without a translation)."""
    return WIZARD.get(language or "", WIZARD["English"])


def text(language: str | None, key: str, **values: str) -> str:
    """One of the bot's texts in the chosen language; English for languages without a translation."""
    return TEXTS.get(language or "", TEXTS["English"])[key].format(**values)


def keyboard(language: str | None, has_history: bool) -> ReplyKeyboardMarkup:
    """New post and Language (and History once there are posts) under the message box, in ONE row so it
    stays low and doesn't cover the chat. The same items are also in Telegram's Menu button (see COMMANDS)."""
    row = [KeyboardButton(text=text(language, "new")), KeyboardButton(text=text(language, "language"))]
    if has_history:
        row.append(KeyboardButton(text=text(language, "history")))
    return ReplyKeyboardMarkup(keyboard=[row], resize_keyboard=True, is_persistent=True)


# The Menu button next to the message box, in each user's Telegram app language.
COMMANDS = {
    None: [("new", "🆕 New post"), ("history", "🕘 History"), ("language", "🌐 Language"),
           ("preferences", "⭐ Preferences"), ("help", "❓ Help")],
    "ru": [("new", "🆕 Новый пост"), ("history", "🕘 История"), ("language", "🌐 Язык"),
           ("preferences", "⭐ Предпочтения"), ("help", "❓ Помощь")],
    "uz": [("new", "🆕 Yangi post"), ("history", "🕘 Tarix"), ("language", "🌐 Til"),
           ("preferences", "⭐ Sozlamalar"), ("help", "❓ Yordam")],
}


def commands(language_code: str | None) -> list[BotCommand]:
    return [BotCommand(command=c, description=d) for c, d in COMMANDS[language_code]]


def button_pressed(message_text: str) -> str | None:
    """"new", "language" or "history" if the message is one of the keyboard's buttons (in any language)."""
    for texts in TEXTS.values():
        for key in BUTTONS:
            if message_text == texts[key]:
                return key
    return None
