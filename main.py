"""Двухвкладочный live-поиск мест Ticketon под ручным подтверждением.

Запуск:
    .venv/bin/python runner.py --live
"""
import argparse
import asyncio
import io
import json
import random
import re
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Literal

from PIL import Image, ImageChops, ImageStat
from playwright.async_api import (
    BrowserContext,
    Error as PWError,
    Locator,
    Page,
    TimeoutError as PWTimeout,
    async_playwright,
)

import config

TIMER_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
CHECKOUT_RE = re.compile(r"/(checkout|order)")

Point = tuple[int, int]


def tagged(tag: str, name: str) -> str:
    """Имя файла с префиксом аккаунта, чтобы параллельные прогоны не перезаписывали друг друга."""
    return f"{tag}_{name}" if tag else name


def log(tag: str, msg: str) -> None:
    print(f"[{tag}] {msg}" if tag else msg)


async def shot(page: Page, name: str, tag: str = "") -> Path:
    path = config.SCREENSHOTS_DIR / tagged(tag, name)
    await page.screenshot(path=str(path), scale="css")
    log(tag, f"[i] Скриншот: {path.relative_to(config.BASE_DIR)}")
    return path


# ---------------------------------------------------------------- поиск мест


def _color_clusters(px, box: tuple[int, int, int, int], color: tuple[int, int, int],
                    tol: int, min_pixels: int) -> list[tuple[int, int]]:
    """Центры связных кластеров пикселей цвета color±tol (координаты скриншота),
    отсортированные по близости к среднему всем совпавших пикселей."""
    left, top, right, bottom = box
    r_lo, r_hi = color[0] - tol, color[0] + tol
    g_lo, g_hi = color[1] - tol, color[1] + tol
    b_lo, b_hi = color[2] - tol, color[2] + tol
    pts: set[Point] = set()
    for y in range(top, bottom):
        for x in range(left, right):
            r, g, b = px[x, y]
            if r_lo <= r <= r_hi and g_lo <= g <= g_hi and b_lo <= b <= b_hi:
                pts.add((x, y))
    if not pts:
        return []

    target_x = sum(x for x, _ in pts) // len(pts)
    target_y = sum(y for _, y in pts) // len(pts)
    found: list[tuple[int, int, int]] = []
    while pts:
        start = pts.pop()
        queue = deque([start])
        component = [start]
        while queue:
            x, y = queue.popleft()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    neighbor = (x + dx, y + dy)
                    if (dx or dy) and neighbor in pts:
                        pts.remove(neighbor)
                        queue.append(neighbor)
                        component.append(neighbor)
        if len(component) >= min_pixels:
            seat_x = sum(x for x, _ in component) // len(component)
            seat_y = sum(y for _, y in component) // len(component)
            found.append(((seat_x - target_x) ** 2 + (seat_y - target_y) ** 2, seat_x, seat_y))
    found.sort()
    return [(x, y) for _, x, y in found]


def _near(a: Point, b: Point, dist: float) -> bool:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 <= dist ** 2


def find_seats(
    screenshot: Path | bytes,
    canvas_box: dict | None = None,
    blacklist: list[Point] | tuple = (),
    blacklist_radius: int | None = None,
) -> list[Point]:
    """Ищет до MAX_SEATS отдельных свободных мест. Перебирает SEAT_COLORS по приоритету:
    возвращает места первого цвета, у которого они есть. Координаты относительно canvas.
    Принимает путь к скриншоту или его байты; байты canvas дают координаты локально к canvas.
    Места рядом с точками из blacklist пропускаются; между выбранными — минимум
    MIN_SEAT_DISTANCE_PX. Скриншот в CSS-масштабе: пиксель = CSS-пиксель."""
    image_source = io.BytesIO(screenshot) if isinstance(screenshot, bytes) else screenshot
    exclusion_radius = (
        config.BLACKLIST_RADIUS_PX
        if blacklist_radius is None
        else blacklist_radius
    )
    with Image.open(image_source) as img:
        img = img.convert("RGB")
        if canvas_box:
            left, top = int(canvas_box["x"]), int(canvas_box["y"])
            right = min(img.width, int(canvas_box["x"] + canvas_box["width"]))
            bottom = min(img.height, int(canvas_box["y"] + canvas_box["height"]))
        else:
            left, top, right, bottom = 0, 0, img.width, img.height
        px = img.load()
        for color in config.SEAT_COLORS:
            picked: list[Point] = []
            for x, y in _color_clusters(px, (left, top, right, bottom), color,
                                        config.SEAT_RGB_TOLERANCE, config.SEAT_MIN_PIXELS):
                rel = (x - left, y - top)
                if any(_near(rel, b, exclusion_radius) for b in blacklist):
                    continue
                if any(_near(rel, s, config.MIN_SEAT_DISTANCE_PX) for s in picked):
                    continue
                picked.append(rel)
                if len(picked) >= config.MAX_SEATS:
                    break
            if picked:
                return picked
    return []


# ---------------------------------------------------------- вход и навигация


async def apply_auth_state(context: BrowserContext) -> None:
    """Подставляет куки и localStorage Ticketon, сохранённые login.py."""
    if not config.AUTH_STATE_FILE.exists():
        print(f"[!] Нет {config.AUTH_STATE_FILE.name} — запустите login.py и войдите в Ticketon. "
              "Без этого на оплате попросят номер.")
        return
    state = json.loads(config.AUTH_STATE_FILE.read_text(encoding="utf-8"))
    if state.get("cookies"):
        await context.add_cookies(state["cookies"])
    origins = {o["origin"]: o["localStorage"] for o in state.get("origins", []) if o.get("localStorage")}
    if origins:
        # Записываем localStorage до запуска скриптов сайта на нужном origin
        await context.add_init_script(
            "(() => {\n"
            f"  const origins = {json.dumps(origins)};\n"
            "  const items = origins[location.origin];\n"
            "  if (!items) return;\n"
            "  for (const {name, value} of items) {\n"
            "    if (localStorage.getItem(name) === null) localStorage.setItem(name, value);\n"
            "  }\n"
            "})();"
        )
    print(f"[i] Вход Ticketon подставлен: кук — {len(state.get('cookies', []))}, "
          f"origin с localStorage — {len(origins)}")


def _ensure_open(page: Page) -> None:
    """Окно закрыто пользователем — повторять бессмысленно, выходим."""
    if page.is_closed():
        raise RuntimeError("Окно браузера закрыто — сценарий остановлен")


async def goto_with_retry(page: Page, url: str, tag: str = "") -> None:
    """Открывает url; пока сайт недоступен (сеть, 5xx, 429, страница ошибки браузера),
    ждёт с нарастающей паузой и пробует снова — до появления нормального ответа."""
    attempt = 0
    while True:
        _ensure_open(page)
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
            if page.url.startswith("chrome-error:"):
                reason = "страница ошибки браузера"
            elif resp is not None and (resp.status >= 500 or resp.status == 429):
                reason = f"HTTP {resp.status}"
            else:
                if attempt:
                    log(tag, f"[+] Сайт снова доступен (после {attempt} неудачных попыток)")
                return
        except PWError as e:
            reason = str(e).strip().splitlines()[0][:120] if str(e).strip() else type(e).__name__
        pause = config.DOWN_BACKOFF_S[min(attempt, len(config.DOWN_BACKOFF_S) - 1)]
        attempt += 1
        log(tag, f"[-] Сайт недоступен ({reason}). Повтор через {pause} с (попытка {attempt})")
        await asyncio.sleep(pause)


def _frame_signature(png: bytes) -> Image.Image:
    with Image.open(io.BytesIO(png)) as img:
        return img.convert("RGB").resize((64, 64))


async def _canvas_painted(canvas: Locator, require_stable: bool = False) -> bool:
    """Ждёт непустой canvas и стабильные кадры.
    По умолчанию при непрерывной анимации принимает непустую картинку по таймауту;
    require_stable=True вернёт False, если стабильность не достигнута."""
    deadline = time.monotonic() + config.CANVAS_TIMEOUT_MS / 1000
    prev: Image.Image | None = None
    stable = 0
    seen_painted = False
    while time.monotonic() < deadline:
        sig = _frame_signature(await canvas.screenshot(scale="css", timeout=5_000))
        painted = len(sig.getcolors(64 * 64) or []) >= config.HALL_MIN_COLORS
        if painted:
            seen_painted = True
            if prev is not None:
                diff = sum(ImageStat.Stat(ImageChops.difference(prev, sig)).mean) / 3
                stable = stable + 1 if diff <= config.HALL_STABLE_DIFF else 0
                if stable >= config.HALL_STABLE_FRAMES:
                    return True
        else:
            stable = 0
        prev = sig
        await asyncio.sleep(config.HALL_FRAME_INTERVAL_S)
    return seen_painted and not require_stable


async def wait_hall_ready(page: Page, url: str, tag: str = "") -> Locator:
    """Ждёт, пока зал реально нарисован: canvas виден, кадр непустой и стабилен.
    Если нет — перезагружает страницу каждые RELOAD_INTERVAL_S секунд, пока не загрузится."""
    attempt = 0
    while True:
        _ensure_open(page)
        canvas = page.locator(config.CANVAS_SELECTOR).first
        try:
            await canvas.wait_for(state="visible", timeout=config.CANVAS_TIMEOUT_MS)
            if await _canvas_painted(canvas):
                if attempt:
                    log(tag, f"[+] Зал загрузился (перезагрузок: {attempt})")
                return canvas
            reason = "canvas пустой"
        except PWTimeout:
            reason = "canvas не появился"
        except PWError as e:
            reason = f"ошибка страницы: {str(e).strip().splitlines()[0][:100] if str(e).strip() else type(e).__name__}"
        attempt += 1
        log(tag, f"[-] Зал не загрузился ({reason}). Перезагрузка через {config.RELOAD_INTERVAL_S} с "
                 f"(№{attempt})")
        await asyncio.sleep(config.RELOAD_INTERVAL_S)
        await goto_with_retry(page, url, tag)


# ------------------------------------------------------------ выбор и бронь


async def select_seats(page: Page, canvas: Locator, seats: list[Point],
                       blacklist: list[Point], tag: str = "") -> list[Point]:
    """Кликает по местам. Первое место подтверждается появлением кнопки «Купить»:
    если не появилась (место уже заняли), оно уходит в blacklist и берётся следующее.
    Остальные места кликаются после первого подтверждённого. Возвращает выбранные."""
    buy_btn = page.locator(config.BUY_BUTTON_SELECTOR).last
    selected: list[Point] = []
    for x, y in seats:
        log(tag, f"[+] ШАГ 2: клик по месту ({x}, {y})")
        await canvas.click(position={"x": x, "y": y})
        if not selected:
            try:
                await buy_btn.wait_for(state="visible", timeout=config.SEAT_WAIT_MS)
            except PWTimeout:
                log(tag, f"[-] Место ({x}, {y}) не выбралось (кнопка «Купить» не появилась) — пропускаем")
                blacklist.append((x, y))
                continue
        else:
            await page.wait_for_timeout(config.SEAT_CLICK_SETTLE_MS)
        selected.append((x, y))
    return selected


async def timer_baseline(context: BrowserContext) -> set[str]:
    """Тексты вида mm:ss, которые уже есть на страницах до «Купить» (например время сеанса):
    они не считаются признаком брони."""
    seen: set[str] = set()
    for pg in context.pages:
        if pg.is_closed():
            continue
        try:
            seen.update(TIMER_RE.findall(await pg.locator("body").inner_text(timeout=2_000)))
        except Exception:
            pass
    return seen


async def wait_hold_confirmed(context: BrowserContext, url_before: str,
                              baseline: set[str] = frozenset(),
                              timeout_ms: int | None = None) -> tuple[Page, str]:
    """Ждём факт брони в любой вкладке (оплата может открыться в новой):
    URL на /checkout|/order или видимый новый таймер mm:ss. Возвращает (вкладка, признак)."""
    deadline = time.monotonic() + (timeout_ms or config.HOLD_CONFIRM_TIMEOUT_MS) / 1000
    while time.monotonic() < deadline:
        for pg in reversed(context.pages):  # сначала самые новые вкладки
            if pg.is_closed():
                continue
            if pg.url != url_before and CHECKOUT_RE.search(pg.url):
                return pg, f"URL → {pg.url}"
            try:
                for timer in await pg.get_by_text(TIMER_RE).all():
                    if not await timer.is_visible():
                        continue
                    text = (await timer.inner_text()).strip()
                    if any(t not in baseline for t in TIMER_RE.findall(text)):
                        return pg, f"таймер «{text}»"
            except Exception:
                pass  # страница могла перейти во время проверки
        await asyncio.sleep(0.2)
    raise AssertionError("После «Купить» не появился таймер и URL не сменился на /checkout или /order")


async def save_link_and_date(
    page: Page,
    confirmed: bool | None = None,
    tag: str = "",
) -> Path:
    """Сохраняет URL, дату/время и скриншот текущей страницы в link/."""
    config.LINK_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    stamp = now.strftime("%Y-%m-%d_%H-%M-%S")
    prefix = "booking" if confirmed is not None else "link"
    png = config.LINK_DIR / tagged(tag, f"{prefix}_{stamp}.png")
    txt = config.LINK_DIR / tagged(tag, f"{prefix}_{stamp}.txt")
    try:
        await page.screenshot(path=str(png), scale="css")
    except Exception as e:
        log(tag, f"[-] Не удалось снять скриншот страницы: {e}")
        png = None
    status = (
        "да" if confirmed is True
        else "нет (таймер/URL не найден)" if confirmed is False
        else "не проверялась после клика"
    )
    txt.write_text(
        (f"Аккаунт: {tag}\n" if tag else "")
        + f"Дата и время сохранения: {now.strftime('%d.%m.%Y %H:%M:%S')}\n"
        f"{'Ссылка на бронь' if confirmed is not None else 'Ссылка'}: {page.url}\n"
        f"Бронь подтверждена: {status}\n"
        f"Скриншот: {png.name if png else 'нет'}\n",
        encoding="utf-8",
    )
    log(tag, f"[i] Ссылка и дата сохранены: {txt.relative_to(config.BASE_DIR)}"
        + (f", скриншот: {png.relative_to(config.BASE_DIR)}" if png else ""))
    return txt


async def click_first_pointer_location(
    page: Page,
    action: str,
    avoid_point: Point | None = None,
    avoid_radius_px: int | None = None,
    tag: str = "",
) -> Point | None:
    if page.is_closed():
        log(tag, "[!] Страница закрыта — клик не выполнялся.")
        return None

    viewport = await page.evaluate(
        "() => ({width: window.innerWidth, height: window.innerHeight})"
    )
    width, height = viewport["width"], viewport["height"]
    x_min, x_max = int(width * 0.1), int(width * 0.9)
    y_min, y_max = int(height * 0.25), int(height * 0.9)
    avoid_radius = (
        avoid_radius_px
        if avoid_radius_px is not None
        else int(min(width, height) * config.LIVE_SECTOR_EXCLUSION_RADIUS_RATIO)
    )
    if x_min >= x_max or y_min >= y_max:
        log(tag, "[!] Окно слишком мало для поиска интерактивной области — клик не выполнялся.")
        return None

    log(tag, f"[i] Ищем pointer-точку для {action} случайными движениями курсора.")
    loading = page.get_by_text(config.LIVE_HALL_LOADING_TEXT, exact=True).first
    deadline = asyncio.get_running_loop().time() + config.LIVE_HALL_LOAD_TIMEOUT_MS / 1000
    reported_non_canvas_pointer = False
    while asyncio.get_running_loop().time() < deadline:
        if page.is_closed():
            log(tag, "[!] Страница закрыта до загрузки зала — клик не выполнялся.")
            return None
        x = random.randint(x_min, x_max)
        y = random.randint(y_min, y_max)
        if avoid_point is not None and _near((x, y), avoid_point, avoid_radius):
            await asyncio.sleep(0.05)
            continue
        await page.mouse.move(x, y)
        loading_visible = await loading.is_visible()
        state = await page.evaluate(
            """([x, y]) => {
                let target = document.elementFromPoint(x, y);
                while (target && target.shadowRoot) {
                    const innerTarget = target.shadowRoot.elementFromPoint(x, y);
                    if (!innerTarget || innerTarget === target) break;
                    target = innerTarget;
                }
                return {
                    bodyCursor: document.body ? getComputedStyle(document.body).cursor : "auto",
                    targetCursor: target ? getComputedStyle(target).cursor : "auto",
                    targetTag: target ? target.tagName : null,
                    targetIsCanvas: target ? target.tagName === "CANVAS" : false
                };
            }""",
            [x, y],
        )
        has_pointer = (
            state["bodyCursor"] == "pointer"
            or state["targetCursor"] == "pointer"
        )
        if (
            not loading_visible
            and has_pointer
            and not state["targetIsCanvas"]
            and not reported_non_canvas_pointer
        ):
            target_tag = state["targetTag"] or "неизвестный элемент"
            log(tag, f"[i] Pointer найден на {target_tag}, но это не canvas схемы; точку пропускаем.")
            reported_non_canvas_pointer = True
        if (
            not loading_visible
            and state["targetIsCanvas"]
            and has_pointer
        ):
            log(
                tag,
                f"[+] Один клик для {action} по canvas в точке ({x}, {y}), "
                "cursor=pointer."
            )
            await page.mouse.click(x, y)
            return x, y
        await asyncio.sleep(0.1)

    log(
        tag,
        f"[!] Зал не стал готовым за {config.LIVE_HALL_LOAD_TIMEOUT_MS / 1000:g} с "
        "(индикатор загрузки или cursor=auto) — клик не выполнялся."
    )
    return None


async def _canvas_at_point(page: Page, point: Point | None = None) -> Locator | None:
    for selector in (config.CANVAS_SELECTOR, "canvas"):
        canvases = page.locator(selector)
        for index in range(await canvases.count()):
            canvas = canvases.nth(index)
            if not await canvas.is_visible():
                continue
            if point is None:
                return canvas
            box = await canvas.bounding_box()
            if (
                box is not None
                and box["x"] <= point[0] < box["x"] + box["width"]
                and box["y"] <= point[1] < box["y"] + box["height"]
            ):
                return canvas
    return None


async def wait_live_canvas_painted(
    page: Page,
    action: str,
    point: Point | None = None,
    tag: str = "",
) -> bool:
    if page.is_closed():
        log(tag, f"[!] Страница закрыта после {action}; ожидание canvas невозможно.")
        return False

    canvas = await _canvas_at_point(page, point)
    if canvas is None:
        canvas = page.locator(config.CANVAS_SELECTOR).first
        if await page.locator(config.CANVAS_SELECTOR).count() == 0:
            canvas = page.locator("canvas").first
    try:
        await canvas.wait_for(state="visible", timeout=config.CANVAS_TIMEOUT_MS)
        painted = await _canvas_painted(canvas, require_stable=True)
    except PWError as e:
        message = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        log(tag, f"[!] Не удалось дождаться canvas после {action}: {message}")
        return False

    if not painted:
        log(tag, f"[!] Canvas не отрисовался после {action}; следующий клик пропущен.")
        return False
    log(tag, f"[i] Canvas стабилизировался после {action}.")
    return True


async def wait_for_tickets_button(page: Page, tag: str = "") -> Locator | None:
    tickets_buttons = page.get_by_role(
        "button",
        name=config.EVENT_TICKETS_BUTTON_NAME,
        exact=False,
    )
    try:
        await tickets_buttons.first.wait_for(
            state="visible",
            timeout=config.EVENT_TICKETS_BUTTON_TIMEOUT_MS,
        )
    except PWTimeout:
        log(
            tag,
            f"[-] Кнопка «{config.EVENT_TICKETS_BUTTON_NAME}» не стала видимой "
            f"за {config.EVENT_TICKETS_BUTTON_TIMEOUT_MS} мс. Клик не выполнялся."
        )
        return None

    visible_buttons = []
    for index in range(await tickets_buttons.count()):
        button = tickets_buttons.nth(index)
        if await button.is_visible():
            visible_buttons.append(button)
    if len(visible_buttons) != 1:
        log(
            tag,
            f"[-] Ожидалась одна видимая кнопка «{config.EVENT_TICKETS_BUTTON_NAME}», "
            f"найдено: {len(visible_buttons)}. Клик не выполнялся."
        )
        return None
    return visible_buttons[0]


async def inspect_sector_seats(
    page: Page,
    point: Point,
    tag: str = "",
) -> bool | None:
    if page.is_closed():
        log(tag, "[!] Страница закрыта до проверки сектора.")
        return None

    canvas = await _canvas_at_point(page, point)
    if canvas is None:
        log(tag, "[!] Не найден canvas выбранного сектора.")
        return None

    deadline = asyncio.get_running_loop().time() + config.LIVE_MAP_STABILITY_TIMEOUT_MS / 1000
    loading = page.get_by_text(config.LIVE_HALL_LOADING_TEXT, exact=True).first
    previous: Image.Image | None = None
    stable_frames = 0
    while asyncio.get_running_loop().time() < deadline:
        if await loading.is_visible():
            previous = None
            stable_frames = 0
            await asyncio.sleep(0.1)
            continue
        screenshot = await canvas.screenshot(scale="css")
        signature = _frame_signature(screenshot)
        if previous is not None:
            difference = sum(
                ImageStat.Stat(ImageChops.difference(previous, signature)).mean
            ) / 3
            stable_frames = stable_frames + 1 if difference <= config.HALL_STABLE_DIFF else 0
            if stable_frames >= 2:
                seats = await asyncio.to_thread(find_seats, screenshot)
                if seats:
                    log(tag, f"[i] В canvas сектора найдены места заданных цветов: {len(seats)}.")
                else:
                    log(tag, f"[i] В canvas сектора нет мест заданных цветов: {config.SEAT_COLORS}.")
                return bool(seats)
        previous = signature
        await asyncio.sleep(0.15)

    log(tag, "[!] Схема сектора не стабилизировалась — переключение сектора пропущено.")
    return None


async def zoom_out_one_level(page: Page, tag: str = "") -> bool:
    if page.is_closed():
        log(tag, "[!] Страница закрыта до уменьшения масштаба.")
        return False

    zoom_out_buttons = page.get_by_role(
        "button",
        name=re.compile(r"(zoom\s*out|zoom-out|уменьш|minus|−)", re.IGNORECASE),
    )
    visible_buttons = []
    for index in range(await zoom_out_buttons.count()):
        button = zoom_out_buttons.nth(index)
        if await button.is_visible():
            visible_buttons.append(button)
    if len(visible_buttons) == 1:
        log(tag, "[i] Уменьшаем масштаб через кнопку «−».")
        await visible_buttons[0].click()
        return True
    if len(visible_buttons) > 1:
        log(tag, f"[!] Неоднозначные кнопки уменьшения масштаба ({len(visible_buttons)}).")
        return False

    point = await page.evaluate(
        """() => {
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0 &&
                    style.display !== "none" && style.visibility !== "hidden" &&
                    style.cursor === "pointer";
            };
            const controls = new Map();
            for (const svg of document.querySelectorAll("svg")) {
                const control = svg.closest("button,[role='button']") || svg;
                const rect = control.getBoundingClientRect();
                if (!visible(control) ||
                    rect.left < innerWidth * 0.85 ||
                    rect.top < innerHeight * 0.35 ||
                    rect.top > innerHeight * 0.75) continue;
                controls.set(control, {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2});
            }
            const candidates = [...controls.values()].sort((a, b) => a.y - b.y);
            return candidates.length >= 2 ? candidates[candidates.length - 1] : null;
        }"""
    )
    if point is None:
        log(tag, "[!] Не найдена однозначная кнопка «−» — сектор не меняем.")
        return False

    x, y = round(point["x"]), round(point["y"])
    log(tag, f"[i] Уменьшаем масштаб кнопкой «−» ({x}, {y}).")
    await page.mouse.click(x, y)
    return True


async def handle_selected_seat(
    page: Page,
    tag: str = "",
) -> Literal["done", "retry", "stop"]:
    """Обрабатывает UI места: done — действие завершено, retry — сигналов пока нет."""
    if page.is_closed():
        log(tag, "[!] Страница закрыта после выбора места.")
        return "stop"

    deadline = asyncio.get_running_loop().time() + config.LIVE_SELECTION_UI_TIMEOUT_MS / 1000
    while asyncio.get_running_loop().time() < deadline:
        plus_point = await page.evaluate(
            """() => {
                const visible = el => {
                    const rect = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return rect.width > 0 && rect.height > 0 &&
                        style.display !== "none" && style.visibility !== "hidden";
                };
                const elements = [];
                const roots = [document];
                for (let index = 0; index < roots.length; index++) {
                    const descendants = [...roots[index].querySelectorAll("*")];
                    elements.push(...descendants);
                    for (const el of descendants) {
                        if (el.shadowRoot) roots.push(el.shadowRoot);
                    }
                }
                const zeros = elements.filter(el =>
                    el.children.length === 0 && el.textContent.trim() === "0" && visible(el)
                );
                const icons = elements.filter(el => el.localName === "svg" && visible(el));
                for (const zero of zeros) {
                    const countRect = zero.getBoundingClientRect();
                    const countX = countRect.left + countRect.width / 2;
                    const countY = countRect.top + countRect.height / 2;
                    const nearby = icons.map(icon => {
                        const rect = icon.getBoundingClientRect();
                        return {icon, x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
                    }).filter(item =>
                        Math.abs(item.y - countY) <= Math.max(16, countRect.height) &&
                        Math.abs(item.x - countX) <= 60
                    );
                    const left = nearby
                        .filter(item => item.x < countX)
                        .sort((a, b) => b.x - a.x)[0];
                    const right = nearby
                        .filter(item => item.x > countX)
                        .sort((a, b) => a.x - b.x)[0];
                    if (!left || !right) continue;
                    const control = right.icon.closest("button") || right.icon;
                    const rect = control.getBoundingClientRect();
                    return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
                }
                return null;
            }"""
        )
        if plus_point is not None:
            x, y = round(plus_point["x"]), round(plus_point["y"])
            log(tag, f"[+] Найден счётчик с плюсом — один клик по «+» ({x}, {y}).")
            await page.mouse.click(x, y)
            action_buttons = page.get_by_role(
                "button",
                name=re.compile("(Применить|Купить)", re.IGNORECASE),
            )
            try:
                await action_buttons.first.wait_for(
                    state="visible",
                    timeout=config.LIVE_SELECTION_UI_TIMEOUT_MS,
                )
            except PWTimeout:
                log(tag, "[!] После «+» не появилась кнопка «Применить» или «Купить»; новые места не выбираем.")
                return "stop"
            visible_action_buttons = []
            for index in range(await action_buttons.count()):
                button = action_buttons.nth(index)
                if await button.is_visible():
                    visible_action_buttons.append(button)
            if len(visible_action_buttons) != 1:
                log(
                    tag,
                    f"[!] После «+» ожидалась одна кнопка «Применить» или «Купить», "
                    f"найдено: {len(visible_action_buttons)}; клик пропущен."
                )
                return "stop"
            action_name = (await visible_action_buttons[0].inner_text()).strip()
            log(tag, f"[+] Нажимаем кнопку «{action_name}» после «+».")
            await visible_action_buttons[0].click()
            return "done"

        buy_buttons = page.get_by_role("button", name=re.compile("Купить", re.IGNORECASE))
        visible_buy_buttons = []
        for index in range(await buy_buttons.count()):
            button = buy_buttons.nth(index)
            if await button.is_visible():
                visible_buy_buttons.append(button)
        if len(visible_buy_buttons) == 1:
            log(tag, "[+] Плюса нет — нажимаем единственную видимую кнопку «Купить».")
            await visible_buy_buttons[0].click()
            return "done"
        if len(visible_buy_buttons) > 1:
            log(tag, f"[!] Найдено несколько видимых кнопок «Купить» ({len(visible_buy_buttons)}); клик пропущен.")
            return "stop"
        await asyncio.sleep(0.1)

    log(tag, f"[i] После клика интерфейс выбора не появился за {config.LIVE_SELECTION_UI_TIMEOUT_MS / 1000:g} с.")
    return "retry"


async def select_seat_until_action(
    page: Page,
    sector_point: Point,
    click_lock: asyncio.Lock,
    tag: str = "",
) -> bool:
    """Кликает по центрам найденных мест, пока UI не подтвердит выбор."""
    attempted_seats: list[Point] = []
    attempt = 1
    while True:
        async with click_lock:
            canvas = await _canvas_at_point(page, sector_point)
            if canvas is None:
                log(tag, "[!] Не найден canvas выбранного сектора; поиск места остановлен.")
                return False
            screenshot = await canvas.screenshot(scale="css")
            seats = await asyncio.to_thread(
                find_seats,
                screenshot,
                None,
                attempted_seats,
                config.LIVE_SEAT_RETRY_EXCLUSION_RADIUS_PX,
            )
            if not seats:
                log(tag, "[!] На canvas больше нет неиспытанных мест заданных цветов.")
                return False
            seat_point = seats[0]
            log(tag, f"[+] Клик по найденному месту ({seat_point[0]}, {seat_point[1]}), попытка {attempt}.")
            await canvas.click(position={"x": seat_point[0], "y": seat_point[1]})
            outcome = await handle_selected_seat(page, tag)
        if outcome == "done":
            return True
        if outcome == "stop":
            return False

        log(tag, "[i] Признак выбранного места не появился; пробуем другой найденный стул.")
        attempted_seats.append(seat_point)
        attempt += 1
        await asyncio.sleep(config.LIVE_SEAT_RETRY_INTERVAL_MS / 1000)


async def book(context: BrowserContext, session_url: str, tag: str = "") -> dict:
    """Шаги 0–3 в одном контексте браузера. Повторяет цикл «зал → места → Купить → бронь»
    до подтверждённой брони. Возвращает итог; на непредвиденной ошибке сохраняет
    failed_step.png и пробрасывает исключение. Окно не закрывает — это делает вызывающий код."""
    config.SCREENSHOTS_DIR.mkdir(exist_ok=True)
    page = context.pages[0] if context.pages else await context.new_page()
    result = {"tag": tag, "session_url": session_url, "ok": False, "seat": None, "seats": [],
              "evidence": None, "url": None, "seconds": None, "attempts": 0, "page": page}
    blacklist: list[Point] = []
    t0 = time.perf_counter()
    try:
        while True:
            _ensure_open(page)
            result["attempts"] += 1
            log(tag, f"[+] Попытка №{result['attempts']}: {session_url}")
            try:
                await goto_with_retry(page, session_url, tag)
                canvas = await wait_hall_ready(page, session_url, tag)
                box = await canvas.bounding_box()
                if box:
                    log(tag, f"[i] Canvas: {box['width']:.0f}×{box['height']:.0f}")
                await shot(page, "01_loaded.png", tag)

                # ШАГ 1: зум сектора
                x, y = config.ZOOM_POINT
                log(tag, f"[+] ШАГ 1: зум сектора — клик ({x}, {y})")
                await canvas.click(position={"x": x, "y": y})
                await page.wait_for_timeout(config.ZOOM_SETTLE_MS)
                zoomed = await shot(page, "02_zoomed.png", tag)

                # ШАГ 2: поиск мест по цветам на скриншоте после зума
                box = await canvas.bounding_box()  # после зума layout мог сдвинуться
                seats = await asyncio.to_thread(find_seats, zoomed, box, blacklist)
                if not seats and blacklist:
                    log(tag, "[i] Свободных мест нет, кроме пропущенных — сбрасываем список пропущенных")
                    blacklist.clear()
                    seats = await asyncio.to_thread(find_seats, zoomed, box, blacklist)
                if not seats:
                    log(tag, f"[-] Свободных мест цветов {config.SEAT_COLORS} не найдено. "
                             f"Повтор через {config.RELOAD_INTERVAL_S} с")
                    await asyncio.sleep(config.RELOAD_INTERVAL_S)
                    continue
                log(tag, f"[+] Найдено мест: {len(seats)} → {seats}")

                selected = await select_seats(page, canvas, seats, blacklist, tag)
                if not selected:
                    log(tag, f"[-] Ни одно место не выбралось — повтор через {config.ACTION_RETRY_INTERVAL_S} с")
                    await asyncio.sleep(config.ACTION_RETRY_INTERVAL_S)
                    continue
                await shot(page, "03_selected.png", tag)

                # ШАГ 3: «Купить» и подтверждение брони по факту
                log(tag, f"[+] ШАГ 3: клик «Купить» (мест выбрано: {len(selected)})")
                url_before = page.url
                baseline = await timer_baseline(context)
                await page.locator(config.BUY_BUTTON_SELECTOR).last.click()
                try:
                    page, evidence = await wait_hold_confirmed(context, url_before, baseline)
                except AssertionError:
                    # Перед повтором ещё раз проверяем, не появилась ли бронь с задержкой:
                    # иначе повторный «Купить» создал бы вторую бронь.
                    try:
                        page, evidence = await wait_hold_confirmed(
                            context, url_before, baseline, config.HOLD_LATE_CHECK_MS)
                    except AssertionError:
                        log(tag, f"[-] Бронь не подтвердилась — пауза {config.ACTION_RETRY_INTERVAL_S} с перед новой попыткой")
                        blacklist.extend(selected)
                        try:
                            await shot(page, "hold_failed.png", tag)
                        except Exception:
                            pass
                        await asyncio.sleep(config.ACTION_RETRY_INTERVAL_S)
                        continue
            except PWError as e:
                _ensure_open(page)
                msg = str(e).strip().splitlines()[0][:150] if str(e).strip() else type(e).__name__
                log(tag, f"[-] Ошибка страницы ({msg}). Повтор через {config.ACTION_RETRY_INTERVAL_S} с")
                await asyncio.sleep(config.ACTION_RETRY_INTERVAL_S)
                continue

            result.update(page=page, evidence=evidence, url=page.url, ok=True,
                          seat=selected[0], seats=selected, seconds=time.perf_counter() - t0)
            await page.bring_to_front()
            await shot(page, "04_hold_timer.png", tag)
            await save_link_and_date(page, True, tag)
            log(tag, f"[SUCCESS] Бронь подтверждена ({evidence}), мест: {len(selected)}, "
                     f"попыток: {result['attempts']}. Время с открытия: {result['seconds']:.2f} с")
            return result
    except Exception:
        try:
            await shot(page, "failed_step.png", tag)
        except Exception:
            pass
        raise


async def run_live_tab(
    page: Page,
    tag: str,
    seat_action_lock: asyncio.Lock,
    event_url: str | None = None,
) -> bool:
    """Выполняет live-поиск в закреплённой за вкладкой странице."""
    owned_pages = [page]
    page.on("popup", lambda popup: owned_pages.append(popup))
    target_url = event_url or config.EVENT_URL

    window_size = await page.evaluate(
        "() => ({width: window.innerWidth, height: window.innerHeight})"
    )
    log(tag, f"[i] Размер viewport: {window_size['width']}×{window_size['height']}")
    log(tag, f"[+] Открываем страницу мероприятия: {target_url}")
    await goto_with_retry(page, target_url, tag)
    tickets_button = await wait_for_tickets_button(page, tag)
    if tickets_button is None:
        return False

    log(tag, "[+] Нажимаем один раз кнопку покупки билетов с меткой «на сайте».")
    await tickets_button.click()
    log(tag, "[i] Зал открывается после кнопки билетов.")
    zoom_point = await click_first_pointer_location(page, "выбора сектора", tag=tag)
    has_seats = None
    if zoom_point is not None and await wait_live_canvas_painted(
        page, "открытия сектора", zoom_point, tag
    ):
        has_seats = await inspect_sector_seats(page, zoom_point, tag)
    if has_seats is False and await zoom_out_one_level(page, tag):
        if await wait_live_canvas_painted(
            page, "уменьшения масштаба", zoom_point, tag
        ):
            log(tag, "[i] Первый сектор пустой; ищем другой сектор один раз.")
            zoom_point = await click_first_pointer_location(
                page,
                "другого сектора",
                avoid_point=zoom_point,
                tag=tag,
            )
            if zoom_point is not None and await wait_live_canvas_painted(
                page, "открытия другого сектора", zoom_point, tag
            ):
                has_seats = await inspect_sector_seats(page, zoom_point, tag)

    if has_seats and zoom_point is not None:
        log(tag, "[i] Ищем доступное место по цветам кресел в canvas.")
        if await select_seat_until_action(page, zoom_point, seat_action_lock, tag):
            saved_page = next(
                (candidate for candidate in reversed(owned_pages) if not candidate.is_closed()),
                None,
            )
            if saved_page is None:
                log(tag, "[!] Не удалось найти страницу для сохранения ссылки.")
                return False
            await save_link_and_date(saved_page, tag=tag)
            return True

    log(tag, "[i] Дальнейшие действия отключены. Закройте браузер вручную.")
    return False


async def run() -> None:
    """Запускает два live-поиска в отдельных вкладках одного Chrome-контекста."""
    async with async_playwright() as p:
        # channel="chrome" — тот же браузер, которым создан профиль в login.py
        context = await p.chromium.launch_persistent_context(
            str(config.USER_DATA_DIR),
            channel="chrome",
            headless=False,
            no_viewport=True,
            ignore_default_args=["--enable-automation"],
            args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        )
        await apply_auth_state(context)
        pages = [page for page in context.pages if not page.is_closed()][:2]
        while len(pages) < 2:
            pages.append(await context.new_page())
        if len(context.pages) > 2:
            print("[i] Используются две вкладки; остальные открытые вкладки профиля не затрагиваются.")

        seat_action_lock = asyncio.Lock()
        try:
            results = await asyncio.gather(
                *(
                    run_live_tab(page, f"tab{index}", seat_action_lock)
                    for index, page in enumerate(pages, start=1)
                ),
                return_exceptions=True,
            )
            errors = []
            for index, result in enumerate(results, start=1):
                tag = f"tab{index}"
                if isinstance(result, Exception):
                    log(tag, f"[!] Live-сценарий завершился с ошибкой: {type(result).__name__}: {result}")
                    errors.append(result)
                elif isinstance(result, BaseException):
                    raise result
                elif not result:
                    log(tag, "[i] Вкладка завершила поиск без сохранения ссылки.")

            print("[i] Оба live-сценария завершены. Браузер останется открыт до ручного закрытия.")
            if any(not current.is_closed() for current in context.pages):
                await context.wait_for_event("close", timeout=0)
            if errors:
                raise RuntimeError(f"Live-сценарий завершился с ошибкой в {len(errors)} вкладке(ах).") from errors[0]
        finally:
            await context.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Запустить два live-поиска места в отдельных вкладках Chrome"
    )
    parser.parse_args()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\n[i] Прервано пользователем")


if __name__ == "__main__":
    main()
