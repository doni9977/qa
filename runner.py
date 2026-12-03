"""Параллельный прогон на локальном mock-стенде и тест лимита вкладок.

Каждый аккаунт — отдельный браузер со своим профилем (profiles/<name>/) и своим ID сеанса.
Параллельный режим работает ТОЛЬКО с локальным стендом (127.0.0.1 / localhost).
Режим Ticketon запускает два независимых сценария в отдельных вкладках одного
persistent-контекста. Поиск мест идёт параллельно, а каждый клик по месту вместе
с обработкой UI сериализуется, чтобы вкладки не выбирали место одновременно.
Сектор открывается случайной pointer-точкой, но сами места находятся по настроенным
цветовым кластерам внутри canvas, а клик ставится в центр кресла. Если первый сектор
пустой, сценарий один раз отдаляется и пробует другой. После действия каждой вкладки
сохраняет ссылку, дату и скриншот в `link/` с тегом вкладки. Окно остаётся открытым;
синхронизация Ticketon и фоновой отрисовки его WebGL-схемы не проверялась.

Запуск:
    .venv/bin/python runner.py                  # поднимет сервер для mock/ сам, headless
    .venv/bin/python runner.py --headed         # показать окна браузеров
    .venv/bin/python runner.py --accounts 2     # взять первые 2 аккаунта из config.MOCK_ACCOUNTS
    .venv/bin/python runner.py --base-url http://localhost:8000   # стенд уже запущен
    .venv/bin/python runner.py --live           # две вкладки Ticketon, выбор до одного места на вкладку
    .venv/bin/python runner.py --tabs-test     # 10 вкладок с синтетическим flow, без сайта и профиля
"""
import argparse
import asyncio
import functools
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlparse

from playwright.async_api import Page, async_playwright

import config
import main as scenario

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
WINDOW_W, WINDOW_H = 1000, 800
TAB_LIMIT_TEST_COUNT = 10


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def start_mock_server() -> tuple[ThreadingHTTPServer, str]:
    """Отдаёт папку mock/ на свободном порту 127.0.0.1 в фоновом потоке."""
    if not (config.MOCK_DIR / "index.html").exists():
        sys.exit(f"[!] Нет {config.MOCK_DIR / 'index.html'} — сначала сделайте mock-стенд "
                 "или укажите --base-url работающего локального стенда.")
    handler = functools.partial(QuietHandler, directory=str(config.MOCK_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def check_local(url: str) -> str:
    host = urlparse(url).hostname
    if host not in ALLOWED_HOSTS:
        sys.exit(f"[!] runner.py работает только с локальным mock-стендом, а не с «{host}». "
                 "Для одного прогона Ticketon используйте --live.")
    return url.rstrip("/")


async def run_account(p, account: dict, index: int, base_url: str, headed: bool) -> dict:
    name, session_id = account["name"], account["session_id"]
    profile = config.PROFILES_DIR / name
    profile.mkdir(parents=True, exist_ok=True)
    session_url = check_local(f"{base_url}/index.html?session={session_id}")

    # Встроенный Chromium, без channel="chrome" и без флагов скрытия автоматизации
    context = await p.chromium.launch_persistent_context(
        str(profile),
        headless=not headed,
        viewport={"width": WINDOW_W - 20, "height": WINDOW_H - 120},
        device_scale_factor=1,
        args=[f"--window-position={60 * index},{60 * index}", f"--window-size={WINDOW_W},{WINDOW_H}"],
    )
    try:
        result = await scenario.book(context, session_url, tag=name)
        if headed:
            await asyncio.sleep(3)  # чтобы успеть увидеть таймер во всех окнах
    finally:
        await context.close()
    result.pop("page", None)
    result["session_id"] = session_id
    return result


async def run_all(accounts: list[dict], base_url: str, headed: bool) -> list[dict]:
    async with async_playwright() as p:
        t0 = time.perf_counter()
        raw = await asyncio.gather(
            *(run_account(p, acc, i, base_url, headed) for i, acc in enumerate(accounts)),
            return_exceptions=True,  # падение одного аккаунта не останавливает остальных
        )
        wall = time.perf_counter() - t0

    results = []
    for acc, r in zip(accounts, raw):
        if isinstance(r, BaseException):
            r = {"tag": acc["name"], "session_id": acc["session_id"], "ok": False,
                 "seat": None, "seconds": None, "error": f"{type(r).__name__}: {r}"}
        results.append(r)
    print_report(results, wall)
    return results


async def run_tab_limit_test() -> None:
    """Прогоняет live-flow в десяти вкладках на локальной синтетической странице."""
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
    print(f"{'Аккаунт':<8} {'Сеанс':<7} {'Место':<12} {'Итог':<6} {'Время, с':<9} Детали")
    print("-" * 72)
    for r in results:
        seat = f"{r['seat'][0]},{r['seat'][1]}" if r.get("seat") else "—"
        secs = f"{r['seconds']:.2f}" if r.get("seconds") else "—"
        detail = r.get("evidence") or r.get("error") or ""
        print(f"{r['tag']:<8} {r['session_id']:<7} {seat:<12} {'OK' if r['ok'] else 'FAIL':<6} {secs:<9} {detail[:60]}")
    print("-" * 72)
    total = sum(r["seconds"] for r in results if r.get("seconds"))
    ok = sum(r["ok"] for r in results)
    print(f"Успешно: {ok}/{len(results)}. Параллельно: {wall:.2f} с; "
          f"сумма по аккаунтам (как было бы по очереди): {total:.2f} с")
    print("=" * 72)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Параллельный прогон mock-аккаунтов или изолированный тест вкладок"
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="показать окна mock-браузеров (Ticketon всегда запускается с окном)",
    )
    parser.add_argument("--accounts", type=int,
                        help=f"сколько mock-аккаунтов (по умолчанию {len(config.MOCK_ACCOUNTS)})")
    parser.add_argument("--base-url", help="адрес уже запущенного локального стенда (127.0.0.1/localhost)")
    parser.add_argument(
        "--live",
        action="store_true",
        help="две вкладки Ticketon: поиск места и клик по + либо Купить в каждой",
    )
    parser.add_argument(
        "--tabs-test",
        action="store_true",
        help="прогнать ticket-selection flow в 10 вкладках на about:blank без профиля и сайта",
    )
    args = parser.parse_args()

    if args.tabs_test:
        if args.live or args.headed or args.accounts is not None or args.base_url:
            parser.error("--tabs-test нельзя комбинировать с другими режимами или параметрами")
        try:
            asyncio.run(run_tab_limit_test())
        except KeyboardInterrupt:
            print("\n[i] Проверка вкладок прервана пользователем")
        return

    if args.live:
        if args.accounts is not None or args.base_url:
            parser.error("--live нельзя комбинировать с --accounts или --base-url")
        try:
            asyncio.run(scenario.run())
        except KeyboardInterrupt:
            print("\n[i] Прервано пользователем")
        return

    account_count = args.accounts if args.accounts is not None else len(config.MOCK_ACCOUNTS)
    accounts = config.MOCK_ACCOUNTS[: max(1, account_count)]
    server = None
    if args.base_url:
        base_url = check_local(args.base_url)
    else:
        server, base_url = start_mock_server()
    print(f"[i] Стенд: {base_url}; аккаунтов: {len(accounts)}")
    try:
        results = asyncio.run(run_all(accounts, base_url, args.headed))
    except KeyboardInterrupt:
        print("\n[i] Прервано пользователем")
        return
    finally:
        if server:
            server.shutdown()
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
