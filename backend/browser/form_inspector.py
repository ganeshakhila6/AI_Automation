from playwright.async_api import Page

async def inspect(page: Page) -> list[dict]:
    selector = (
        "input:not([type=hidden]):not([type=submit]):not([type=button]):"
        "not([type=file]):not([type=password]):not([type=checkbox]):"
        "not([type=radio]):not([type=reset]):not([type=image]):"
        "not([type=range]):not([disabled]), textarea:not([disabled]), "
        "select:not([disabled])"
    )
    return await page.locator(selector).evaluate_all(
        "els => els.map((e,i) => ({"
        "index:i, tag:e.tagName.toLowerCase(), type:e.type||'', "
        "name:e.name||'', placeholder:e.placeholder||'', "
        "label:(() => {let text='';if(e.labels?.[0]){const clone=e.labels[0].cloneNode(true);"
        "clone.querySelectorAll('input,textarea,select').forEach(c=>c.remove());"
        "text=clone.innerText||'';}return (text||e.getAttribute('aria-label')||"
        "e.getAttribute('placeholder')||e.name||e.id||'').trim();})(), "
        "required:!!e.required, options:e.tagName==='SELECT'?"
        "[...e.options].filter(o=>!o.disabled).map(o=>({label:o.label,value:o.value})):[]"
        "}))"
    )
