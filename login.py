"""Одноразовый ручной вход в Ticketon с обходом блокировки Cloudflare."""
from playwright.sync_api import sync_playwright
import config

def main() -> None:
    config.USER_DATA_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        # channel="chrome" использует реальный Chrome вместо тестового Chromium
        context = p.chromium.launch_persistent_context(
            str(config.USER_DATA_DIR),
            channel="chrome",  # Запуск системного Chrome
            headless=False,
            no_viewport=True,
            ignore_default_args=["--enable-automation"], # Скрываем плашку автотестов
            args=[
                "--start-maximized",
                "--disable-blink-features=AutomationControlled" # Отключаем navigator.webdriver
            ],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(config.HOME_URL, wait_until="domcontentloaded")

        print(f"[+] Профиль: {config.USER_DATA_DIR}")
        print("[+] Введите номер телефона и пройдите капчу в открывшемся окне Chrome.")
        input("[?] После успешного входа нажмите Enter в консоли... ")

        # Сохраняем куки (включая сессионные, которые Chrome удаляет при закрытии)
        # и localStorage — main.py подставит их перед открытием сеанса.
        state = context.storage_state(path=str(config.AUTH_STATE_FILE))
        ticketon = [c for c in state["cookies"] if "ticketon" in c["domain"]]
        print(f"[+] Сохранено в {config.AUTH_STATE_FILE.name}: "
              f"кук ticketon — {len(ticketon)}, origin с localStorage — {len(state['origins'])}")

        try:
            context.close()
        except Exception:
            pass
        print("[+] Авторизация сохранена! Повторный вход не потребуется.")

if __name__ == "__main__":
    main()