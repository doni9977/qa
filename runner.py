"""Параллельный прогон на локальном mock-стенде и одиночный прогон Ticketon.

Каждый аккаунт — отдельный браузер со своим профилем (profiles/<name>/) и своим ID сеанса.
Параллельный режим работает ТОЛЬКО с локальным стендом (127.0.0.1 / localhost).
Режим Ticketon нажимает кнопку перехода к билетам, затем ищет `cursor=pointer`
для зум-клика и повторно ищет его для выбора одного места. После выбора нажимает
`+`, если найден счётчик, иначе нажимает единственную видимую кнопку «Купить».
Если первый сектор пустой, один раз отдаляется и пробует другой. После действия
сохраняет текущую ссылку, дату и скриншот в `link/`. Окно остаётся открытым.

Запуск:
    .venv/bin/python runner.py                  # поднимет сервер для mock/ сам, headless
    .venv/bin/python runner.py --headed         # показать окна браузеров
    .venv/bin/python runner.py --accounts 2     # взять первые 2 аккаунта из config.MOCK_ACCOUNTS
    .venv/bin/python runner.py --base-url http://localhost:8000   # стенд уже запущен
    .venv/bin/python runner.py --live           # зал, один переход из пустого сектора, выбор места и запись ссылки
"""
import argparse
import asyncio
import functools
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from playwright.async_api import async_playwright

import config
import main as scenario

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
WINDOW_W, WINDOW_H = 1000, 800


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
        description="Параллельный прогон mock-аккаунтов или одиночный прогон Ticketon"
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
        help="кнопка билетов, зум, выбор места и клик по + либо Купить",
    )
    args = parser.parse_args()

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
