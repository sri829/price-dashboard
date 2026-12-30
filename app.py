import io
import re
import threading
from urllib.parse import quote_plus

import pandas as pd
from flask import Flask, render_template, request, send_file
from playwright.sync_api import sync_playwright

app = Flask(__name__)

# site: (search URL, product card selector, supports pages)
SITES = {
    "Amazon": ("https://www.amazon.in/s?k={q}&page={n}", 'div[data-component-type="s-search-result"]', True),
    "Flipkart": ("https://www.flipkart.com/search?q={q}&page={n}", "div[data-id]", True),
    "Zepto": ("https://www.zepto.com/search?query={q}", 'a[href*="/pn/"]', False),
    "Blinkit": ("https://blinkit.com/s/?q={q}", 'div[role="button"][id]', False),
}
JS = """els => els.map(e => ({
    title: e.querySelector('h2')?.innerText || '',
    rating: e.querySelector('.a-icon-alt')?.textContent || '',
    text: e.innerText,
    link: (e.matches('a') ? e : e.querySelector('a'))?.href || ''
}))"""
COLUMNS = ["Location", "Query", "Site", "Name", "Price", "Rating", "Delivery", "Link"]

lock = threading.Lock()  # one browser at a time
results = pd.DataFrame(columns=COLUMNS)


def open_browser(p):
    return p.chromium.launch_persistent_context("browser_data", headless=False)


def set_location(chosen):
    with sync_playwright() as p:
        context = open_browser(p)
        for site in chosen:
            try:
                context.new_page().goto(SITES[site][0].format(q="milk", n=1), timeout=60000)
            except Exception:
                pass  # the tab stays open so you can reload it
        context.wait_for_event("close", timeout=0)


def parse(area, query, site, card):
    text = card["text"]
    price = re.search(r"₹\s?([\d,]+)", text)
    if not price:
        return None
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    name = card["title"] or max((l for l in lines if "₹" not in l), key=len, default="NA")
    rating = (re.search(r"([1-5](\.\d)?) out of 5", card["rating"])
              or re.search(r"^\s*([1-5]\.\d)\b", text, re.M))
    delivery = next((l for l in lines
                     if re.search(r"delivery|get it by|\b\d+\s*mins?\b", l, re.I)), "NA")
    return [area, query, site, name, int(price.group(1).replace(",", "")),
            rating.group(1) if rating else "NA", delivery, card["link"]]


def scrape(area, queries, chosen, max_pages):
    data, errors = [], []
    with sync_playwright() as p:
        context = open_browser(p)
        page = context.new_page()
        for query in queries:
            for site in chosen:
                url, selector, paged = SITES[site]
                for n in range(1, (max_pages if paged else 1) + 1):
                    try:
                        page.goto(url.format(q=quote_plus(query), n=n), timeout=60000)
                        page.wait_for_selector(selector, timeout=15000)
                        found = {}
                        for _ in range(8):
                            for c in page.eval_on_selector_all(selector, JS):
                                found[c["link"] or c["text"]] = c
                            page.mouse.wheel(0, 2500)
                            page.wait_for_timeout(1500)
                        data += filter(None, (parse(area, query, site, c) for c in found.values()))
                    except Exception as e:
                        errors.append(f"{site} ({query}) stopped: {str(e).splitlines()[0]}")
                        break
        context.close()
    return pd.DataFrame(data, columns=COLUMNS).drop_duplicates(), errors


@app.route("/", methods=["GET", "POST"])
def dashboard():
    global results
    form = request.form
    messages = []
    chosen = [s for s in form.getlist("sites") if s in SITES] if form else list(SITES)

    if request.method == "POST":
        queries = [q.strip() for q in form.get("products", "").split(",") if q.strip()]
        if not chosen:
            messages.append("Select at least one site.")
        elif not lock.acquire(blocking=False):
            messages.append("The browser is already busy. Wait or close it.")
        else:
            try:
                if form.get("action") == "location":
                    set_location(chosen)
                    messages.append("Location window closed. Now search.")
                elif queries:
                    pages = min(max(form.get("pages", 2, type=int), 1), 5)
                    results, messages = scrape(form.get("area", "").strip(), queries, chosen, pages)
                else:
                    messages.append("Enter at least one product.")
            except Exception as e:
                messages.append(f"Browser error: {str(e).splitlines()[0]}")
            finally:
                lock.release()

    return render_template("index.html", sites=SITES, chosen=chosen, form=form,
                           messages=messages, rows=results.to_dict("records"))


@app.route("/export")
def export():
    buffer = io.BytesIO(results.to_csv(index=False).encode("utf-8-sig"))
    return send_file(buffer, as_attachment=True, download_name="products.csv", mimetype="text/csv")


if __name__ == "__main__":
    app.run()
