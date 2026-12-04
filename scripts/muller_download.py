"""Download this month's Müller collection CSV for every farm and import it."""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import Page, Playwright, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

FOLDER = ROOT / "data" / "Muller_Milk_Collections_Monthly"
# Login page with a new Oracle session. The site root returns 404.
LOGIN_URL = "https://farmerappprd.mulleragroscloud.com/ords/f?p=200:LOGIN::::::"

# Account number on the Müller home page, then the farm code used in the file name.
FARMS = (
    ("641565", "ALH"),
    ("618538", "BNK"),
    ("930221", "COF"),
    ("527634", "SFR"),
)


def _account_select(page: Page):
    return page.locator("select").filter(has_text="641565")


def _select_account(page: Page, account_number: str) -> None:
    header = page.get_by_text(f"({account_number})")
    if header.count() and header.first.is_visible():
        return
    account = _account_select(page)
    account.select_option(
        value=account.locator("option", has_text=account_number).get_attribute("value")
    )
    page.get_by_text(f"({account_number})").first.wait_for()
    page.get_by_text("Daily Milk Collection Comparison").first.wait_for()


def _dismiss_collection_by_month(page: Page) -> None:
    """Close the Collection By Month dialog left open after a CSV download.

    Its title bar covers the Collections breadcrumb, so the next click never
    lands and the following farms never start.
    """
    dialog = page.locator(".ui-dialog").filter(
        has=page.locator(".ui-dialog-title", has_text="Collection By Month")
    )
    close = dialog.locator(".ui-dialog-titlebar-close")
    if close.count() and close.first.is_visible():
        close.first.click()
        dialog.first.wait_for(state="hidden")


def _collections_list_is_open(page: Page) -> bool:
    """True when the month list is on screen, not only the word Period somewhere."""
    breadcrumb = page.locator("h1.t-Breadcrumb-label", has_text="Collections")
    month = page.locator("tr", has_text=re.compile(r"\b20\d{4}\b"))
    return (
        breadcrumb.count() > 0
        and breadcrumb.first.is_visible()
        and month.count() > 0
        and month.first.is_visible()
    )


def _open_collections(page: Page) -> None:
    """Open Collections in the red bar, then Collections in that menu."""
    _dismiss_collection_by_month(page)
    if _collections_list_is_open(page):
        return
    page.get_by_text("Collections", exact=True).first.click()
    menu_item = page.locator("#t_MenuNav_4_0").get_by_role(
        "menuitem", name="Collections", exact=True
    )
    try:
        menu_item.click(timeout=5000)
    except Exception:
        pass
    page.get_by_text("Period", exact=True).first.wait_for()


def _period_codes(page: Page) -> list[str]:
    """Month codes shown on the Collections list, such as 202611."""
    codes: list[str] = []
    rows = page.locator("tr")
    for index in range(rows.count()):
        text = rows.nth(index).inner_text(timeout=3000)
        for code in re.findall(r"\b(20\d{4})\b", text):
            if code not in codes:
                codes.append(code)
    return codes


def _months_to_fetch(today: dt.date, codes: list[str]) -> list[str]:
    """Only the latest month. Earlier months stay on the portal and are not saved."""
    current = f"{today.year}{today.month:02d}"
    if current in codes:
        return [current]
    eligible = [code for code in codes if code <= current]
    if eligible:
        return [max(eligible)]
    if codes:
        return [max(codes)]
    return []


def _collection_csv(farm_code: str, period: str) -> Path:
    year = int(period[:4])
    month_number = int(period[4:])
    return FOLDER / f"{farm_code}_MULLER_collection_details_for_{year}-{month_number:02d}.csv"


def _retire_older_csvs(folder: Path, farm_code: str, keep_name: str) -> list[str]:
    """Delete this farm's earlier month CSVs. The folder keeps the latest download."""
    removed: list[str] = []
    for path in sorted(folder.glob(f"{farm_code}_MULLER_collection_details_for_*.csv")):
        if path.name == keep_name:
            continue
        path.unlink()
        removed.append(path.name)
    return removed


def _download_month(page: Page, period: str, destination: Path) -> None:
    _open_collections(page)
    page.locator("tr", has_text=period).locator("a").last.click()
    frame = page.locator('iframe[title="Collection By Month"]').content_frame
    frame.get_by_role("button", name="Actions ").click()
    frame.get_by_role("menuitem", name="Download").click()
    with page.expect_download() as download_info:
        frame.get_by_role("link", name=" CSV").click()
    download_info.value.save_as(destination)


def _return_home(page: Page) -> None:
    for _ in range(3):
        page.keyboard.press("Escape")
    page.get_by_text("Home", exact=True).first.click()
    page.get_by_text("Daily Milk Collection Comparison").first.wait_for()


def _headless() -> bool:
    """No window with --headless or MULLER_HEADLESS. Müller refuses the HeadlessChrome label."""
    if "--headless" in sys.argv[1:]:
        return True
    flag = os.environ.get("MULLER_HEADLESS", "").strip().lower()
    return flag in {"1", "true", "yes"}


def _note_page(page: Page, reason: str, status: int | None) -> None:
    """Print the reply and HTML Render actually received."""
    shot = FOLDER / "muller-login-page.png"
    try:
        page.screenshot(path=str(shot), full_page=True)
        print(f"Saved login screenshot to {shot}", flush=True)
    except Exception as exc:
        print(f"Could not save login screenshot: {exc}", flush=True)
    title = ""
    body = ""
    html = ""
    try:
        title = page.title()
    except Exception:
        title = ""
    try:
        body = " ".join(page.locator("body").inner_text(timeout=5000).split())
    except Exception as exc:
        body = f"(page text unavailable: {exc})"
    try:
        html = page.content()
    except Exception as exc:
        html = f"(page html unavailable: {exc})"
    print(reason, flush=True)
    print(f"HTTP status: {status if status is not None else 'unknown'}", flush=True)
    print(f"Page URL: {page.url}", flush=True)
    print(f"Page title: {title}", flush=True)
    print(f"Page text: {body[:1500]}", flush=True)
    print(f"Page HTML: {html[:2000]}", flush=True)


def run(playwright: Playwright) -> list[Path]:
    today = dt.date.today()
    FOLDER.mkdir(parents=True, exist_ok=True)

    headless = _headless()
    browser = playwright.chromium.launch(
        headless=headless,
        args=["--disable-dev-shm-usage", "--no-sandbox", "--disable-gpu"] if headless else [],
    )
    context_options = {}
    if headless:
        context_options["user_agent"] = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    context = browser.new_context(**context_options)
    page = context.new_page()
    page.set_default_timeout(90_000)
    saved: list[Path] = []
    imported = False
    try:
        try:
            response = page.goto(LOGIN_URL, wait_until="domcontentloaded")
        except Exception:
            _note_page(page, "Müller login page did not open.", None)
            raise
        status = response.status if response is not None else None
        print(f"Opened {page.url} (HTTP {status})", flush=True)
        email = page.get_by_role("textbox", name="Email Address")
        try:
            email.wait_for()
        except Exception:
            _note_page(page, "Email Address box did not appear.", status)
            raise
        email.fill(os.environ["MULLER_USERNAME"])
        page.get_by_role("textbox", name="Password").fill(os.environ["MULLER_PASSWORD"])
        page.get_by_role("button", name="Log In").click()
        page.get_by_text("Daily Milk Collection Comparison").first.wait_for()

        _select_account(page, FARMS[0][0])
        _open_collections(page)
        periods = _months_to_fetch(today, _period_codes(page))
        print(f"Months on the portal to download: {', '.join(periods) or 'none'}", flush=True)
        if not periods:
            raise RuntimeError("Müller Collections list has no month to download.")
        _return_home(page)

        for account_number, farm_code in FARMS:
            print(f"Downloading {farm_code} ({account_number})...", flush=True)
            _select_account(page, account_number)
            for period in periods:
                destination = _collection_csv(farm_code, period)
                _download_month(page, period, destination)
                saved.append(destination)
                print(f"Saved {destination.name}", flush=True)
                _import_file(destination)
                imported = True
            # Drop an earlier month file left beside this download.
            keep = _collection_csv(farm_code, max(periods))
            for name in _retire_older_csvs(FOLDER, farm_code, keep.name):
                print(f"Deleted {name}", flush=True)
            _return_home(page)
    finally:
        try:
            context.close()
            browser.close()
        finally:
            if imported:
                _save_collections_table()
                _save_milk_tiles()
    return saved


def _save_collections_table() -> None:
    """Save the Collections table once this Müller job has finished importing."""
    try:
        from services.database import init_db
        from services.nml_results import save_collections_table

        init_db()
        count = save_collections_table()
        print(f"Collections table saved ({count} rows)", flush=True)
    except Exception as exc:
        print(f"Could not save the Collections table: {exc}", flush=True)


def _save_milk_tiles() -> None:
    """Rebuild the Home milk tiles from the litres just imported."""
    try:
        from services.database import get_session, init_db
        from services.home_tiles import refresh_home_tiles

        init_db()
        with get_session() as session:
            refresh_home_tiles(session, parts="milk")
        print("Home milk tiles saved", flush=True)
    except Exception as exc:
        print(f"Could not save Home milk tiles: {exc}", flush=True)


def _import_file(path: Path) -> None:
    from services.database import init_db
    from services.muller_collections_import import import_muller_collections

    init_db()
    result = import_muller_collections(path)
    print(
        f"{result['farm']}: updated {result['rows_updated']}, "
        f"added {result.get('rows_inserted', 0)}, "
        f"unmatched {result['rows_unmatched']}, ambiguous {result['rows_ambiguous']}",
        flush=True,
    )


if __name__ == "__main__":
    with sync_playwright() as playwright:
        run(playwright)
