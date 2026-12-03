"""Синтетический таб-тест и ограниченная однократная проверка Ticketon.kz.

Live-проверка использует один сохранённый профиль и делает максимум один клик по месту
и один клик действия, без повторного сектора или перехода к оплате.

Запуск из терминала:
    .venv/bin/python runner.py --live --headed --accounts 1
    .venv/bin/python runner.py --tabs-test
"""
import argparse
import asyncio
import time

from pathlib import Path
from playwright.async_api import Page, async_playwright
from unittest.mock import patch
from urllib.parse import urlparse

import config
import main as scenario

WINDOW_W, WINDOW_H = 1000, 800
TAB_LIMIT_TEST_COUNT = 10


def get_profile_path(index: int) -> Path:
    """Возвращает путь к профилю: user_data для 1-го аккаунта, user_data_N для остальных."""
    if index == 0:
        return config.USER_DATA_DIR
    return config.USER_DATA_DIR.parent / f"user_data_{index + 1}"


async def run_account(p, account_index: int, base_url: str, headed: bool) -> dict:
    tag = f"acc_{account_index + 1}"
    profile = get_profile_path(account_index)
    profile.mkdir(parents=True, exist_ok=True)
    
    session_url = base_url.rstrip("/")

    # Запуск реального системного Chrome с изолированным профилем
    context = await p.chromium.launch_persistent_context(
        str(profile),
        channel="chrome",
        headless=not headed,
        viewport={"width": WINDOW_W - 20, "height": WINDOW_H - 120},
        device_scale_factor=1,
        args=[
            f"--window-position={40 * (account_index % 5)},{40 * (account_index // 5)}", 
            f"--window-size={WINDOW_W},{WINDOW_H}"
        ],
    )
    try:
        result = await scenario.book(context, session_url, tag=tag)
        if headed:
            await asyncio.sleep(3)  # небольшая пауза на отображение результатов
    finally:
        await context.close()
        
    result.pop("page", None)
    result["account_index"] = account_index + 1
    return result


async def run_all(account_count: int, base_url: str, headed: bool) -> list[dict]:
    async with async_playwright() as p:
        t0 = time.perf_counter()
        raw = await asyncio.gather(
            *(run_account(p, i, base_url, headed) for i in range(account_count)),
            return_exceptions=True,
        )
        wall = time.perf_counter() - t0

    results = []
    for i, r in enumerate(raw):
        if isinstance(r, BaseException):
            r = {
                "tag": f"acc_{i + 1}",
                "account_index": i + 1,
                "ok": False,
                "seat": None,
                "seconds": None,
                "error": f"{type(r).__name__}: {r}"
            }
        results.append(r)
    print_report(results, wall)
    return results


async def run_live_once(event_url: str) -> None:
    """Runs one headed live pass using only the primary saved browser profile."""
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            str(config.USER_DATA_DIR),
            channel="chrome",
            headless=False,
            no_viewport=True,
            ignore_default_args=["--enable-automation"],
            args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        )
        try:
            await scenario.apply_auth_state(context)
            page = next(
                (candidate for candidate in context.pages if not candidate.is_closed()),
                None,
            )
            if page is None:
                page = await context.new_page()
            if len(context.pages) > 1:
                print("[i] Активируется только первая вкладка профиля; остальные не затрагиваются.")

            print("[i] Ограничение live-проверки: один профиль, один seat-click, один клик действия; без повторного сектора.")
            result = await scenario.run_live_tab(
                page,
                "live-once",
                asyncio.Lock(),
                event_url=event_url,
                single_attempt=True,
            )
            print(
                "[+] Ограниченный live-проход завершён."
                if result
                else "[i] Место и действие не подтверждены; повторов не будет."
            )
            print("[i] Браузер остаётся открытым. Оплату не выполняйте автоматически.")
            await context.wait_for_event("close", timeout=0)
        finally:
            await context.close()


async def run_tab_limit_test() -> None:
    """Синтетический стресс-тест вкладок на about:blank без обращения к внешним сайтам."""
    test_url = "about:blank"
    saved_tags = []
    html_template = """<!doctype html><style>
        html,body{margin:0;width:100%;height:100%;overflow:hidden}
        canvas{position:fixed;inset:0;width:800px;height:600px;cursor:pointer}
        button{z-index:20}
        #tickets{position:fixed;left:8px;top:8px}
        #counter{position:fixed;left:30px;bottom:100px;z-index:30;display:flex;align-items:center;gap:12px}
        #counter button{position:static;width:32px;height:32px}
        #action{position:fixed;left:20px;bottom:20px;width:760px;height:48px;z-index:40}
        svg{width:18px;height:18px}
    </style>
    <button id="tickets">Билеты на сайте</button>
    <canvas data-engine="three.js" width="800" height="600"></canvas>
    <script>
        const actionLabel = "__ACTION_LABEL__";
        const canvas = document.querySelector("canvas");
        const context = canvas.getContext("2d");
        context.fillStyle = "rgb(90,90,90)";
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.fillStyle = "rgb(151,44,48)";
        for (const x of [300, 500]) {
            context.beginPath();
            context.arc(x, 350, 9, 0, Math.PI * 2);
            context.fill();
        }
        window.canvasClicks = 0;
        window.actionClicks = 0;
        canvas.addEventListener("click", () => {
            window.canvasClicks += 1;
            if (window.canvasClicks === 2) {
                const counter = document.createElement("div");
                counter.id = "counter";
                counter.innerHTML = `<button aria-label="minus"><svg viewBox="0 0 18 18"></svg></button>
                    <span>0</span>
                    <button id="plus" aria-label="plus"><svg viewBox="0 0 18 18"></svg></button>`;
                document.body.append(counter);
                document.querySelector("#plus").addEventListener("click", () => {
                    const action = document.createElement("button");
                    action.id = "action";
                    action.textContent = actionLabel;
                    action.addEventListener("click", () => window.actionClicks++);
                    document.body.append(action);
                });
            }
        });
    </script>"""

    async def set_placeholder(page, url: str, tag: str = "") -> None:
        if url != test_url:
            raise RuntimeError(f"Tab test attempted unexpected navigation: {url}")
        action_label = "Применить" if int(tag.removeprefix("tab")) % 2 else "Купить"
        await page.set_content(html_template.replace("__ACTION_LABEL__", action_label))

    async def record_mock_save(page: Page, confirmed: bool | None = None, tag: str = "") -> None:
        if page.is_closed():
            raise RuntimeError(f"{tag}: synthetic page closed before saving.")
        if confirmed is not None:
            raise RuntimeError(f"{tag}: synthetic flow unexpectedly marked a booking confirmed.")
        saved_tags.append(tag)

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=False)
        context = await browser.new_context(viewport={"width": 800, "height": 600})
        try:
            config.CANVAS_TIMEOUT_MS = 5_000
            config.LIVE_HALL_LOAD_TIMEOUT_MS = 5_000
            config.LIVE_MAP_STABILITY_TIMEOUT_MS = 3_000
            config.LIVE_SELECTION_UI_TIMEOUT_MS = 1_000
            config.HALL_MIN_COLORS = 2
            config.HALL_STABLE_FRAMES = 2
            config.HALL_FRAME_INTERVAL_S = 0.05

            pages = []
            for index in range(1, TAB_LIMIT_TEST_COUNT + 1):
                page = await context.new_page()
                await page.evaluate(
                    "(index) => { document.title = `Tab limit test ${index}`; }",
                    index,
                )
                pages.append(page)
            if len(context.pages) != TAB_LIMIT_TEST_COUNT:
                raise RuntimeError(f"Ожидалось {TAB_LIMIT_TEST_COUNT} вкладок, открыто {len(context.pages)}.")

            seat_action_lock = asyncio.Lock()
            with (
                patch.object(scenario, "goto_with_retry", set_placeholder),
                patch.object(scenario, "save_link_and_date", record_mock_save),
            ):
                results = await asyncio.gather(
                    *(
                        scenario.run_live_tab(
                            page,
                            f"tab{index}",
                            seat_action_lock,
                            event_url=test_url,
                        )
                        for index, page in enumerate(pages, start=1)
                    ),
                    return_exceptions=True,
                )

            failed_tabs = [
                f"tab{index}: {type(result).__name__}: {result}"
                if isinstance(result, BaseException)
                else f"tab{index}: flow returned {result}"
                for index, result in enumerate(results, start=1)
                if isinstance(result, BaseException) or result is not True
            ]
            if failed_tabs:
                raise RuntimeError("Ошибки синтетического tab flow: " + "; ".join(failed_tabs))
            expected_tags = {f"tab{index}" for index in range(1, TAB_LIMIT_TEST_COUNT + 1)}
            if len(saved_tags) != TAB_LIMIT_TEST_COUNT or set(saved_tags) != expected_tags:
                raise RuntimeError(f"Не все вкладки завершили flow: {saved_tags}")

            clicks = [
                await page.evaluate("[window.canvasClicks, window.actionClicks]")
                for page in pages
            ]
            if any(canvas_clicks != 2 or action_clicks != 1 for canvas_clicks, action_clicks in clicks):
                raise RuntimeError(f"Неожиданные клики в синтетических вкладках: {clicks}")
            print(
                f"[+] Проверка пройдена: все {TAB_LIMIT_TEST_COUNT} вкладок прошли "
                "синтетический flow на about:blank; внешние сайты не открывались."
            )
        finally:
            await context.close()
            await browser.close()


def print_report(results: list[dict], wall: float) -> None:
    print("\n" + "=" * 72)
    print(f"{'Профиль':<10} {'Место':<12} {'Итог':<6} {'Время, с':<9} Детали")
    print("-" * 72)
    for r in results:
        seat = f"{r['seat'][0]},{r['seat'][1]}" if r.get("seat") else "—"
        secs = f"{r['seconds']:.2f}" if r.get("seconds") else "—"
        detail = r.get("evidence") or r.get("error") or ""
        print(f"{r['tag']:<10} {seat:<12} {'OK' if r['ok'] else 'FAIL':<6} {secs:<9} {detail[:60]}")
    print("-" * 72)
    total = sum(r["seconds"] for r in results if r.get("seconds"))
    ok = sum(r["ok"] for r in results)
    print(f"Успешно: {ok}/{len(results)}. Параллельно: {wall:.2f} с; "
          f"суммарное время работы профилей: {total:.2f} с")
    print("=" * 72)


def main() -> None:
    # Безопасное считывание URL из config.py с фолбеком на EVENT_URL
    default_url = getattr(config, "EVENT_URL", "https://ticketon.kz/concerts/event/tckt2-nonstop-music-festival")

    parser = argparse.ArgumentParser(
        description="Синтетический тест вкладок или ограниченная проверка Ticketon.kz"
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="показать окна браузеров",
    )
    parser.add_argument(
        "--accounts", 
        type=int, 
        default=2,
        help="количество параллельных профилей/браузеров (по умолчанию 2)"
    )
    parser.add_argument(
        "--base-url",
        default=default_url,
        help="URL сеанса или концерта Ticketon.kz"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="один ограниченный live-проход; требует --headed --accounts 1",
    )
    parser.add_argument(
        "--tabs-test",
        action="store_true",
        help="прогнать синтетический flow в 10 вкладках на about:blank",
    )
    args = parser.parse_args()

    if args.tabs_test:
        try:
            asyncio.run(run_tab_limit_test())
        except KeyboardInterrupt:
            print("\n[i] Проверка вкладок прервана пользователем")
        return

    account_count = max(1, args.accounts)
    base_url = args.base_url
    print(f"[i] Запуск на Ticketon.kz: {base_url}")
    print(f"[i] Профилей user_data: {account_count} (headed={args.headed})")
    
    try:
        results = asyncio.run(run_all(account_count, base_url, args.headed))
    except KeyboardInterrupt:
        print("\n[i] Прервано пользователем")
        return


if __name__ == "__main__":
    main()