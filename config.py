"""Настройки проекта: URL, профиль браузера, селекторы и таймауты."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Профиль браузера с куками (в .gitignore)
USER_DATA_DIR = BASE_DIR / "user_data"
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
LINK_DIR = BASE_DIR / "link"  # ссылки на брони + скриншоты (в .gitignore)
# Куки + localStorage Ticketon после ручного входа (в .gitignore, НЕ коммитить)
AUTH_STATE_FILE = BASE_DIR / "auth_state.json"

HOME_URL = "https://ticketon.kz/"
EVENT_URL = "https://ticketon.kz/concerts/event/tckt2-nonstop-music-festival"
EVENT_TICKETS_BUTTON_NAME = "Купить билеты От 5 350 ₸ на сайте"
EVENT_TICKETS_BUTTON_TIMEOUT_MS = 15_000
LIVE_HALL_LOADING_TEXT = "Загружаем схему зала"
LIVE_HALL_LOAD_TIMEOUT_MS = 60_000
LIVE_MAP_STABILITY_TIMEOUT_MS = 5_000
LIVE_SEAT_COLOR_MIN_PIXELS = 40  # цветных пикселей достаточно, чтобы отличить кресло от серого ряда
LIVE_SECTOR_EXCLUSION_RADIUS_RATIO = 0.35  # не выбирать повторно точку рядом с пустым сектором
LIVE_SELECTION_UI_TIMEOUT_MS = 5_000

# --- Сценарий main.py ---
CANVAS_SELECTOR = 'canvas[data-engine*="three.js"]'
BUY_BUTTON_SELECTOR = 'button:visible:has-text("Купить"), button:visible:has-text("Оплатить")'

# Координаты зум-клика внутри canvas в сценарии book().
ZOOM_POINT = (450, 350)  # ШАГ 1: зум сектора B6
# ШАГ 2: поиск свободных мест по цвету на скриншоте (значения с колориметра).
# Свободные места в каждом секторе своего цвета, занятые серые (их не добавляем).
# Порядок = приоритет: пока есть места первого цвета, берём их, иначе следующий.
SEAT_COLORS = [
    (151, 44, 48),
    # (r, g, b),  # <- добавьте цвета других секторов
]
SEAT_RGB_TOLERANCE = 35  # ± по каждому каналу
SEAT_MIN_PIXELS = 10     # минимальный размер кластера пикселей (меньше = шум)
MAX_SEATS = 3            # берём сколько есть, но не больше
MIN_SEAT_DISTANCE_PX = 12   # минимальное расстояние между кликами по разным местам
BLACKLIST_RADIUS_PX = 8     # радиус вокруг неудачного места, которое пропускаем

CANVAS_TIMEOUT_MS = 20_000
ZOOM_SETTLE_MS = 1_000          # пауза на анимацию зума
SEAT_WAIT_MS = 10_000           # ожидание появления плашки с кнопкой после выбора места
SEAT_CLICK_SETTLE_MS = 1_000    # пауза между кликами по местам, чтобы сайт успел обновить выбор
HOLD_CONFIRM_TIMEOUT_MS = 15_000
HOLD_LATE_CHECK_MS = 5_000      # добавочная проверка брони перед повтором (защита от двойной брони)

# --- Устойчивость (повторы без лимита до успеха; прервать можно Ctrl+C) ---
RELOAD_INTERVAL_S = 5           # пауза перед повторной попыткой, чтобы не нагружать страницу частыми действиями
ACTION_RETRY_INTERVAL_S = 5     # дополнительная пауза после неудачного выбора/брони перед новым циклом
NAV_TIMEOUT_MS = 30_000         # таймаут одной загрузки страницы
DOWN_BACKOFF_S = (2, 4, 8, 16)  # паузы, если сайт недоступен; последняя повторяется
HALL_STABLE_FRAMES = 2          # сколько подряд одинаковых кадров = зал нарисован
HALL_FRAME_INTERVAL_S = 0.4
HALL_STABLE_DIFF = 2.0          # средняя разница кадров (0–255), ниже = «одинаковые»
HALL_MIN_COLORS = 8             # меньше цветов на кадре = пустой/чёрный canvas

# --- Параллельный прогон runner.py (только локальный mock-стенд) ---
MOCK_DIR = BASE_DIR / "mock"
PROFILES_DIR = BASE_DIR / "profiles"   # отдельный профиль на каждый аккаунт (в .gitignore)
MOCK_ACCOUNTS = [
    {"name": "acc1", "session_id": 101},
    {"name": "acc2", "session_id": 102},
    {"name": "acc3", "session_id": 103},
]
